package com.neilturner.aerialviews.monitor

import com.neilturner.aerialviews.youtube.core.YouTubeFailureCategory
import com.neilturner.aerialviews.youtube.core.YouTubeStreamSelectionCore
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.schabi.newpipe.extractor.MediaFormat
import org.schabi.newpipe.extractor.exceptions.SignInConfirmNotBotException
import org.schabi.newpipe.extractor.services.youtube.ItagItem
import org.schabi.newpipe.extractor.stream.AudioStream
import org.schabi.newpipe.extractor.stream.DeliveryMethod
import org.schabi.newpipe.extractor.stream.StreamInfo
import org.schabi.newpipe.extractor.stream.VideoStream
import java.net.SocketTimeoutException
import java.util.concurrent.atomic.AtomicInteger

class HealthHarnessRunnerTest {
    @Test
    fun `retries transient extraction failure within cap and never retries bot gate`() {
        val calls = mutableMapOf<String, AtomicInteger>()
        val sleeps = mutableListOf<Long>()
        val runner =
            HealthHarnessRunner(
                streamFetcher = { videoId ->
                    val count = calls.getOrPut(videoId) { AtomicInteger(0) }.incrementAndGet()
                    when (videoId) {
                        "transientOk1" -> {
                            if (count == 1) {
                                throw SocketTimeoutException("Simulated transient timeout")
                            }
                            sampleStreams("https://example.invalid/stream.mp4?sig=SECRETTOKEN")
                        }

                        "botGateFail" -> {
                            throw SignInConfirmNotBotException("Sign in to confirm you're not a bot")
                        }

                        else -> {
                            error("Unexpected id $videoId")
                        }
                    }
                },
                rangeProber = { _, maxBytes ->
                    YouTubeStreamSelectionCore.MediaRangeProbeResult(
                        httpStatus = 206,
                        bytesSampled = minOf(maxBytes, 16_384),
                        plausibleMedia = true,
                        latencyMs = 25L,
                        contentType = "video/mp4",
                    )
                },
                sleeper = { delay -> sleeps += delay },
                nowIso = { "2026-12-12T00:00:00Z" },
            )

        val output =
            runner.runBatch(
                HarnessBatchInput(
                    requests =
                        listOf(
                            HarnessVideoRequest(videoId = "transientOk1", quality = "1080p", probeBytes = 16_384),
                            HarnessVideoRequest(videoId = "botGateFail", quality = "2160p", probeBytes = 16_384),
                        ),
                    retryAttempts = 2,
                    delayBetweenRequestsMs = 100L,
                ),
            )

        assertEquals(2, calls["transientOk1"]?.get())
        assertEquals(1, calls["botGateFail"]?.get())
        assertEquals("OK", output.results[0].status)
        assertEquals(1, output.results[0].retryCount)
        assertEquals(206, output.results[0].mediaHttpStatus)
        assertTrue(output.results[0].plausibleMedia)

        assertEquals("FAILED", output.results[1].status)
        assertEquals(YouTubeFailureCategory.BOT_CHALLENGE.name, output.results[1].failureCategory)
        assertFalse(output.results.toString().contains("SECRETTOKEN"))
        assertTrue(sleeps.isNotEmpty())
    }

    private fun sampleStreams(videoUrl: String): HealthHarnessRunner.ExtractedStreamsSnapshot {
        val itagVideo =
            ItagItem(137, ItagItem.ItagType.VIDEO_ONLY, MediaFormat.MPEG_4, "1080p", 5_000_000).apply {
                width = 1920
                height = 1080
                fps = 30
            }
        val video =
            VideoStream
                .Builder()
                .setId("v137")
                .setContent(videoUrl, true)
                .setMediaFormat(MediaFormat.MPEG_4)
                .setDeliveryMethod(DeliveryMethod.PROGRESSIVE_HTTP)
                .setIsVideoOnly(true)
                .setResolution("1080p")
                .setItagItem(itagVideo)
                .build()
        val itagAudio = ItagItem(140, ItagItem.ItagType.AUDIO, MediaFormat.M4A, "128kbps", 128_000)
        val audio =
            AudioStream
                .Builder()
                .setId("a140")
                .setContent("https://example.invalid/audio.m4a", true)
                .setMediaFormat(MediaFormat.M4A)
                .setDeliveryMethod(DeliveryMethod.PROGRESSIVE_HTTP)
                .setAverageBitrate(128_000)
                .setItagItem(itagAudio)
                .build()
        StreamInfo::class
        return HealthHarnessRunner.ExtractedStreamsSnapshot(
            title = "Synthetic Stream",
            progressiveStreams = emptyList(),
            videoOnlyStreams = listOf(video),
            audioStreams = listOf(audio),
            dashMpdUrl = null,
            hlsUrl = null,
        )
    }
}
