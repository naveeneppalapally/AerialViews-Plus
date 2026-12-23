package com.neilturner.aerialviews.utils

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

class PlaybackMetricsTest {
    private var now = 100L
    private val metrics = PlaybackMetrics()
    private var loops = 0
    private val session = PlaybackSession({ now }, metrics) { loops++ }

    @Test
    fun `first display counts once and multiple failures recover only once`() {
        session.failure()
        session.failure()
        now += 1200
        session.progressed() // A seek/position callback before any frame is not proof.
        session.firstFrame()
        session.firstFrame()
        assertEquals(0L, metrics.totals.recoveries)
        now += 300
        session.progressed()
        session.progressed()
        assertEquals(PlaybackTotals(1, 1200, 2, 1, 1500), metrics.totals)
        assertEquals(RecoveryTime.UNDER_10S, metrics.totals.meanRecoveryTime)
        val next = PlaybackSession({ now }, metrics)
        now += 800
        next.firstFrame()
        assertEquals(1000L, metrics.totals.meanStartupMs)
        assertEquals(2L, metrics.totals.starts)
        assertEquals(1L, metrics.totals.recoveries)
    }

    @Test
    fun `only three failures within a minute without intervening success count as a loop`() {
        session.failure()
        now += 60_001
        repeat(2) { session.failure() }
        assertEquals(0, loops)
        session.firstFrame()
        session.progressed()
        repeat(2) { session.failure() }
        assertEquals(0, loops)
        now += 60_000
        session.failure()
        assertEquals(1, loops)
        session.reset()
        session.firstFrame()
        session.progressed()
        assertEquals(1L, metrics.totals.recoveries)
    }

    @Test
    fun `blackout discards a pending startup and recovery`() {
        session.failure()
        session.reset()
        session.firstFrame()
        session.progressed()
        assertEquals(PlaybackTotals(failures = 1), metrics.totals)
    }

    @Test
    fun `photo first frame and manual reset do not confirm a repaired video`() {
        session.failure()
        session.firstFrame()
        session.imageDisplayed()
        session.progressed()
        session.failure()
        session.reset()
        session.firstFrame()
        session.progressed()
        assertEquals(0L, metrics.totals.recoveries)
        assertEquals(RecoveryTime.UNKNOWN, metrics.totals.meanRecoveryTime)
    }

    @Test
    fun `only actual replacement and source at confirmed progress identify recovery path`() {
        session.failure(player = 1, youtube = true)
        session.firstFrame(player = 2, youtube = false)
        assertEquals(ConfirmedRecovery.UNKNOWN, metrics.totals.lastRecovery)
        session.progressed()
        assertEquals(ConfirmedRecovery.NON_YOUTUBE_FALLBACK, metrics.totals.lastRecovery)
        session.failure(player = 2, youtube = true)
        session.firstFrame(player = 3, youtube = true)
        session.progressed()
        assertEquals(ConfirmedRecovery.RECREATED_PLAYER, metrics.totals.lastRecovery)
        session.failure(player = 3, youtube = true)
        session.firstFrame(player = 3, youtube = true)
        session.progressed()
        assertEquals(ConfirmedRecovery.IN_PLACE_RETRY, metrics.totals.lastRecovery)
    }

    @Test
    fun `exhausted real failure budget records action and bounded retry count even outside burst window`() {
        val events = mutableListOf<RecoveryContext>()
        val observed = PlaybackSession({ now }, metrics, events::add)
        repeat(2) {
            observed.failure()
            now += 60_001
        }
        observed.failure(RecoveryAction.DECODER_BUDGET_EXHAUSTED, exhausted = true)
        assertEquals(listOf(RecoveryContext(RecoveryAction.DECODER_BUDGET_EXHAUSTED, RetryCount.THREE_OR_MORE)), events)
        assertEquals(0L, metrics.totals.recoveries)
    }

    @Test
    fun `decoder reports are independently limited by allowlisted codec`() {
        val reports = mutableListOf<PlaybackDiagnostic>()
        val reporter = IssueReporter({ now }, reports::add)
        listOf("video/avc", "video/avc", "video/hevc", "video/av01", "video/x-vnd.on2.vp9", "private name", null).forEach {
            reporter.record(PlaybackIssue.DECODER_FAILURE, VideoCodec.fromMime(it))
        }
        assertEquals(listOf(VideoCodec.AVC, VideoCodec.HEVC, VideoCodec.AV1, VideoCodec.VP9, VideoCodec.OTHER), reports.map { it.codec })
        assertTrue(reports.all { it.message == "DECODER_FAILURE" })
    }

    @Test
    fun `drop bursts exclude slow accumulation and invalid intervals`() {
        assertFalse(excessiveDrops(29, 100))
        assertFalse(excessiveDrops(30, 0))
        assertFalse(excessiveDrops(30, 5001))
        assertTrue(excessiveDrops(30, 5000))
    }

    @Test
    fun `catalog age ignores missing and future publications`() {
        val month = 30L * 86_400_000
        assertFalse(staleCatalog(null, month))
        assertFalse(staleCatalog(0, month))
        assertFalse(staleCatalog(20, 10))
        assertFalse(staleCatalog(1, month))
        assertTrue(staleCatalog(1, month + 1))
    }
}
