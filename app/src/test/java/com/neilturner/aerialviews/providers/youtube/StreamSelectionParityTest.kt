package com.neilturner.aerialviews.providers.youtube

import android.util.Log
import com.neilturner.aerialviews.youtube.core.YouTubeStreamSelectionCore
import com.neilturner.aerialviews.youtube.core.YouTubeStreamSelectionCore.DevicePlaybackProfile
import io.mockk.every
import io.mockk.mockkStatic
import io.mockk.unmockkStatic
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.DisplayName
import org.junit.jupiter.api.Test
import org.schabi.newpipe.extractor.MediaFormat
import org.schabi.newpipe.extractor.services.youtube.ItagItem
import org.schabi.newpipe.extractor.stream.AudioStream
import org.schabi.newpipe.extractor.stream.DeliveryMethod
import org.schabi.newpipe.extractor.stream.VideoStream

@DisplayName("Stream Selection Parity (App NewPipeHelper vs Shared Core)")
internal class StreamSelectionParityTest {
    @BeforeEach
    fun setUp() {
        mockkStatic(Log::class)
        every { Log.i(any(), any()) } returns 0
        every { Log.w(any(), any<String>()) } returns 0
    }

    @AfterEach
    fun tearDown() {
        unmockkStatic(Log::class)
    }

    @Test
    @DisplayName("App helper and shared core select identical streams across all quality, codec, HDR, fallback, and missing-audio cases")
    fun parityAcrossAllPlaybackScenarios() {
        val prog720 = videoStream(22, "avc1.64001F", "720p", 720, 2_800_000, MediaFormat.MPEG_4, videoOnly = false)
        val prog1080 = videoStream(37, "avc1.640028", "1080p", 1080, 5_000_000, MediaFormat.MPEG_4, videoOnly = false)
        val vo720 = videoStream(136, "avc1.4d401f", "720p", 720, 2_600_000, MediaFormat.MPEG_4, videoOnly = true)
        val vo1080Starved = videoStream(137, "avc1.640028", "1080p", 1080, 1_200_000, MediaFormat.MPEG_4, videoOnly = true)
        val vo1080Strong = videoStream(248, "vp09.00.40.08", "1080p", 1080, 5_200_000, MediaFormat.WEBM, videoOnly = true)
        val vo1440 = videoStream(271, "vp09.00.50.08", "1440p", 1440, 9_500_000, MediaFormat.WEBM, videoOnly = true)
        val vo2160Sdr = videoStream(313, "vp09.00.51.08", "2160p", 2160, 16_000_000, MediaFormat.WEBM, videoOnly = true)
        val vo2160Hdr = videoStream(337, "vp09.02.51.10", "2160p", 2160, 18_000_000, MediaFormat.WEBM, videoOnly = true)
        val vo2160Av1 = videoStream(401, "av01.0.12M.08", "2160p", 2160, 14_000_000, MediaFormat.WEBM, videoOnly = true)
        val audioAac = audioStream(140, "mp4a.40.2", 128_000)

        data class ParityCase(
            val name: String,
            val progressive: List<VideoStream>,
            val videoOnly: List<VideoStream>,
            val audio: List<AudioStream>,
            val dashUrl: String? = "https://cdn.example.com/manifest.mpd",
            val hlsUrl: String? = "https://cdn.example.com/master.m3u8",
            val quality: String = "1080p",
            val screenHeight: Int = 1080,
            val supportsUhd: Boolean = false,
            val hdrSupported: Boolean = true,
            val excludeAv1: Boolean = false,
            val preferVideoOnly: Boolean = true,
            val allowAdaptive: Boolean = true,
            val preferAdaptive: Boolean = false,
            val preferManifests: Boolean = false,
        )

        val cases =
            listOf(
                ParityCase("progressive 1080p", listOf(prog720, prog1080), emptyList(), emptyList(), preferVideoOnly = false),
                ParityCase("video-only + separate audio 1080p", listOf(prog720), listOf(vo720, vo1080Strong), listOf(audioAac)),
                ParityCase(
                    "720p quality ceiling",
                    listOf(prog720, prog1080),
                    listOf(vo720),
                    listOf(audioAac),
                    quality = "720p",
                    preferVideoOnly = false,
                ),
                ParityCase(
                    "1440p selection",
                    listOf(prog1080),
                    listOf(vo1080Strong, vo1440),
                    listOf(audioAac),
                    quality = "1440p",
                    screenHeight = 1440,
                ),
                ParityCase(
                    "2160p HDR vs SDR on HDR display",
                    listOf(prog1080),
                    listOf(vo2160Sdr, vo2160Hdr),
                    listOf(audioAac),
                    quality = "2160p",
                    screenHeight = 2160,
                    hdrSupported = true,
                ),
                ParityCase(
                    "2160p filters HDR on SDR display",
                    listOf(prog1080),
                    listOf(vo2160Sdr, vo2160Hdr),
                    listOf(audioAac),
                    quality = "2160p",
                    screenHeight = 2160,
                    hdrSupported = false,
                ),
                ParityCase(
                    "excludeAv1 drops AV1 when VP9 present",
                    emptyList(),
                    listOf(vo2160Av1, vo2160Sdr),
                    listOf(audioAac),
                    quality = "2160p",
                    screenHeight = 2160,
                    excludeAv1 = true,
                ),
                ParityCase("bitrate floor avoids starved 1080p", emptyList(), listOf(vo1080Starved, vo1080Strong), listOf(audioAac)),
                ParityCase(
                    "unsupported codec/res falls back to progressive",
                    listOf(prog720),
                    listOf(vo2160Av1),
                    emptyList(),
                    quality = "720p",
                ),
                ParityCase(
                    "DASH manifest preferred for 2160p adaptive",
                    emptyList(),
                    listOf(vo2160Sdr),
                    listOf(audioAac),
                    quality = "2160p",
                    screenHeight = 2160,
                    preferAdaptive = true,
                ),
                ParityCase(
                    "HLS manifest last fallback",
                    emptyList(),
                    emptyList(),
                    emptyList(),
                    dashUrl = null,
                    hlsUrl = "https://cdn.example.com/hls.m3u8",
                ),
                ParityCase("missing audio falls back to progressive then video-only", listOf(prog720), listOf(vo1080Strong), emptyList()),
                ParityCase("missing audio video-only only still returns fallback url", emptyList(), listOf(vo1080Strong), emptyList()),
                ParityCase(
                    "best on 1080p with UHD decoder steps to 1440p",
                    emptyList(),
                    listOf(vo1080Strong, vo1440, vo2160Sdr),
                    listOf(audioAac),
                    quality = "best",
                    screenHeight = 1080,
                    supportsUhd = true,
                ),
            )

        for (case in cases) {
            val appResult =
                NewPipeHelper.selectBestStreamUrlForTest(
                    progressiveStreams = case.progressive,
                    videoOnlyStreams = case.videoOnly,
                    audioStreams = case.audio,
                    dashUrl = case.dashUrl,
                    hlsUrl = case.hlsUrl,
                    screenHeight = case.screenHeight,
                    preferredQuality = case.quality,
                    preferVideoOnly = case.preferVideoOnly,
                    allowAdaptiveManifests = case.allowAdaptive,
                    preferAdaptiveManifests = case.preferAdaptive,
                    preferManifests = case.preferManifests,
                    hdrSupported = case.hdrSupported,
                    supportsUhdDecoding = case.supportsUhd,
                    excludeAv1 = case.excludeAv1,
                )
            val coreDecision =
                YouTubeStreamSelectionCore.selectBestStream(
                    progressiveStreams = case.progressive,
                    videoOnlyStreams = case.videoOnly,
                    audioStreams = case.audio,
                    dashUrl = case.dashUrl,
                    hlsUrl = case.hlsUrl,
                    preferredQuality = case.quality,
                    preferVideoOnly = case.preferVideoOnly,
                    allowAdaptiveManifests = case.allowAdaptive,
                    preferAdaptiveManifests = case.preferAdaptive,
                    preferManifests = case.preferManifests,
                    profile =
                        DevicePlaybackProfile(
                            screenHeight = case.screenHeight,
                            supportsUhdDecoding = case.supportsUhd,
                            hdrSupported = case.hdrSupported,
                            excludeAv1 = case.excludeAv1,
                            isAmlogicDevice = case.excludeAv1,
                        ),
                )

            assertEquals(coreDecision?.videoUrl, appResult?.videoUrl, "Video URL diverged for case: ${case.name}")
            assertEquals(coreDecision?.audioUrl.orEmpty(), appResult?.audioUrl.orEmpty(), "Audio URL diverged for case: ${case.name}")
        }
    }

    @Test
    @DisplayName("Aspect ratio rejection parity excludes portrait/4:3 streams identically")
    fun parityAspectRatioRejection() {
        val portrait = videoStream(999, "avc1.640028", "1080x1920", 1920, 5_000_000, MediaFormat.MPEG_4, videoOnly = false)
        assertEquals(
            false,
            YouTubeStreamSelectionCore.hasPreferredAspectRatioCandidate(listOf(portrait)),
        )
        assertEquals(
            NewPipeHelper.hasPreferredAspectRatioForTest("1080x1920"),
            YouTubeStreamSelectionCore.hasPreferredAspectRatio("1080x1920"),
        )
    }

    @Test
    @DisplayName("Production Screensaver vs Projectivy surface defaults match shared PlaybackSurface profiles")
    fun parityScreensaverAndProjectivyDefaultsWithDashHlsAndDirect() {
        val prog1080 = videoStream(37, "avc1.640028", "1080p", 1080, 5_000_000, MediaFormat.MPEG_4, videoOnly = false)
        val vo1080 = videoStream(248, "vp09.00.40.08", "1080p", 1080, 5_200_000, MediaFormat.WEBM, videoOnly = true)
        val audioAac = audioStream(140, "mp4a.40.2", 128_000)
        val dashUrl = "https://cdn.example.com/manifest.mpd"
        val hlsUrl = "https://cdn.example.com/master.m3u8"

        val profile = DevicePlaybackProfile(screenHeight = 1080, hdrSupported = false)

        // Screensaver (CuratedRepository.extractStreams: preferManifests = true) selects DASH manifest when present
        val screensaverApp =
            NewPipeHelper.selectBestStreamUrlForTest(
                progressiveStreams = listOf(prog1080),
                videoOnlyStreams = listOf(vo1080),
                audioStreams = listOf(audioAac),
                dashUrl = dashUrl,
                hlsUrl = hlsUrl,
                screenHeight = 1080,
                preferredQuality = "1080p",
                preferVideoOnly = YouTubeStreamSelectionCore.PlaybackSurface.SCREENSAVER.preferVideoOnly,
                allowAdaptiveManifests = YouTubeStreamSelectionCore.PlaybackSurface.SCREENSAVER.allowAdaptiveManifests,
                preferAdaptiveManifests = YouTubeStreamSelectionCore.PlaybackSurface.SCREENSAVER.preferAdaptiveManifests,
                preferManifests = YouTubeStreamSelectionCore.PlaybackSurface.SCREENSAVER.preferManifests,
                hdrSupported = false,
            )
        val screensaverCore =
            YouTubeStreamSelectionCore.selectBestStream(
                progressiveStreams = listOf(prog1080),
                videoOnlyStreams = listOf(vo1080),
                audioStreams = listOf(audioAac),
                dashUrl = dashUrl,
                hlsUrl = hlsUrl,
                preferredQuality = "1080p",
                preferVideoOnly = YouTubeStreamSelectionCore.PlaybackSurface.SCREENSAVER.preferVideoOnly,
                allowAdaptiveManifests = YouTubeStreamSelectionCore.PlaybackSurface.SCREENSAVER.allowAdaptiveManifests,
                preferAdaptiveManifests = YouTubeStreamSelectionCore.PlaybackSurface.SCREENSAVER.preferAdaptiveManifests,
                preferManifests = YouTubeStreamSelectionCore.PlaybackSurface.SCREENSAVER.preferManifests,
                profile = profile,
            )
        assertEquals(dashUrl, screensaverApp?.videoUrl)
        assertEquals(dashUrl, screensaverCore?.videoUrl)
        assertEquals(true, screensaverCore?.isDashManifest)

        // Projectivy (YouTubeSourceRepository: preferManifests = false) selects direct video-only + separate audio over DASH/HLS
        val projectivyApp =
            NewPipeHelper.selectBestStreamUrlForTest(
                progressiveStreams = listOf(prog1080),
                videoOnlyStreams = listOf(vo1080),
                audioStreams = listOf(audioAac),
                dashUrl = dashUrl,
                hlsUrl = hlsUrl,
                screenHeight = 1080,
                preferredQuality = "1080p",
                preferVideoOnly = YouTubeStreamSelectionCore.PlaybackSurface.PROJECTIVY.preferVideoOnly,
                allowAdaptiveManifests = YouTubeStreamSelectionCore.PlaybackSurface.PROJECTIVY.allowAdaptiveManifests,
                preferAdaptiveManifests = YouTubeStreamSelectionCore.PlaybackSurface.PROJECTIVY.preferAdaptiveManifests,
                preferManifests = YouTubeStreamSelectionCore.PlaybackSurface.PROJECTIVY.preferManifests,
                hdrSupported = false,
            )
        val projectivyCore =
            YouTubeStreamSelectionCore.selectBestStream(
                progressiveStreams = listOf(prog1080),
                videoOnlyStreams = listOf(vo1080),
                audioStreams = listOf(audioAac),
                dashUrl = dashUrl,
                hlsUrl = hlsUrl,
                preferredQuality = "1080p",
                preferVideoOnly = YouTubeStreamSelectionCore.PlaybackSurface.PROJECTIVY.preferVideoOnly,
                allowAdaptiveManifests = YouTubeStreamSelectionCore.PlaybackSurface.PROJECTIVY.allowAdaptiveManifests,
                preferAdaptiveManifests = YouTubeStreamSelectionCore.PlaybackSurface.PROJECTIVY.preferAdaptiveManifests,
                preferManifests = YouTubeStreamSelectionCore.PlaybackSurface.PROJECTIVY.preferManifests,
                profile = profile,
            )
        assertEquals(vo1080.getContent(), projectivyApp?.videoUrl)
        assertEquals(vo1080.getContent(), projectivyCore?.videoUrl)
        assertEquals(audioAac.getContent(), projectivyApp?.audioUrl)
        assertEquals(audioAac.getContent(), projectivyCore?.audioUrl)
        assertEquals(false, projectivyCore?.isDashManifest)

        // When DASH and direct streams are unavailable, both surfaces fall back identically to HLS
        val hlsOnlyScreensaver =
            NewPipeHelper.selectBestStreamUrlForTest(
                progressiveStreams = emptyList(),
                videoOnlyStreams = emptyList(),
                audioStreams = emptyList(),
                dashUrl = null,
                hlsUrl = hlsUrl,
                screenHeight = 1080,
                preferredQuality = "1080p",
                preferVideoOnly = true,
                allowAdaptiveManifests = true,
                preferAdaptiveManifests = false,
                preferManifests = true,
            )
        val hlsOnlyProjectivy =
            NewPipeHelper.selectBestStreamUrlForTest(
                progressiveStreams = emptyList(),
                videoOnlyStreams = emptyList(),
                audioStreams = emptyList(),
                dashUrl = null,
                hlsUrl = hlsUrl,
                screenHeight = 1080,
                preferredQuality = "1080p",
                preferVideoOnly = true,
                allowAdaptiveManifests = true,
                preferAdaptiveManifests = false,
                preferManifests = false,
            )
        assertEquals(hlsUrl, hlsOnlyScreensaver?.videoUrl)
        assertEquals(hlsUrl, hlsOnlyProjectivy?.videoUrl)
    }

    private fun videoStream(
        itag: Int,
        codec: String,
        resolution: String,
        height: Int,
        bitrate: Int,
        mediaFormat: MediaFormat,
        videoOnly: Boolean,
    ): VideoStream {
        val itagItem =
            ItagItem(
                itag,
                if (videoOnly) ItagItem.ItagType.VIDEO_ONLY else ItagItem.ItagType.VIDEO,
                mediaFormat,
                resolution,
                bitrate,
            ).apply {
                this.codec = codec
                this.height = height
                this.width = (height * 16) / 9
                this.fps = 30
            }
        return VideoStream
            .Builder()
            .setId("v_$itag")
            .setContent("https://cdn.example.com/v_$itag.mp4", true)
            .setMediaFormat(mediaFormat)
            .setDeliveryMethod(DeliveryMethod.PROGRESSIVE_HTTP)
            .setIsVideoOnly(videoOnly)
            .setResolution(resolution)
            .setItagItem(itagItem)
            .build()
    }

    private fun audioStream(
        itag: Int,
        codec: String,
        bitrate: Int,
    ): AudioStream {
        val itagItem =
            ItagItem(itag, ItagItem.ItagType.AUDIO, MediaFormat.M4A, "128kbps", bitrate).apply {
                this.codec = codec
            }
        return AudioStream
            .Builder()
            .setId("a_$itag")
            .setContent("https://cdn.example.com/a_$itag.m4a", true)
            .setMediaFormat(MediaFormat.M4A)
            .setDeliveryMethod(DeliveryMethod.PROGRESSIVE_HTTP)
            .setAverageBitrate(bitrate)
            .setItagItem(itagItem)
            .build()
    }
}
