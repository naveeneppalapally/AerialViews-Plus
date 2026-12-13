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
        session.displayed()
        session.displayed()
        assertEquals(PlaybackTotals(1, 1200, 2, 1), metrics.totals)
        val next = PlaybackSession({ now }, metrics)
        now += 800
        next.displayed()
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
        session.displayed()
        repeat(2) { session.failure() }
        assertEquals(0, loops)
        now += 60_000
        session.failure()
        assertEquals(1, loops)
        session.reset()
        session.displayed()
        assertEquals(1L, metrics.totals.recoveries)
    }

    @Test
    fun `blackout discards a pending startup and recovery`() {
        session.failure()
        session.reset()
        session.displayed()
        assertEquals(PlaybackTotals(failures = 1), metrics.totals)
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
