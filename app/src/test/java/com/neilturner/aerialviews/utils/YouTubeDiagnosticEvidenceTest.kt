package com.neilturner.aerialviews.utils

import com.neilturner.aerialviews.providers.youtube.YouTubeBotBlockedException
import com.neilturner.aerialviews.youtube.core.YouTubeFailureCategory
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeout
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertSame
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.schabi.newpipe.extractor.downloader.Response
import org.schabi.newpipe.extractor.exceptions.AgeRestrictedContentException
import org.schabi.newpipe.extractor.exceptions.ContentNotAvailableException
import org.schabi.newpipe.extractor.exceptions.GeographicRestrictionException
import org.schabi.newpipe.extractor.exceptions.HttpResponseException
import org.schabi.newpipe.extractor.exceptions.ParsingException
import org.schabi.newpipe.extractor.exceptions.PrivateContentException
import org.schabi.newpipe.extractor.exceptions.ReCaptchaException
import org.schabi.newpipe.extractor.exceptions.SignInConfirmNotBotException
import java.net.ConnectException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import javax.net.ssl.SSLHandshakeException

internal class YouTubeDiagnosticEvidenceTest {
    @Test
    fun `a timed-out screensaver resolution is classified using its own deadline evidence`() =
        runTest {
            val f =
                runCatching {
                    resolveYouTube {
                        resolveWithinYouTubeDeadline(75L) {
                            delay(76L)
                            "unreachable"
                        }
                    }
                }.exceptionOrNull()
            requireNotNull(f)
            for (stage in listOf(YouTubeDiagnosticStage.STREAM_EXTRACTION, YouTubeDiagnosticStage.RETRY)) {
                val report = YouTubeDiagnosticEvidence.from(f, stage)
                assertEquals(YouTubeFailureCategory.TIMEOUT, report.reason)
                assertEquals(stage, report.stage)
                assertEquals(ResponseBucket.UNKNOWN, report.response)
            }
        }

    @Test
    fun `a resolver that completes before its own deadline returns unchanged`() =
        runTest {
            val value = Any()
            val resolved =
                resolveWithinYouTubeDeadline(75L) {
                    delay(74L)
                    value
                }
            assertSame(value, resolved)
        }

    @Test
    fun `parent cancellation is never reclassified as its own resolution timeout`() =
        runTest {
            var reports = 0
            val result =
                runCatching {
                    withTimeout(25L) {
                        resolveYouTube(report = { reports++ }) {
                            resolveWithinYouTubeDeadline(75L) {
                                delay(76L)
                                "unreachable"
                            }
                        }
                    }
                }
            assertTrue(result.exceptionOrNull() is CancellationException)
            assertEquals(0, reports)
        }

    private fun evidence(
        error: Throwable?,
        stage: YouTubeDiagnosticStage = YouTubeDiagnosticStage.STREAM_EXTRACTION,
    ) = YouTubeDiagnosticEvidence.from(error, stage)

    @Test
    fun `bounded extraction classifications use actual evidence without stringifying arbitrary exceptions`() {
        val cases =
            listOf(
                Exception("signed 403 private 429") to YouTubeFailureCategory.UNKNOWN_EXTRACTION_FAILURE,
                PrivateContentException("private") to YouTubeFailureCategory.VIDEO_PRIVATE,
                AgeRestrictedContentException("age") to YouTubeFailureCategory.AGE_RESTRICTION,
                GeographicRestrictionException("geo") to YouTubeFailureCategory.REGIONAL_RESTRICTION,
                ContentNotAvailableException("Video unavailable") to YouTubeFailureCategory.TEMPORARY_UNAVAILABLE,
                ContentNotAvailableException("This video has been removed by the uploader") to YouTubeFailureCategory.VIDEO_DELETED,
                ParsingException("missing player response") to YouTubeFailureCategory.YOUTUBE_API_CHANGE,
                ParsingException("Could not parse stream") to YouTubeFailureCategory.NEWPIPE_PARSING_FAILURE,
                SSLHandshakeException("redacted") to YouTubeFailureCategory.TLS_FAILURE,
                ConnectException() to YouTubeFailureCategory.NETWORK_OUTAGE,
                UnknownHostException() to YouTubeFailureCategory.DNS_FAILURE,
                SocketTimeoutException() to YouTubeFailureCategory.TIMEOUT,
                ReCaptchaException("YouTube rate-limited request (HTTP 429)", "https://fixture.invalid") to YouTubeFailureCategory.HTTP_429,
                SignInConfirmNotBotException("challenge") to YouTubeFailureCategory.BOT_CHALLENGE,
                YouTubeBotBlockedException(4) to YouTubeFailureCategory.RATE_LIMITED,
            )
        cases.forEach { (cause, expected) -> assertEquals(expected, evidence(Exception("outer", cause)).reason) }
        assertEquals(ResponseBucket.UNKNOWN, evidence(YouTubeBotBlockedException(4)).response)
        assertEquals(YouTubeFailureCategory.UNKNOWN_PLAYBACK_FAILURE, evidence(Exception(), YouTubeDiagnosticStage.ACTIVE_PLAYBACK).reason)
    }

    @Test
    fun `response status is not extracted from URL or generic error and expiry needs separate evidence`() {
        val example = HttpResponseException(Response(404, "Not found", emptyMap(), "", "https://fixture.invalid/403?sig=429"))
        assertEquals(ResponseBucket.OTHER_4XX, evidence(example).response)
        assertEquals(ResponseBucket.UNKNOWN, evidence(Exception("HTTP 403 from https://fixture.invalid/429")).response)
        assertEquals(YouTubeFailureCategory.MEDIA_DOWNLOAD_FAILURE, evidence(example, YouTubeDiagnosticStage.VIDEO_REQUEST).reason)
        val stage = YouTubeDiagnosticStage.AUDIO_REQUEST
        assertEquals(YouTubeFailureCategory.HTTP_403, YouTubeDiagnosticEvidence.from(null, stage, 403).reason)
        assertEquals(
            YouTubeFailureCategory.EXPIRED_STREAM_URL,
            YouTubeDiagnosticEvidence.from(null, stage, 403, expiredStreamVerified = true).reason,
        )
        assertEquals(
            YouTubeFailureCategory.HTTP_403,
            YouTubeDiagnosticEvidence.from(null, YouTubeDiagnosticStage.STREAM_EXTRACTION, 403, true).reason,
        )
        assertEquals(YouTubeFailureCategory.MEDIA_DOWNLOAD_FAILURE, YouTubeDiagnosticEvidence.from(null, stage, 410).reason)
    }
}
