package com.neilturner.aerialviews.utils

// Process-local totals, never an event stream or a history of media items.
internal data class PlaybackTotals(
    val starts: Long = 0,
    val startupMs: Long = 0,
    val failures: Long = 0,
    val recoveries: Long = 0,
    val recoveryMs: Long = 0,
    val lastRecovery: ConfirmedRecovery = ConfirmedRecovery.UNKNOWN,
) {
    val meanRecoveryTime: RecoveryTime
        get() =
            when {
                recoveries == 0L -> RecoveryTime.UNKNOWN
                recoveryMs / recoveries < 10_000L -> RecoveryTime.UNDER_10S
                recoveryMs / recoveries < 60_000L -> RecoveryTime.UNDER_60S
                else -> RecoveryTime.AT_LEAST_60S
            }
    val meanStartupMs: Long get() = if (starts == 0L) 0 else startupMs / starts
}

internal class PlaybackMetrics {
    @Volatile
    var totals = PlaybackTotals()
        private set

    @Synchronized
    fun failure() {
        totals = totals.copy(failures = totals.failures + 1)
    }

    @Synchronized
    fun displayed(
        startupMs: Long?,
        recoveryMs: Long?,
        route: ConfirmedRecovery = ConfirmedRecovery.UNKNOWN,
    ) {
        totals =
            totals.copy(
                starts = totals.starts + if (startupMs == null) 0 else 1,
                startupMs = totals.startupMs + (startupMs ?: 0),
                recoveries = totals.recoveries + if (recoveryMs != null) 1 else 0,
                recoveryMs = totals.recoveryMs + (recoveryMs ?: 0),
                lastRecovery = if (recoveryMs == null) totals.lastRecovery else route,
            )
    }

    companion object {
        val process = PlaybackMetrics()
        val reporting = DiagnosticsGate()
    }
}

internal enum class ConfirmedRecovery { UNKNOWN, IN_PLACE_RETRY, RECREATED_PLAYER, NON_YOUTUBE_FALLBACK }

internal enum class RecoveryTime { UNKNOWN, UNDER_10S, UNDER_60S, AT_LEAST_60S }

internal enum class RecoveryAction : DiagnosticValue {
    RETRY_ATTEMPTED,
    REFRESH_REQUESTED,
    RETRY_VIDEO_WITHOUT_AUDIO,
    RECREATE_AND_ADVANCE_REQUESTED,
    STALL_BUDGET_EXHAUSTED,
    DECODER_BUDGET_EXHAUSTED,
    LIVE_EDGE_RETRY_EXHAUSTED,
}

internal enum class RetryCount : DiagnosticValue { ONE, TWO, THREE_OR_MORE }

internal data class RecoveryContext(
    val action: RecoveryAction,
    val count: RetryCount,
)

// Per screensaver session, not per player: a controlled replacement can recover an incident.
// Startup is the first visible frame. Video recovery is a separate fact that also needs progress.
internal class PlaybackSession(
    private val clock: () -> Long,
    metrics: PlaybackMetrics = PlaybackMetrics.process,
    loop: ((RecoveryContext) -> Unit)? = null,
) {
    private var period = PlaybackIssue.contextPeriod
    private val start = clock()
    private val operational = SessionTrace(metrics, start, loop)
    private var reportable = period?.let { reportingTrace(it, start) }

    private fun reportingTrace(
        window: PlaybackMetrics,
        started: Long?,
    ) = SessionTrace(window, started) { recovery ->
        PlaybackIssue.ifCurrentPeriod(window) {
            PlaybackIssue.FAILURE_LOOP.report(
                DiagnosticField.RECOVERY to recovery.action,
                DiagnosticField.RETRY_COUNT to recovery.count,
            )
        }
    }

    // Never replay a partial startup, retry streak, frame or pending recovery across consent periods.
    private inline fun trace(block: (SessionTrace, Long) -> Unit) {
        synchronized(this) {
            val current = PlaybackIssue.contextPeriod
            val now = clock()
            if (current !== period) {
                period = current
                reportable = current?.let { reportingTrace(it, null) }
            }
            block(operational, now)
            reportable?.let { block(it, now) }
        }
    }

    fun failure(
        action: RecoveryAction = RecoveryAction.RETRY_ATTEMPTED,
        exhausted: Boolean = false,
        player: Int? = null,
        youtube: Boolean? = null,
    ) {
        trace { t, now -> t.failure(now, action, exhausted, player, youtube) }
    }

    fun firstFrame(
        player: Int? = null,
        youtube: Boolean? = null,
    ) {
        trace { t, now -> t.firstFrame(now, player, youtube) }
    }

    fun progressed() {
        trace { t, now -> t.progressed(now) }
    }

    fun imageDisplayed() {
        trace { t, now ->
            t.firstFrame(now, null, null)
            t.reset()
        }
    }

    fun reset() = trace { t, _ -> t.reset() }
}

private class SessionTrace(
    private val metrics: PlaybackMetrics,
    private var start: Long?,
    private val loop: ((RecoveryContext) -> Unit)?,
) {
    private var firstFailureAt: Long? = null
    private var failures = 0
    private var sawFrame = false
    private var failedPlayer: Int? = null
    private var failedYouTube: Boolean? = null
    private var route = ConfirmedRecovery.UNKNOWN
    private val errors = ArrayDeque<Long>(3)

    fun failure(
        now: Long,
        action: RecoveryAction,
        exhausted: Boolean,
        player: Int?,
        youtube: Boolean?,
    ) {
        metrics.failure()
        if (firstFailureAt == null) {
            firstFailureAt = now
            failedPlayer = player
            failedYouTube = youtube
        }
        failures = (failures + 1).coerceAtMost(3)
        sawFrame = false
        while (errors.isNotEmpty() && now - errors.first() > 60_000) errors.removeFirst()
        errors.addLast(now)
        if (errors.size == 3 || exhausted) {
            errors.clear()
            val count =
                when (failures) {
                    1 -> RetryCount.ONE
                    2 -> RetryCount.TWO
                    else -> RetryCount.THREE_OR_MORE
                }
            loop?.invoke(RecoveryContext(action, count))
        }
    }

    fun firstFrame(
        now: Long,
        player: Int?,
        youtube: Boolean?,
    ) {
        route =
            when {
                failedYouTube == true && youtube == false -> ConfirmedRecovery.NON_YOUTUBE_FALLBACK
                failedPlayer == null || player == null -> ConfirmedRecovery.UNKNOWN
                player == failedPlayer -> ConfirmedRecovery.IN_PLACE_RETRY
                else -> ConfirmedRecovery.RECREATED_PLAYER
            }
        sawFrame = true
        start?.let { metrics.displayed((now - it).coerceAtLeast(0), null) }
        start = null
    }

    // Called by the existing watchdog only after verified rendered playback advanced.
    fun progressed(now: Long) {
        if (!sawFrame) return
        firstFailureAt?.let { metrics.displayed(null, (now - it).coerceAtLeast(0), route) }
        reset()
    }

    fun reset() {
        start = null
        firstFailureAt = null
        failedPlayer = null
        failedYouTube = null
        route = ConfirmedRecovery.UNKNOWN
        sawFrame = false
        failures = 0
        errors.clear()
    }
}

internal enum class VideoCodec {
    AVC,
    HEVC,
    VP9,
    AV1,
    DOLBY_VISION,
    OTHER,
    ;

    companion object {
        fun fromMime(mime: String?) =
            when (mime) {
                "video/avc" -> AVC
                "video/hevc" -> HEVC
                "video/x-vnd.on2.vp9" -> VP9
                "video/av01" -> AV1
                "video/dolby-vision" -> DOLBY_VISION
                else -> OTHER
            }
    }
}

internal fun excessiveDrops(
    count: Int,
    elapsedMs: Long,
): Boolean = count >= 30 && elapsedMs in 1..5_000

internal fun staleCatalog(
    publishedMs: Long?,
    nowMs: Long,
): Boolean = publishedMs != null && publishedMs > 0 && nowMs - publishedMs >= 30L * 86_400_000
