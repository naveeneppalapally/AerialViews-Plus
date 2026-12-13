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
    fun `validates real 11-char bare IDs dash underscore URLs and detects invalid input before extraction`() {
        val seenIds = mutableListOf<String>()
        val runner =
            HealthHarnessRunner(
                streamFetcher = { cleanId ->
                    seenIds += cleanId
                    sampleStreams("https://example.invalid/$cleanId.mp4")
                },
                rangeProber = { _, maxBytes ->
                    YouTubeStreamSelectionCore.MediaRangeProbeResult(
                        httpStatus = 206,
                        bytesSampled = minOf(maxBytes, 16_384),
                        plausibleMedia = true,
                        latencyMs = 12L,
                        contentType = "video/mp4",
                    )
                },
                sleeper = {},
                nowIso = { "2026-12-12T00:00:00Z" },
            )

        val output =
            runner.runBatch(
                HarnessBatchInput(
                    requests =
                        listOf(
                            HarnessVideoRequest(videoId = "-_JVIb8Hrbc"),
                            HarnessVideoRequest(videoId = "https://www.youtube.com/watch?v=_5RY-70P0mM"),
                            HarnessVideoRequest(videoId = "https://youtu.be/dQw4w9WgXcQ?t=10"),
                            HarnessVideoRequest(videoId = "https://www.youtube.com/shorts/LXb3EKWsInQ"),
                            HarnessVideoRequest(videoId = "not-valid"),
                            HarnessVideoRequest(videoId = "https://www.youtube.com/watch"),
                        ),
                    retryAttempts = 2,
                    delayBetweenRequestsMs = 0L,
                ),
            )

        assertEquals(listOf("-_JVIb8Hrbc", "_5RY-70P0mM", "dQw4w9WgXcQ", "LXb3EKWsInQ"), seenIds)
        assertEquals(6, output.results.size)
        assertTrue(output.results.take(4).all { it.status == "OK" })
        assertEquals("FAILED", output.results[4].status)
        assertEquals(YouTubeFailureCategory.INVALID_VIDEO_INPUT.name, output.results[4].failureCategory)
        assertEquals("FAILED", output.results[5].status)
        assertEquals(YouTubeFailureCategory.INVALID_VIDEO_INPUT.name, output.results[5].failureCategory)
        assertFalse(output.extractorVersion.isBlank())
        assertFalse(output.extractorVersion == "unknown")
    }

    @Test
    fun `retries transient extraction failure with valid 11-char IDs and respects retries cap`() {
        val calls = mutableMapOf<String, AtomicInteger>()
        val sleeps = mutableListOf<Long>()
        val runner =
            HealthHarnessRunner(
                streamFetcher = { videoId ->
                    val count = calls.getOrPut(videoId) { AtomicInteger(0) }.incrementAndGet()
                    when (videoId) {
                        "transient11" -> {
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
                            HarnessVideoRequest(videoId = "transient11", quality = "1080p", probeBytes = 16_384),
                            HarnessVideoRequest(videoId = "botGateFail", quality = "2160p", probeBytes = 16_384),
                        ),
                    retryAttempts = 2,
                    delayBetweenRequestsMs = 100L,
                ),
            )

        assertEquals(2, calls["transient11"]?.get())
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

    @Test
    fun `screensaver and projectivy profiles probe distinct targets against DASH HLS and direct alternatives`() {
        val probedUrls = mutableListOf<String>()
        val validMp4Header =
            byteArrayOf(
                0x00,
                0x00,
                0x00,
                0x18,
                'f'.code.toByte(),
                't'.code.toByte(),
                'y'.code.toByte(),
                'p'.code.toByte(),
                'i'.code.toByte(),
                's'.code.toByte(),
                'o'.code.toByte(),
                'm'.code.toByte(),
                0x00,
                0x00,
                0x02,
                0x00,
                'i'.code.toByte(),
                's'.code.toByte(),
                'o'.code.toByte(),
                'm'.code.toByte(),
                'm'.code.toByte(),
                'p'.code.toByte(),
                '4'.code.toByte(),
                '1'.code.toByte(),
                0x00,
                0x00,
                0x00,
                0x20,
                'm'.code.toByte(),
                'o'.code.toByte(),
                'o'.code.toByte(),
                'v'.code.toByte(),
            ) + ByteArray(64)

        val runner =
            HealthHarnessRunner(
                streamFetcher = { cleanId ->
                    val itagVideo =
                        ItagItem(137, ItagItem.ItagType.VIDEO_ONLY, MediaFormat.MPEG_4, "1080p", 5_500_000).apply {
                            width = 1920
                            height = 1080
                            fps = 30
                        }
                    val vo1080 =
                        VideoStream
                            .Builder()
                            .setId("v137_$cleanId")
                            .setContent("https://cdn.invalid/$cleanId/direct_1080p.mp4", true)
                            .setMediaFormat(MediaFormat.MPEG_4)
                            .setDeliveryMethod(DeliveryMethod.PROGRESSIVE_HTTP)
                            .setIsVideoOnly(true)
                            .setResolution("1920x1080")
                            .setItagItem(itagVideo)
                            .build()
                    val itagAudio = ItagItem(140, ItagItem.ItagType.AUDIO, MediaFormat.M4A, "128kbps", 128_000)
                    val audio =
                        AudioStream
                            .Builder()
                            .setId("a140_$cleanId")
                            .setContent("https://cdn.invalid/$cleanId/audio.m4a", true)
                            .setMediaFormat(MediaFormat.M4A)
                            .setDeliveryMethod(DeliveryMethod.PROGRESSIVE_HTTP)
                            .setAverageBitrate(128_000)
                            .setItagItem(itagAudio)
                            .build()
                    when (cleanId) {
                        "dQw4w9WgXcQ", "-_JVIb8Hrbc" -> {
                            HealthHarnessRunner.ExtractedStreamsSnapshot(
                                title = "All alternatives",
                                progressiveStreams = emptyList(),
                                videoOnlyStreams = listOf(vo1080),
                                audioStreams = listOf(audio),
                                dashMpdUrl = "https://cdn.invalid/$cleanId/manifest.mpd",
                                hlsUrl = "https://cdn.invalid/$cleanId/master.m3u8",
                            )
                        }

                        else -> {
                            HealthHarnessRunner.ExtractedStreamsSnapshot(
                                title = "HLS fallback only",
                                progressiveStreams = emptyList(),
                                videoOnlyStreams = emptyList(),
                                audioStreams = emptyList(),
                                dashMpdUrl = null,
                                hlsUrl = "https://cdn.invalid/$cleanId/master.m3u8",
                            )
                        }
                    }
                },
                rangeProber = { url, maxBytes ->
                    probedUrls += url
                    val isPlausible =
                        when {
                            url.endsWith("manifest.mpd") -> {
                                YouTubeStreamSelectionCore.isPlausibleMediaSample(
                                    "<MPD xmlns=\"urn:mpeg:dash:schema:mpd:2011\"><Period/></MPD>".toByteArray(),
                                    "application/dash+xml",
                                )
                            }

                            url.endsWith("master.m3u8") -> {
                                YouTubeStreamSelectionCore.isPlausibleMediaSample(
                                    "#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6.0,\nseg0.ts\n".toByteArray(),
                                    "application/vnd.apple.mpegurl",
                                )
                            }

                            else -> {
                                YouTubeStreamSelectionCore.isPlausibleMediaSample(validMp4Header, "video/mp4")
                            }
                        }
                    YouTubeStreamSelectionCore.MediaRangeProbeResult(
                        httpStatus = 206,
                        bytesSampled = minOf(maxBytes, 65_536),
                        plausibleMedia = isPlausible,
                        latencyMs = 10L,
                    )
                },
                sleeper = {},
                nowIso = { "2026-12-12T00:00:00Z" },
            )

        val output =
            runner.runBatch(
                HarnessBatchInput(
                    requests =
                        listOf(
                            // Screensaver default matches CuratedRepository.extractStreams (preferManifests = true -> DASH MPD)
                            HarnessVideoRequest(videoId = "dQw4w9WgXcQ", playbackProfile = "screensaver"),
                            // Projectivy default matches YouTubeSourceRepository (preferManifests = false -> direct video + separate audio)
                            HarnessVideoRequest(videoId = "-_JVIb8Hrbc", playbackProfile = "projectivy"),
                            // HLS-only fallback when DASH & direct are absent
                            HarnessVideoRequest(videoId = "_5RY-70P0mM", playbackProfile = "screensaver"),
                        ),
                    retryAttempts = 1,
                    delayBetweenRequestsMs = 0L,
                ),
            )

        assertEquals(3, output.results.size)
        assertTrue(output.results.all { it.status == "OK" })
        assertEquals(
            listOf(
                "https://cdn.invalid/dQw4w9WgXcQ/manifest.mpd",
                "https://cdn.invalid/-_JVIb8Hrbc/direct_1080p.mp4",
                "https://cdn.invalid/_5RY-70P0mM/master.m3u8",
            ),
            probedUrls,
        )
        assertEquals("screensaver", output.results[0].playbackProfile)
        assertEquals("DASH_MANIFEST", output.results[0].selectedStreamKind)
        assertEquals("dash_mpd_manifest", output.results[0].probedTarget)
        assertFalse(output.results[0].separateAudioSelected)

        assertEquals("projectivy", output.results[1].playbackProfile)
        assertEquals("DIRECT_VIDEO_ONLY_WITH_SEPARATE_AUDIO", output.results[1].selectedStreamKind)
        assertEquals("direct_video_only_url", output.results[1].probedTarget)
        assertTrue(output.results[1].separateAudioSelected)

        assertEquals("HLS_MANIFEST", output.results[2].selectedStreamKind)
        assertEquals("hls_m3u8_manifest", output.results[2].probedTarget)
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
