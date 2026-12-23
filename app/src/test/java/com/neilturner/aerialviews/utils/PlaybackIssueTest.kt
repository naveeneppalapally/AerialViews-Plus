package com.neilturner.aerialviews.utils

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.test.runTest
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertSame
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

class PlaybackIssueTest {
    @Test
    fun `each allowed failure has a distinct stable creation site with the original caller below it`() {
        val reports = mutableListOf<PlaybackDiagnostic>()
        val expected =
            PlaybackIssue.entries.flatMap { issue ->
                if (issue == PlaybackIssue.DECODER_FAILURE) VideoCodec.entries.map { issue to it } else listOf(issue to null)
            }
        // Test every grouping site, independent of the separate eight-event process limit.
        expected.forEach { (issue, codec) ->
            val reporter = IssueReporter({ 0L }, reports::add)
            repeat(2) { reporter.record(issue, codec) }
            if (codec == VideoCodec.OTHER) reporter.record(issue)
        }
        assertEquals(expected, reports.map { it.issue to it.codec })
        val sites = reports.map { it.stackTrace.first().methodName }
        assertEquals(expected.size, sites.distinct().size)
        reports.forEach {
            assertEquals(it.issue.name, it.message)
            assertNull(it.cause)
            assertTrue(it.stackTrace.any { frame -> frame.className == javaClass.name })
        }
    }

    @Test
    fun `only a fixed category is sent and the original failure reaches fallback`() =
        runTest {
            val reports = mutableListOf<PlaybackDiagnostic>()
            val reporter = IssueReporter({ 0L }, reports::add)
            val failure = IllegalArgumentException("https://example.invalid/private?token=secret")
            val result =
                runCatching {
                    resolveYouTube({ reporter.record(PlaybackIssue.YOUTUBE_RESOLUTION) }) { throw failure }
                }
            assertSame(failure, result.exceptionOrNull())
            assertEquals("YOUTUBE_RESOLUTION", reports.single().message)
            assertNull(reports.single().cause)
        }

    @Test
    fun `successful extraction and cancellation do not report`() =
        runTest {
            var calls = 0
            assertEquals("resolved", resolveYouTube({ calls++ }) { "resolved" })
            val cancelled = CancellationException()
            val result = runCatching { resolveYouTube({ calls++ }) { throw cancelled } }
            assertSame(cancelled, result.exceptionOrNull())
            assertEquals(0, calls)
        }

    @Test
    fun `hourly limit is per category and an unavailable SDK cannot break playback`() {
        var now = 0L
        val sent = mutableListOf<String?>()
        val reporter =
            IssueReporter({ now }) {
                sent.add(it.message)
                error("SDK unavailable")
            }
        reporter.record(PlaybackIssue.AUDIO_OUTPUT)
        now = 3_599_999_999_999L
        reporter.record(PlaybackIssue.AUDIO_OUTPUT)
        reporter.record(PlaybackIssue.DECODER_FAILURE)
        now++
        reporter.record(PlaybackIssue.AUDIO_OUTPUT)
        assertEquals(listOf("AUDIO_OUTPUT", "DECODER_FAILURE", "AUDIO_OUTPUT"), sent)
    }

    private enum class Known : DiagnosticValue {
        HIGH,
        ;

        override fun toString() = "https://example.invalid/private?token=dummy"
    }

    private enum class Foreign { NOT_REVIEWED }

    @Test
    fun `bounded event context never takes raw values or leaks across items`() {
        val events = mutableListOf<PlaybackDiagnostic>()
        val reporter = IssueReporter({ 0L }, events::add)
        reporter.record(
            PlaybackIssue.YOUTUBE_RESOLUTION,
            null,
            DiagnosticField.REASON to Known.HIGH,
            DiagnosticField.SURFACE to Foreign.NOT_REVIEWED,
        )
        reporter.record(PlaybackIssue.DECODER_FAILURE, VideoCodec.AVC, DiagnosticField.CODEC to VideoCodec.AVC)
        assertEquals(mapOf(DiagnosticField.REASON to "HIGH"), events[0].fields)
        assertEquals(mapOf(DiagnosticField.CODEC to "AVC"), events[1].fields)
        assertNull(events[0].cause)
    }

    @Test
    fun `medium burst and total reserve capacity for high priority reports`() {
        var now = 0L
        val events = mutableListOf<PlaybackDiagnostic>()
        val reporter = IssueReporter({ now }, events::add)
        val medium = PlaybackIssue.entries.filterNot { it.highPriority }
        val high = PlaybackIssue.entries.filter { it.highPriority }
        medium.forEach { reporter.record(it) }
        assertEquals(medium.take(2), events.map { it.issue })
        now += 60_000_000_000L
        medium.forEach { reporter.record(it) }
        assertEquals(medium.take(4), events.map { it.issue })
        now += 3_600_000_000_000L
        medium.forEach { reporter.record(it) }
        high.forEach { reporter.record(it) }
        assertEquals(medium.take(4) + high.take(4), events.map { it.issue })
        now += 3_600_000_000_000L
        high.forEach { reporter.record(it) }
        assertEquals(8, events.size)
    }

    @Test
    fun `simultaneous callbacks claim a single report`() {
        val count = AtomicInteger()
        val reporter = IssueReporter({ 0L }) { count.incrementAndGet() }
        val pool = Executors.newFixedThreadPool(8)
        try {
            val start = CountDownLatch(1)
            val jobs =
                (1..32).map {
                    pool.submit {
                        start.await()
                        reporter.record(PlaybackIssue.FROZEN_VIDEO)
                    }
                }
            start.countDown()
            jobs.forEach { it.get(5, TimeUnit.SECONDS) }
            assertEquals(1, count.get())
        } finally {
            pool.shutdownNow()
        }
    }
}
