package com.neilturner.aerialviews.ui.core

import com.neilturner.aerialviews.utils.DiagnosticValue
import com.neilturner.aerialviews.utils.PlaybackIssue

/** Item-local bounded state. The observer supplies monotonic time, never playback position. */
internal class YouTubeQualitySession(
    val request: QualityRequest,
    val displayHeight: Int,
    val stream: QualityStream,
    initialMs: Long,
) {
    var available = 0
    var target = 0
    var targetBitrate = 0
    var adaptive = false
    var initial = 0
    var previous = 0
    var input = 0
    var lowest = 0
    var switches = 0
    var bitrate = 0
    var bandwidth = 0L
        private set
    var lastEstimateMs = -1L
        private set
    var rebufferCount = 0
        private set
    var rebufferTotalMs = 0L
        private set
    var rebufferLongestMs = 0L
        private set
    var startupMs = -1L
        private set
    var playingMs = 0L
        private set
    var degradedMs = 0L
        private set
    var restored = false
        private set

    private var lastMs = initialMs
    private var play = false
    private var buffering = false
    private var wanted = false
    private var wantedMs = 0L
    private var rebufferMs = 0L
    private var lowSince = -1L
    private var lowBand = HeightBand.UNKNOWN
    private var lastRebufferAt = -1L
    private var priorHigh = 0
    private var evidenceSince = initialMs
    private var lastVideoLoadEnd = -1L
    private var lastTrustedSample = -1L
    private var goodSamples = 0
    private var highSince = -1L
    private var issueSent = false
    private var switchWindow = -1L
    private var recentSwitches = 0

    fun tick(now: Long) {
        val delta = (now - lastMs).coerceAtLeast(0)
        lastMs = now
        if (wanted) wantedMs += delta
        if (play && startupMs >= 0) playingMs += delta
        if (buffering) {
            rebufferMs += delta
            rebufferTotalMs += delta
            rebufferLongestMs = maxOf(rebufferLongestMs, rebufferMs)
        }
    }

    fun state(
        now: Long,
        wants: Boolean,
        playing: Boolean,
        loading: Boolean,
    ) {
        tick(now)
        val newBuffer = wants && loading && startupMs >= 0
        if (newBuffer) lastRebufferAt = playingMs
        if (newBuffer && !buffering) {
            rebufferCount = (rebufferCount + 1).coerceAtMost(999)
            rebufferMs = 0
        }
        if (play != (wants && playing)) discontinuity(now)
        wanted = wants
        play = wants && playing
        buffering = newBuffer
    }

    fun firstFrame(now: Long) {
        tick(now)
        if (startupMs < 0) startupMs = wantedMs
    }

    fun discontinuity(now: Long) {
        evidenceSince = now
        bandwidth = 0L
        lastEstimateMs = -1L
        interruptEpisode()
    }

    fun interruptEpisode() {
        lowSince = -1L
        lowBand = HeightBand.UNKNOWN
        highSince = -1L
        goodSamples = 0
        lastTrustedSample = -1L
        recentSwitches = 0
        switchWindow = -1L
    }

    fun format(
        height: Int,
        bits: Int,
    ) {
        bitrate = bits
        if (height <= 0) {
            input = 0
            interruptEpisode()
            return
        }
        // Renderer changes can occur between bandwidth callbacks. Do not stitch the low
        // time on either side of a real recovery (or a different low rendition) together.
        if (!isLow(height) || heightBucket(input) != heightBucket(height)) {
            lowSince = -1
            goodSamples = 0
        }
        if (height < target) highSince = -1
        if (initial == 0) initial = height
        if (input > 0 && heightBucket(input) != heightBucket(height)) {
            previous = input
            switches = (switches + 1).coerceAtMost(999)
            if (play && playingMs >= STARTUP_GRACE) {
                if (switchWindow < 0 || playingMs - switchWindow > 90_000) {
                    switchWindow = playingMs
                    recentSwitches = 0
                }
                recentSwitches++
            }
        }
        input = height
    }

    private fun isLow(height: Int) = target > 0 && height > 0 && height * 3L <= target * 2L

    /** End-to-end throughput for one completed video load, never summed across concurrent
     * loads. Unattributed traffic is left unknown, not promoted to link capacity. */
    fun videoLoad(
        now: Long,
        end: Long,
        loadMs: Long,
        bytes: Long,
    ): PlaybackIssue? {
        tick(now)
        if (!wanted || end !in evidenceSince..now || now - end > 20_000 || loadMs !in 100..end ||
            bytes < 65_536 || end - loadMs < maxOf(evidenceSince, lastVideoLoadEnd)
        ) {
            return null
        }
        lastVideoLoadEnd = end
        bandwidth = bytes.coerceAtMost(1_000_000_000_000L) * 8_000 / loadMs
        lastEstimateMs = end
        val observedPlayingMs = (playingMs - (now - end)).coerceAtLeast(0)
        if (!play || startupMs < 0 || observedPlayingMs < STARTUP_GRACE || input <= 0 ||
            displayHeight <= 0 || !adaptive || target < 1080 || targetBitrate <= 0
        ) {
            interruptEpisode()
            return null
        }
        // Headroom relative to a known eligible rendition, not a resolution-to-Mbps guess.
        if (bandwidth < 2L * targetBitrate) {
            interruptEpisode()
            return null
        }
        if (lastTrustedSample >= 0 && end - lastTrustedSample > 20_000) interruptEpisode()
        if (lastTrustedSample >= 0 && end - lastTrustedSample < 3_000) return null
        lastTrustedSample = end
        if (input >= target) {
            priorHigh = maxOf(priorHigh, input)
            if (highSince < 0) highSince = observedPlayingMs
            if (degradedMs > 0 && observedPlayingMs - highSince >= 10_000) restored = true
            lowSince = -1
            goodSamples = 0
        } else if (isLow(input)) {
            highSince = -1
            val band = heightBucket(input)
            if (lowSince < 0 || band != lowBand) {
                lowBand = band
                lowSince = observedPlayingMs
                goodSamples = 0
            }
            goodSamples++
            val duration = observedPlayingMs - lowSince
            if (duration >= 30_000 && goodSamples >= 4) {
                degradedMs = maxOf(degradedMs, duration)
                lowest = if (lowest == 0) input else minOf(lowest, input)
                restored = false
                if (!issueSent) {
                    issueSent = true
                    return PlaybackIssue.QUALITY_DEGRADATION
                }
            }
        } else {
            lowSince = -1
            highSince = -1
            goodSamples = 0
        }
        // Count disruptive, sustained toggles only with observed rebuffering and headroom.
        if (!issueSent && recentSwitches >= 6 && priorHigh >= target &&
            lastRebufferAt >= 0 && playingMs - lastRebufferAt in 0..90_000 &&
            switchWindow >= 0 && playingMs - switchWindow in 30_000..90_000
        ) {
            issueSent = true
            return PlaybackIssue.QUALITY_OSCILLATION
        }
        return null
    }

    fun networkEvidence(now: Long): LinkEvidence =
        when {
            lastEstimateMs < 0 || now - lastEstimateMs !in 0..20_000 -> LinkEvidence.UNKNOWN
            bitrate > 0 && bandwidth < bitrate -> LinkEvidence.BELOW_INPUT_BITRATE
            targetBitrate > 0 && bandwidth >= 2L * targetBitrate -> LinkEvidence.TARGET_HEADROOM
            else -> LinkEvidence.INCONCLUSIVE
        }

    companion object {
        private const val STARTUP_GRACE = 20_000L
    }
}

internal enum class QualityRequest(
    val cap: Int,
) : DiagnosticValue {
    AUTO(Int.MAX_VALUE),
    BEST(2160),
    HD(720),
    FHD(1080),
    QHD(1440),
    UHD(2160),
    UNKNOWN(0),
    ;

    companion object {
        fun parse(raw: String) =
            when (raw.lowercase()) {
                "auto" -> AUTO
                "best" -> BEST
                "720p" -> HD
                "1080p" -> FHD
                "1440p" -> QHD
                "2160p", "4k" -> UHD
                else -> UNKNOWN
            }
    }
}

internal enum class QualityStream : DiagnosticValue { DASH, HLS, DIRECT }

internal enum class LinkEvidence : DiagnosticValue { UNKNOWN, BELOW_INPUT_BITRATE, TARGET_HEADROOM, INCONCLUSIVE }

internal enum class HeightBand : DiagnosticValue { UNKNOWN, BELOW_720, HD, FHD, QHD, UHD }

internal fun heightBucket(height: Int) =
    when {
        height <= 0 -> HeightBand.UNKNOWN
        height < 720 -> HeightBand.BELOW_720
        height < 1080 -> HeightBand.HD
        height < 1440 -> HeightBand.FHD
        height < 2160 -> HeightBand.QHD
        else -> HeightBand.UHD
    }
