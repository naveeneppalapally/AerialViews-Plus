package com.neilturner.aerialviews.youtube.core

import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okio.Buffer
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.schabi.newpipe.extractor.exceptions.AgeRestrictedContentException
import org.schabi.newpipe.extractor.exceptions.ContentNotAvailableException
import org.schabi.newpipe.extractor.exceptions.GeographicRestrictionException
import org.schabi.newpipe.extractor.exceptions.ParsingException
import org.schabi.newpipe.extractor.exceptions.PrivateContentException
import org.schabi.newpipe.extractor.exceptions.ReCaptchaException
import org.schabi.newpipe.extractor.exceptions.SignInConfirmNotBotException
import java.net.ConnectException
import java.net.SocketTimeoutException
import java.net.UnknownHostException

class YouTubeCoreTest {
    @Test
    fun `classifies exceptions accurately and restricts removal eligibility to deleted or private`() {
        val deleted = YouTubeFailureClassifier.classifyThrowable(ContentNotAvailableException("This video is no longer available"))
        val priv = YouTubeFailureClassifier.classifyThrowable(PrivateContentException("This video is private"))
        val geo = YouTubeFailureClassifier.classifyThrowable(GeographicRestrictionException("Not available in your country"))
        val age = YouTubeFailureClassifier.classifyThrowable(AgeRestrictedContentException("Sign in to confirm your age"))
        val bot = YouTubeFailureClassifier.classifyThrowable(SignInConfirmNotBotException("Sign in to confirm you're not a bot"))
        val http429 = YouTubeFailureClassifier.classifyThrowable(ReCaptchaException("HTTP 429", "https://youtube.com"))
        val dns = YouTubeFailureClassifier.classifyThrowable(UnknownHostException("youtube.com"))
        val timeout = YouTubeFailureClassifier.classifyThrowable(SocketTimeoutException("Read timed out"))
        val network = YouTubeFailureClassifier.classifyThrowable(ConnectException("Network unreachable"))
        val apiChange = YouTubeFailureClassifier.classifyThrowable(ParsingException("Could not get innertube visitorData"))
        val parsing = YouTubeFailureClassifier.classifyThrowable(ParsingException("Unexpected layout element"))
        val http403 = YouTubeFailureClassifier.classifyMediaProbeFailure(403, null, false)
        val expired = YouTubeFailureClassifier.classifyMediaProbeFailure(410, null, false)

        assertEquals(YouTubeFailureCategory.VIDEO_DELETED, deleted)
        assertEquals(YouTubeFailureCategory.VIDEO_PRIVATE, priv)
        assertEquals(YouTubeFailureCategory.REGIONAL_RESTRICTION, geo)
        assertEquals(YouTubeFailureCategory.AGE_RESTRICTION, age)
        assertEquals(YouTubeFailureCategory.BOT_CHALLENGE, bot)
        assertEquals(YouTubeFailureCategory.HTTP_429, http429)
        assertEquals(YouTubeFailureCategory.DNS_FAILURE, dns)
        assertEquals(YouTubeFailureCategory.TIMEOUT, timeout)
        assertEquals(YouTubeFailureCategory.NETWORK_OUTAGE, network)
        assertEquals(YouTubeFailureCategory.YOUTUBE_API_CHANGE, apiChange)
        assertEquals(YouTubeFailureCategory.NEWPIPE_PARSING_FAILURE, parsing)
        assertEquals(YouTubeFailureCategory.HTTP_403, http403)
        assertEquals(YouTubeFailureCategory.EXPIRED_STREAM_URL, expired)

        assertTrue(YouTubeFailureClassifier.isRemovalEligible(deleted))
        assertTrue(YouTubeFailureClassifier.isRemovalEligible(priv))
        assertFalse(YouTubeFailureClassifier.isRemovalEligible(geo))
        assertFalse(YouTubeFailureClassifier.isRemovalEligible(bot))
        assertFalse(YouTubeFailureClassifier.isRemovalEligible(http429))
        assertFalse(YouTubeFailureClassifier.isRemovalEligible(http403))
        assertFalse(YouTubeFailureClassifier.isRemovalEligible(timeout))
        assertFalse(YouTubeFailureClassifier.isRemovalEligible(network))
    }

    @Test
    fun `sanitizeDiagnostic redacts signed urls tokens and sensitive headers`() {
        val raw =
            "Failed https://rr3---sn.googlevideo.com/videoplayback?id=abc&sig=SECRET123&token=TOK9 " +
                "Authorization: Bearer topsecret Cookie: SID=xyz"
        val sanitized = YouTubeFailureClassifier.sanitizeDiagnostic(raw)

        assertFalse(sanitized.contains("googlevideo.com"))
        assertFalse(sanitized.contains("SECRET123"))
        assertFalse(sanitized.contains("TOK9"))
        assertFalse(sanitized.contains("topsecret"))
        assertFalse(sanitized.contains("SID=xyz"))
        assertTrue(sanitized.contains("REDACTED"))
    }

    @Test
    fun `probeBoundedMediaRange accepts MP4 206 range with app headers and rejects HTML or 403`() {
        MockWebServer().use { server ->
            val mp4Header =
                byteArrayOf(0x00, 0x00, 0x00, 0x18, 'f'.code.toByte(), 't'.code.toByte(), 'y'.code.toByte(), 'p'.code.toByte()) +
                    ByteArray(128)
            server.enqueue(
                MockResponse()
                    .setResponseCode(206)
                    .setHeader("Content-Type", "video/mp4")
                    .setBody(Buffer().write(mp4Header)),
            )
            server.enqueue(
                MockResponse()
                    .setResponseCode(200)
                    .setHeader("Content-Type", "text/html")
                    .setBody("<html><body>Captcha required</body></html>"),
            )
            server.enqueue(MockResponse().setResponseCode(403))

            val client = YouTubeOkHttpDownloader.defaultHttpClient()

            val okProbe = YouTubeStreamSelectionCore.probeBoundedMediaRange(client, server.url("/ok.mp4").toString(), maxBytes = 65_536)
            val recorded = server.takeRequest()
            assertEquals("bytes=0-65535", recorded.getHeader("Range"))
            assertEquals(YouTubeRequestConfig.USER_AGENT, recorded.getHeader("User-Agent"))
            assertEquals(206, okProbe.httpStatus)
            assertTrue(okProbe.plausibleMedia)
            assertNull(okProbe.failureCategory)

            val htmlProbe = YouTubeStreamSelectionCore.probeBoundedMediaRange(client, server.url("/html").toString())
            assertFalse(htmlProbe.plausibleMedia)
            assertEquals(YouTubeFailureCategory.MEDIA_DOWNLOAD_FAILURE, htmlProbe.failureCategory)

            val forbiddenProbe = YouTubeStreamSelectionCore.probeBoundedMediaRange(client, server.url("/403").toString())
            assertFalse(forbiddenProbe.plausibleMedia)
            assertEquals(YouTubeFailureCategory.HTTP_403, forbiddenProbe.failureCategory)
        }
    }
}
