package com.neilturner.aerialviews.youtube.core

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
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
import java.io.File
import java.net.ConnectException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import java.util.zip.GZIPInputStream

class YouTubeCoreTest {
    @Test
    fun `classifies exceptions accurately and restricts removal eligibility to explicit deleted or private`() {
        val explicitDeleted =
            YouTubeFailureClassifier.classifyThrowable(
                ContentNotAvailableException("This video has been removed by the uploader"),
            )
        val genericUnavailable =
            YouTubeFailureClassifier.classifyThrowable(
                ContentNotAvailableException("This video is no longer available"),
            )
        val regionNoLonger =
            YouTubeFailureClassifier.classifyThrowable(
                ContentNotAvailableException("This video is no longer available in your region"),
            )
        val copyrightClaim =
            YouTubeFailureClassifier.classifyThrowable(
                ContentNotAvailableException("This video is no longer available due to a copyright claim"),
            )
        val membersOnly =
            YouTubeFailureClassifier.classifyThrowable(
                ContentNotAvailableException("Join this channel to get access to members-only content"),
            )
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
        val invalidInput = YouTubeFailureClassifier.classifyThrowable(InvalidMonitorInputException("Invalid video ID"))

        assertEquals(YouTubeFailureCategory.VIDEO_DELETED, explicitDeleted)
        assertEquals(YouTubeFailureCategory.TEMPORARY_UNAVAILABLE, genericUnavailable)
        assertEquals(YouTubeFailureCategory.REGIONAL_RESTRICTION, regionNoLonger)
        assertEquals(YouTubeFailureCategory.TEMPORARY_UNAVAILABLE, copyrightClaim)
        assertEquals(YouTubeFailureCategory.TEMPORARY_UNAVAILABLE, membersOnly)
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
        assertEquals(YouTubeFailureCategory.INVALID_VIDEO_INPUT, invalidInput)

        assertTrue(YouTubeFailureClassifier.isRemovalEligible(explicitDeleted))
        assertTrue(YouTubeFailureClassifier.isRemovalEligible(priv))
        assertFalse(YouTubeFailureClassifier.isRemovalEligible(genericUnavailable))
        assertFalse(YouTubeFailureClassifier.isRemovalEligible(regionNoLonger))
        assertFalse(YouTubeFailureClassifier.isRemovalEligible(copyrightClaim))
        assertFalse(YouTubeFailureClassifier.isRemovalEligible(membersOnly))
        assertFalse(YouTubeFailureClassifier.isRemovalEligible(geo))
        assertFalse(YouTubeFailureClassifier.isRemovalEligible(bot))
        assertFalse(YouTubeFailureClassifier.isRemovalEligible(http429))
        assertFalse(YouTubeFailureClassifier.isRemovalEligible(http403))
        assertFalse(YouTubeFailureClassifier.isRemovalEligible(timeout))
        assertFalse(YouTubeFailureClassifier.isRemovalEligible(network))
        assertFalse(YouTubeFailureClassifier.isRemovalEligible(invalidInput))
    }

    @Test
    fun `extractVideoId supports bare IDs underscore dash URLs and rejects invalid inputs`() {
        // Bare 11-char IDs including leading '-' and '_'
        assertEquals("dQw4w9WgXcQ", YouTubeRequestConfig.extractVideoId("dQw4w9WgXcQ"))
        assertEquals("-_JVIb8Hrbc", YouTubeRequestConfig.extractVideoId("-_JVIb8Hrbc"))
        assertEquals("_5RY-70P0mM", YouTubeRequestConfig.extractVideoId("  _5RY-70P0mM  "))

        // Standard watch, short, embed, shorts, and live URLs
        assertEquals("dQw4w9WgXcQ", YouTubeRequestConfig.extractVideoId("https://www.youtube.com/watch?v=dQw4w9WgXcQ"))
        assertEquals("-yqNI2GfXMQ", YouTubeRequestConfig.extractVideoId("https://m.youtube.com/watch?feature=share&v=-yqNI2GfXMQ&t=12s"))
        assertEquals("dQw4w9WgXcQ", YouTubeRequestConfig.extractVideoId("https://youtu.be/dQw4w9WgXcQ?t=42"))
        assertEquals("_5YfKrqA82A", YouTubeRequestConfig.extractVideoId("https://www.youtube.com/embed/_5YfKrqA82A?autoplay=1"))
        assertEquals("dQw4w9WgXcQ", YouTubeRequestConfig.extractVideoId("https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ"))
        assertEquals("dQw4w9WgXcQ", YouTubeRequestConfig.extractVideoId("https://www.youtube.com/shorts/dQw4w9WgXcQ"))
        assertEquals("dQw4w9WgXcQ", YouTubeRequestConfig.extractVideoId("https://www.youtube.com/live/dQw4w9WgXcQ"))

        // Reject malformed IDs, non-YouTube domains, and endpoint paths without video IDs
        assertNull(YouTubeRequestConfig.extractVideoId(""))
        assertNull(YouTubeRequestConfig.extractVideoId("   "))
        assertNull(YouTubeRequestConfig.extractVideoId("shortId123"))
        assertNull(YouTubeRequestConfig.extractVideoId("tooLongVideo12"))
        assertNull(YouTubeRequestConfig.extractVideoId("bad!char#123"))
        assertNull(YouTubeRequestConfig.extractVideoId("has spaces1"))
        assertNull(YouTubeRequestConfig.extractVideoId("https://www.youtube.com/watch"))
        assertNull(YouTubeRequestConfig.extractVideoId("https://www.youtube.com/watch?v=short"))
        assertNull(YouTubeRequestConfig.extractVideoId("https://www.youtube.com/shorts/"))
        assertNull(YouTubeRequestConfig.extractVideoId("https://youtu.be/"))
        assertNull(YouTubeRequestConfig.extractVideoId("https://example.com/watch?v=dQw4w9WgXcQ"))
        assertNull(YouTubeRequestConfig.extractVideoId("ftp://youtube.com/watch?v=dQw4w9WgXcQ"))
    }

    @Test
    fun `dynamically validates every video ID in current approved catalog offline`() {
        val catalogDir =
            listOf(
                File("app/src/main/assets/youtube_catalog"),
                File("../app/src/main/assets/youtube_catalog"),
            ).firstOrNull { File(it, "current.json").exists() }
                ?: error("Could not locate youtube_catalog directory from ${File(".").absolutePath}")

        val manifest = Json.parseToJsonElement(File(catalogDir, "current.json").readText()).jsonObject
        val generation = manifest.getValue("generation").jsonPrimitive.content
        val gzipFile =
            listOf(
                File(catalogDir, "generations/$generation/catalog.gzip"),
                File(catalogDir, "generations/$generation.catalog.gzip"),
            ).firstOrNull(File::exists)
                ?: error("Could not locate catalog gzip for generation $generation")

        val rowsJson = GZIPInputStream(gzipFile.inputStream()).use { gz -> gz.readBytes().toString(Charsets.UTF_8) }
        val rows = Json.parseToJsonElement(rowsJson).jsonArray
        val uniqueIds =
            rows
                .mapNotNull {
                    it.jsonObject["videoId"]
                        ?.jsonPrimitive
                        ?.content
                        ?.trim()
                }.filter { it.isNotEmpty() }
                .distinct()

        assertTrue(uniqueIds.isNotEmpty(), "Expected non-empty approved catalog video IDs")
        val failedIds = uniqueIds.filter { id -> YouTubeRequestConfig.extractVideoId(id) != id }
        assertTrue(failedIds.isEmpty(), "Catalog IDs rejected by extractVideoId(): $failedIds")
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
