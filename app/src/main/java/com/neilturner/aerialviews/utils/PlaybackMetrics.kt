package com.neilturner.aerialviews.utils

// Process-local totals, never an event stream or a history of media items.
internal data class PlaybackTotals(
    val starts: Long = 0,
    val startupMs: Long = 0,
    val failures: Long = 0,
    val recoveries: Long = 0,
) {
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
        recovered: Boolean,
    ) {
        totals =
            totals.copy(
                starts = totals.starts + if (startupMs == null) 0 else 1,
                startupMs = totals.startupMs + (startupMs ?: 0),
                recoveries = totals.recoveries + if (recovered) 1 else 0,
            )
    }

    companion object {
        val process = PlaybackMetrics()
    }
}

// Owned by ScreenController so replacing ExoPlayer during error handling preserves the streak.
internal class PlaybackSession(
    private val clock: () -> Long,
    private val metrics: PlaybackMetrics = PlaybackMetrics.process,
    private val loop: () -> Unit = PlaybackIssue.FAILURE_LOOP::report,
) {
    private var start: Long? = clock()
    private var pendingRecovery = false
    private val errors = ArrayDeque<Long>(3)

    fun failure() {
        val now = clock()
        metrics.failure()
        pendingRecovery = true
        while (errors.isNotEmpty() && now - errors.first() > 60_000) errors.removeFirst()
        errors.addLast(now)
        if (errors.size == 3) {
            errors.clear()
            loop()
        }
    }

    fun displayed() {
        if (start == null && !pendingRecovery) return
        metrics.displayed(start?.let { (clock() - it).coerceAtLeast(0) }, pendingRecovery)
        reset()
    }

    fun reset() {
        start = null
        pendingRecovery = false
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
