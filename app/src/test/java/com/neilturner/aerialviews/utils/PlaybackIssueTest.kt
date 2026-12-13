package com.neilturner.aerialviews.utils

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.test.runTest
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertSame
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

class PlaybackIssueTest {
    @Test
    fun `each allowed failure has a distinct stable creation site with the original caller below it`() {
        val reports = mutableListOf<PlaybackDiagnostic>()
        val reporter = IssueReporter({ 0L }, reports::add)
        val expected =
            PlaybackIssue.entries.flatMap { issue ->
                if (issue == PlaybackIssue.DECODER_FAILURE) VideoCodec.entries.map { issue to it } else listOf(issue to null)
            }
        repeat(2) {
            expected.forEach { (issue, codec) -> reporter.record(issue, codec) }
        }
        reporter.record(PlaybackIssue.DECODER_FAILURE)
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
}
