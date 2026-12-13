package com.neilturner.aerialviews.providers.youtube

import android.util.Log
import io.mockk.every
import io.mockk.mockkStatic
import io.mockk.unmockkStatic
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.DisplayName
import org.junit.jupiter.api.Test
import org.schabi.newpipe.extractor.MediaFormat
import org.schabi.newpipe.extractor.services.youtube.ItagItem
import org.schabi.newpipe.extractor.stream.AudioStream
import org.schabi.newpipe.extractor.stream.VideoStream

@DisplayName("YouTube Quality and Codec Selection Matrix Tests")
internal class QualityAndCodecSelectionTest {
    @BeforeEach
    fun setUp() {
        mockkStatic(Log::class)
        every { Log.i(any(), any()) } returns 0
        every { Log.w(any(), any<String>()) } returns 0
        every { Log.d(any(), any()) } returns 0
        every { Log.e(any(), any()) } returns 0
    }

    @AfterEach
    fun tearDown() {
        unmockkStatic(Log::class)
    }

    @Test
    @DisplayName("Should select exact user-preferred resolution across 720p, 1080p, 1440p, and 4K")
    fun testUserPreferredResolutionSelection() {
        val streams =
            listOf(
                videoStream(136, "avc1.4d401f", 720, 3_000_000, MediaFormat.MPEG_4),
                videoStream(137, "avc1.640028", 1080, 6_000_000, MediaFormat.MPEG_4),
                videoStream(271, "vp09.00.50.08", 1440, 12_000_000, MediaFormat.WEBM),
                videoStream(313, "vp09.00.51.08", 2160, 22_000_000, MediaFormat.WEBM),
            )
        val audio = listOf(audioStream(140, "mp4a.40.2", 128_000, MediaFormat.M4A))

        val s720 =
            NewPipeHelper.selectBestStreamUrlForTest(
                videoOnlyStreams = streams,
                audioStreams = audio,
                screenHeight = 2160,
                preferredQuality = "720p",
                preferManifests = false,
            )
        val s1080 =
            NewPipeHelper.selectBestStreamUrlForTest(
                videoOnlyStreams = streams,
                audioStreams = audio,
                screenHeight = 2160,
                preferredQuality = "1080p",
                preferManifests = false,
            )
        val s1440 =
            NewPipeHelper.selectBestStreamUrlForTest(
                videoOnlyStreams = streams,
                audioStreams = audio,
                screenHeight = 2160,
                preferredQuality = "1440p",
                preferManifests = false,
            )
        val s2160 =
            NewPipeHelper.selectBestStreamUrlForTest(
                videoOnlyStreams = streams,
                audioStreams = audio,
                screenHeight = 2160,
                preferredQuality = "4k",
                preferManifests = false,
            )

        assertEquals("https://example.com/136", s720?.videoUrl)
        assertEquals("https://example.com/137", s1080?.videoUrl)
        assertEquals("https://example.com/271", s1440?.videoUrl)
        assertEquals("https://example.com/313", s2160?.videoUrl)
        assertEquals("https://example.com/audio/140", s2160?.audioUrl)
    }

    @Test
    @DisplayName("Should fall back cleanly when preferred resolution is unavailable")
    fun testFallbackWhenPreferredQualityUnavailable() {
        val streamsOnly720And1080 =
            listOf(
                videoStream(136, "avc1.4d401f", 720, 3_000_000, MediaFormat.MPEG_4),
                videoStream(137, "avc1.640028", 1080, 6_000_000, MediaFormat.MPEG_4),
            )
        val selected =
            NewPipeHelper.selectBestVideoStreamForTest(
                streams = streamsOnly720And1080,
                targetHeight = 2160,
                supportedItags = setOf(136, 137),
            )
        assertEquals(137, selected?.getItag())

        // 720p-only source when targeting 1080p falls back to 720p.
        val only720 = listOf(videoStream(136, "avc1.4d401f", 720, 3_000_000, MediaFormat.MPEG_4))
        val selected720 =
            NewPipeHelper.selectBestVideoStreamForTest(
                streams = only720,
                targetHeight = 1080,
                supportedItags = setOf(136),
            )
        assertEquals(136, selected720?.getItag())
    }

    @Test
    @DisplayName("Should prefer VP9 over AVC and AV1 when all are supported at same resolution")
    fun testCodecPriorityPrefersVp9ThenAvcThenAv1() {
        val selectedVp9 =
            NewPipeHelper.selectBestVideoStreamForTest(
                streams =
                    listOf(
                        videoStream(399, "av01.0.08M.08", 1080, 5_000_000, MediaFormat.MPEG_4),
                        videoStream(137, "avc1.640028", 1080, 5_000_000, MediaFormat.MPEG_4),
                        videoStream(248, "vp09.00.40.08", 1080, 5_000_000, MediaFormat.WEBM),
                    ),
                targetHeight = 1080,
                supportedItags = setOf(399, 137, 248),
            )
        assertEquals(248, selectedVp9?.getItag())

        // When VP9 is unsupported, select AVC over AV1.
        val selectedAvc =
            NewPipeHelper.selectBestVideoStreamForTest(
                streams =
                    listOf(
                        videoStream(399, "av01.0.08M.08", 1080, 5_000_000, MediaFormat.MPEG_4),
                        videoStream(137, "avc1.640028", 1080, 5_000_000, MediaFormat.MPEG_4),
                        videoStream(248, "vp09.00.40.08", 1080, 5_000_000, MediaFormat.WEBM),
                    ),
                targetHeight = 1080,
                supportedItags = setOf(399, 137),
                unsupportedItags = setOf(248),
            )
        assertEquals(137, selectedAvc?.getItag())
    }

    @Test
    @DisplayName("Should reject unsupported codecs unless allowUnsupportedFallback is enabled")
    fun testUnsupportedCodecAndResolutionFallback() {
        val av1Only =
            listOf(
                videoStream(401, "av01.0.12M.08", 2160, 18_000_000, MediaFormat.MPEG_4),
            )
        assertNull(
            NewPipeHelper.selectBestVideoStreamForTest(
                streams = av1Only,
                targetHeight = 2160,
                allowUnsupportedFallback = false,
                unsupportedItags = setOf(401),
            ),
        )
        val fallbackSelected =
            NewPipeHelper.selectBestVideoStreamForTest(
                streams = av1Only,
                targetHeight = 2160,
                allowUnsupportedFallback = true,
                unsupportedItags = setOf(401),
            )
        assertEquals(401, fallbackSelected?.getItag())
    }

    @Test
    @DisplayName("Should map display capabilities to conservative default YouTube quality")
    fun testDefaultQualityForDisplayMatrix() {
        assertEquals("2160p", YouTubeFeature.defaultQualityForDisplay(2160, supportsUhdDecoding = true))
        assertEquals("1440p", YouTubeFeature.defaultQualityForDisplay(1440, supportsUhdDecoding = false))
        assertEquals("1440p", YouTubeFeature.defaultQualityForDisplay(1080, supportsUhdDecoding = true))
        assertEquals("1080p", YouTubeFeature.defaultQualityForDisplay(1080, supportsUhdDecoding = false))
        assertEquals("1080p", YouTubeFeature.defaultQualityForDisplay(720, supportsUhdDecoding = true))
    }

    @Test
    @DisplayName("Should fall back to progressive or adaptive DASH when video-only has no audio")
    fun testAdaptiveAndProgressiveFallbackWhenAudioMissing() {
        val progressive720 =
            videoStream(22, "avc1.64001F", 720, 2_800_000, MediaFormat.MPEG_4, isVideoOnly = false)
        val videoOnly1080 =
            videoStream(137, "avc1.640028", 1080, 6_000_000, MediaFormat.MPEG_4, isVideoOnly = true)

        val selected =
            NewPipeHelper.selectBestStreamUrlForTest(
                progressiveStreams = listOf(progressive720),
                videoOnlyStreams = listOf(videoOnly1080),
                audioStreams = emptyList(),
                dashUrl = "https://manifest.googlevideo.com/api/manifest/dash/id/123",
                preferredQuality = "1080p",
                preferVideoOnly = true,
                allowAdaptiveManifests = true,
                preferManifests = false,
            )
        assertTrue(selected != null && selected.videoUrl.isNotBlank())
    }

    private fun videoStream(
        itag: Int,
        codec: String,
        height: Int,
        bitrate: Int,
        mediaFormat: MediaFormat,
        isVideoOnly: Boolean = true,
    ): VideoStream {
        val resolution = "${height}p"
        val itagType = if (isVideoOnly) ItagItem.ItagType.VIDEO_ONLY else ItagItem.ItagType.VIDEO
        val itagItem = ItagItem(itag, itagType, mediaFormat, resolution)
        itagItem.setWidth((height * 16f / 9f).toInt())
        itagItem.setHeight(height)
        itagItem.setBitrate(bitrate)
        itagItem.setQuality(resolution)
        itagItem.setCodec(codec)
        return VideoStream
            .Builder()
            .setId(itag.toString())
            .setContent("https://example.com/$itag", true)
            .setMediaFormat(mediaFormat)
            .setIsVideoOnly(isVideoOnly)
            .setResolution(resolution)
            .setItagItem(itagItem)
            .build()
    }

    private fun audioStream(
        itag: Int,
        codec: String,
        bitrate: Int,
        mediaFormat: MediaFormat,
    ): AudioStream {
        val itagItem = ItagItem(itag, ItagItem.ItagType.AUDIO, mediaFormat, "medium")
        itagItem.setBitrate(bitrate)
        itagItem.setCodec(codec)
        return AudioStream
            .Builder()
            .setId(itag.toString())
            .setContent("https://example.com/audio/$itag", true)
            .setMediaFormat(mediaFormat)
            .setAverageBitrate(bitrate)
            .setItagItem(itagItem)
            .build()
    }
}
