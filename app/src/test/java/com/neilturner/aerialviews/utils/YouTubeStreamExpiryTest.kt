package com.neilturner.aerialviews.utils

import android.net.Uri
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.HttpDataSource.InvalidResponseCodeException
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.videos.AerialMedia
import io.mockk.every
import io.mockk.mockk
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test
import java.time.Instant
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.util.Locale

internal class YouTubeStreamExpiryTest {
    // Synthetic only: a real Media3 HTTP failure and DataSpec, with Android's Uri stub
    // supplied on the JVM. No DNS, media fetch, header export, or Firebase backend.
    private val now = Instant.now().epochSecond
    private val endpoint = "https://r1.googlevideo.com/videoplayback"
    private val query = "expire=${now - 600}&sparams=expire%2Citag&sig=fixture-only"
    private val address = "$endpoint?$query"

    private fun date(second: Long) =
        DateTimeFormatter
            .ofPattern("EEE, dd MMM uuuu HH:mm:ss 'GMT'", Locale.US)
            .withZone(ZoneOffset.UTC)
            .format(Instant.ofEpochSecond(second))

    private fun uri(value: String): Uri =
        mockk<Uri>().also {
            every { it.toString() } returns value
            every { it.path } returns "/videoplayback"
        }

    private fun evidence(
        url: String = address,
        code: Int = 403,
        headers: Map<String, List<String>> = mapOf("Date" to listOf(date(now))),
        audio: Boolean = false,
        staleItem: Boolean = false,
        source: AerialMediaSource = AerialMediaSource.YOUTUBE,
    ): Map<DiagnosticField, String> {
        val failed = uri(url)
        val selected = if (audio || staleItem) uri("https://fixture.invalid/other") else failed
        val media = AerialMedia(uri = selected, source = source, audioStreamUrl = if (audio) url else "")
        val error = InvalidResponseCodeException(code, null, null, headers, DataSpec.Builder().setUri(failed).build(), ByteArray(0))
        return PlaybackFailureEvidence.fields(error, media, rendered = true).associate { (key, v) -> key to v.name }
    }

    @Test
    fun `selected CDN video and audio with independently elapsed deadline produce only bounded fields`() {
        for ((audio, code) in listOf(false to 403, true to 410)) {
            assertEquals(
                mapOf(
                    DiagnosticField.STAGE to if (audio) "AUDIO_REQUEST" else "VIDEO_REQUEST",
                    DiagnosticField.REASON to "EXPIRED_STREAM_URL",
                    DiagnosticField.HTTP_STATUS to "HTTP_$code",
                ),
                evidence(audio = audio, code = code),
            )
        }
    }

    @Test
    fun `only a complete canonical HTTP date corroborates expiry`() {
        val canonical = date(now)
        val noWeekday = canonical.substringAfter(", ")
        val noSeconds = canonical.dropLast(7) + " GMT"
        assertEquals(
            listOf("EXPIRED_STREAM_URL", "HTTP_403", "HTTP_403"),
            listOf(canonical, noWeekday, noSeconds).map { value ->
                evidence(headers = mapOf("Date" to listOf(value)))[DiagnosticField.REASON]
            },
        )
    }

    @Test
    fun `unbound or ambiguous metadata and other statuses never diagnose expiry`() {
        val ambiguous =
            listOf(
                "$endpoint?expire=${now - 600}",
                address.replace("sparams=expire%2Citag", "sparams=itag"),
                address.replace("sig=fixture-only", "sig="),
                "$address&expire=${now + 600}",
                address.replace("${now - 600}", "${now + 600}"),
                address.replace("${now - 600}", "1111111111111111111111111"),
                address.replace(".googlevideo.com/", ".googlevideo.com.example.invalid/"),
                address.replace("https://", "http://"),
                address.replace("https://", "https://user@"),
                address.replace("/videoplayback", "/other"),
            )
        for (url in ambiguous) assertEquals("HTTP_403", evidence(url = url)[DiagnosticField.REASON])
        assertEquals("HTTP_403", evidence(headers = emptyMap())[DiagnosticField.REASON])
        assertEquals("HTTP_403", evidence(headers = mapOf("Date" to listOf("not an HTTP date")))[DiagnosticField.REASON])
        assertEquals("HTTP_403", evidence(headers = mapOf("Date" to listOf(date(now), date(now))))[DiagnosticField.REASON])
        assertEquals("HTTP_403", evidence(headers = mapOf("Date" to listOf(date(now + 86_400))))[DiagnosticField.REASON])
        assertEquals("HTTP_403", evidence(headers = mapOf("Date" to listOf(date(now - 1_000))))[DiagnosticField.REASON])
        assertEquals("HTTP_403", evidence(staleItem = true)[DiagnosticField.REASON])
        assertEquals("HTTP_429", evidence(code = 429)[DiagnosticField.REASON])
        assertEquals(mapOf(DiagnosticField.STAGE to "ACTIVE_PLAYBACK"), evidence(source = AerialMediaSource.UNKNOWN))
    }
}
