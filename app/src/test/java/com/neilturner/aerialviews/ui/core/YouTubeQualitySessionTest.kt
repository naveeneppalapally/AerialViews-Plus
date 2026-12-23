package com.neilturner.aerialviews.ui.core

import androidx.media3.common.C
import com.neilturner.aerialviews.utils.PlaybackIssue
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

class YouTubeQualitySessionTest {
    private val s = YouTubeQualitySession(QualityRequest.BEST, 2160, QualityStream.DASH, 0)
    private var now = 0L

    private fun start() {
        s.state(now, wants = true, playing = false, loading = true)
        now += 1_000
        s.firstFrame(now)
        s.state(now, wants = true, playing = true, loading = false)
        s.available = 2160
        s.target = 2160
        s.targetBitrate = 8_000_000
        s.adaptive = true
        s.format(2160, 8_000_000)
    }

    private fun sample(
        ms: Long = 5_000,
        bytes: Long = 2_500_000L,
    ): PlaybackIssue? {
        now += ms
        return s.videoLoad(now, now, 1_000, bytes)
    }

    @Test fun sustainedFourKToHdRequiresElapsedTimeAndIndependentLoadEvidence() {
        start()
        repeat(4) { assertNull(sample()) }
        s.format(1080, 4_000_000)
        repeat(6) { assertNull(sample()) }
        assertEquals(PlaybackIssue.QUALITY_DEGRADATION, sample())
        assertEquals(1080, s.lowest)
        assertEquals(2160, s.previous)
        assertEquals(30_000, s.degradedMs)
        assertNull(sample())
        s.format(2160, 8_000_000)
        repeat(2) { assertNull(sample()) }
        assertFalse(s.restored)
        assertNull(sample())
        assertTrue(s.restored)
    }

    @Test fun startupRampAndUnrenderedMediaAreNotIncidents() {
        start()
        s.format(720, 1_000_000)
        repeat(3) { assertNull(sample()) }
        s.format(2160, 8_000_000)
        repeat(12) { assertNull(sample()) }
        val fresh = YouTubeQualitySession(QualityRequest.AUTO, 2160, QualityStream.HLS, now)
        fresh.state(now, true, true, false)
        fresh.adaptive = true
        fresh.target = 2160
        fresh.targetBitrate = 8_000_000
        fresh.format(360, 400_000)
        repeat(30) { assertNull(fresh.videoLoad(now + it * 10_000, now + it * 10_000, 500, 4_000_000)) }
    }

    @Test fun insufficientUnknownAndStaleBandwidthDoNotDiagnoseQuality() {
        start()
        s.format(720, 2_000_000)
        repeat(18) { assertNull(sample(bytes = 125_000)) }
        assertEquals(LinkEvidence.BELOW_INPUT_BITRATE, s.networkEvidence(now))
        repeat(18) { assertNull(sample(bytes = 0L)) }
        assertEquals(LinkEvidence.UNKNOWN, s.networkEvidence(now))
        repeat(18) { assertNull(sample(bytes = 500_000L)) }
        assertEquals(LinkEvidence.INCONCLUSIVE, s.networkEvidence(now))
        repeat(12) { assertNull(sample(21_000)) } // No continuity from widely separated loads.
    }

    @Test fun fastAudioMuxedOrUnknownLoadsCannotOutvoteSlowVideo() {
        start()
        s.format(1080, 2_000_000)
        repeat(16) {
            now += 5_000

            // Use the same track/data/codec filter used by the AnalyticsListener.
            fun load(
                track: Int,
                mime: String?,
                codecs: String?,
                bytes: Long,
            ): PlaybackIssue? =
                if (isVideoSegment(C.DATA_TYPE_MEDIA, track, mime, codecs, "https")) {
                    s.videoLoad(now, now, 1_000, bytes)
                } else {
                    null
                }
            assertNull(load(C.TRACK_TYPE_AUDIO, "audio/mp4a-latm", "mp4a.40.2", 9_000_000))
            assertNull(load(C.TRACK_TYPE_DEFAULT, "video/avc", "avc1.4d401f", 9_000_000))
            assertNull(load(C.TRACK_TYPE_VIDEO, "video/avc", "avc1.4d401f,mp4a.40.2", 9_000_000))
            assertNull(load(C.TRACK_TYPE_VIDEO, "video/avc", null, 9_000_000))
            assertNull(load(C.TRACK_TYPE_VIDEO, "video/avc", "avc1.4d401f", 125_000))
            assertEquals(LinkEvidence.BELOW_INPUT_BITRATE, s.networkEvidence(now))
        }
        assertFalse(isVideoSegment(C.DATA_TYPE_MANIFEST, C.TRACK_TYPE_VIDEO, "video/avc", "avc1.42e01f", "https"))
        assertFalse(isVideoSegment(C.DATA_TYPE_MEDIA_INITIALIZATION, C.TRACK_TYPE_VIDEO, "video/avc", "avc1.42e01f", "https"))
        assertFalse(isVideoSegment(C.DATA_TYPE_MEDIA, C.TRACK_TYPE_VIDEO, "video/avc", "avc1.42e01f", "file"))
    }

    @Test fun overlappingDuplicateAndPreSeekTransfersCannotSupplyHeadroom() {
        start()
        s.format(1080, 2_000_000)
        repeat(6) { assertNull(sample(bytes = 125_000)) } // genuinely slow video
        val end = now
        // Concurrent and duplicated transfers cannot be added to that video interval.
        repeat(20) { assertNull(s.videoLoad(now, end, 1_000, 9_000_000)) }
        assertNull(s.videoLoad(now + 300, end + 300, 950, 9_000_000))
        assertEquals(LinkEvidence.BELOW_INPUT_BITRATE, s.networkEvidence(now + 300))
        s.discontinuity(now + 500)
        assertNull(s.videoLoad(now + 1_000, now + 1_000, 1_000, 9_000_000))
        assertEquals(LinkEvidence.UNKNOWN, s.networkEvidence(now + 1_000))
        s.state(now + 1_500, false, false, false)
        assertNull(s.videoLoad(now + 5_000, now + 5_000, 2_000, 9_000_000))
        s.state(now + 6_000, true, true, false)
        assertNull(s.videoLoad(now + 7_000, now + 7_000, 2_000, 9_000_000))
        assertNull(s.videoLoad(now + 60_000, now + 10_000, 1_000, 9_000_000))
        assertEquals(LinkEvidence.UNKNOWN, s.networkEvidence(now + 60_000))
    }

    @Test fun shortOrRepeatedCallbacksDoNotCountAsDistinctPlaybackSamples() {
        start()
        s.format(1080, 2_000_000)
        sample(20_000)
        repeat(80) { assertNull(sample(ms = 0)) }
        repeat(30) { assertNull(sample(bytes = 16_000)) }
        assertNull(sample(ms = 0))
    }

    @Test fun realRendererRecoveryBetweenLoadSamplesRestartsTheLowQualityClock() {
        start()
        repeat(4) { assertNull(sample()) }
        s.format(1080, 4_000_000)
        repeat(5) { assertNull(sample()) }
        // No bandwidth callbacks between these two renderer inputs.
        now += 2_000
        s.tick(now)
        s.format(2160, 8_000_000)
        now += 2_000
        s.tick(now)
        s.format(1080, 4_000_000)
        assertNull(sample(1_000))
        repeat(5) { assertNull(sample()) }
        assertEquals(PlaybackIssue.QUALITY_DEGRADATION, sample())
    }

    @Test fun transientLastLowRenditionDoesNotBecomeLowestSustained() {
        start()
        repeat(4) { assertNull(sample()) }
        s.format(1080, 4_000_000)
        repeat(6) { assertNull(sample()) }
        s.format(360, 400_000)
        assertNull(sample())
        assertEquals(0, s.lowest)
        s.format(1080, 4_000_000)
        repeat(6) { assertNull(sample()) }
        assertEquals(PlaybackIssue.QUALITY_DEGRADATION, sample())
        assertEquals(1080, s.lowest)
    }

    @Test fun oldRebufferIsNotEvidenceOfCurrentOscillation() {
        start()
        repeat(4) { assertNull(sample()) }
        s.state(now, true, false, true)
        now += 1_500
        s.state(now, true, true, false)
        repeat(22) { assertNull(sample()) }
        repeat(24) {
            s.format(if (it % 2 == 0) 1080 else 2160, 4_000_000)
            assertNull(sample())
        }
    }

    @Test fun intentionallyFixedOrUnavailableAlternativesAreNotAnomalous() {
        start()
        s.adaptive = false
        s.format(720, 2_000_000)
        repeat(30) { assertNull(sample()) }
        s.adaptive = true
        s.target = 720
        repeat(30) { assertNull(sample()) }
        s.target = 0
        repeat(30) { assertNull(sample()) }
        assertEquals(QualityRequest.AUTO, QualityRequest.parse("Auto"))
        assertEquals(QualityRequest.BEST, QualityRequest.parse("best"))
        assertEquals(QualityRequest.UNKNOWN, QualityRequest.parse("malformed"))
    }

    @Test fun pausesBufferingAndSeeksCannotAccumulateApparentDegradation() {
        start()
        s.format(1080, 3_000_000)
        repeat(12) {
            assertNull(sample())
            assertNull(sample())
            s.state(now, false, false, false)
            assertNull(sample(120_000))
            s.state(now, true, true, false)
        }
        repeat(10) {
            assertNull(sample())
            s.discontinuity(now) // seek/discontinuity
        }
        s.state(now, true, false, true)
        repeat(20) { assertNull(sample()) }
        assertEquals(1, s.rebufferCount)
        assertEquals(100_000, s.rebufferLongestMs)
    }

    @Test fun rebufferCountsExcludeStartupAndOnlyCountWantedPlayback() {
        start()
        assertEquals(1_000, s.startupMs)
        assertEquals(0, s.rebufferCount)
        now += 9_000
        s.state(now, true, false, true)
        now += 3_000
        s.state(now, false, false, false)
        now += 60_000
        s.state(now, true, true, false)
        now += 11_000
        s.state(now, true, false, true)
        now += 7_000
        s.state(now, true, true, false)
        assertEquals(2, s.rebufferCount)
        assertEquals(7_000, s.rebufferLongestMs)
        assertEquals(10_000, s.rebufferTotalMs)
        assertEquals(20_000, s.playingMs)
    }

    @Test fun oscillationNeedsRepeatedLargeSwitchesHeadroomAndPlaybackImpact() {
        start()
        repeat(4) { assertNull(sample()) }
        repeat(8) {
            s.format(if (it % 2 == 0) 1080 else 2160, 4_000_000)
            assertNull(sample()) // normal ABR, no rebuffer
        }
        s.state(now, true, false, true)
        now += 4_000
        s.state(now, true, true, false)
        val seen = mutableListOf<PlaybackIssue>()
        repeat(14) {
            s.format(if (it % 2 == 0) 1080 else 2160, 4_000_000)
            sample()?.let(seen::add)
        }
        assertEquals(listOf(PlaybackIssue.QUALITY_OSCILLATION), seen)
    }
}
