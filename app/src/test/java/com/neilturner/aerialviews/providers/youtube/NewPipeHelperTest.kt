package com.neilturner.aerialviews.providers.youtube

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.DisplayName
import org.junit.jupiter.api.Test
import org.schabi.newpipe.extractor.MediaFormat
import org.schabi.newpipe.extractor.services.youtube.ItagItem
import org.schabi.newpipe.extractor.stream.VideoStream

@DisplayName("NewPipe Helper Tests")
internal class NewPipeHelperTest {
    @Test
    @DisplayName("Should prefer same-resolution AVC when 4K VP9 is unsupported")
    fun testSameResolutionCodecFallbackPreferred() {
        val selected =
            NewPipeHelper.selectBestVideoStreamForTest(
                streams =
                    listOf(
                        videoStream(
                            itag = 401,
                            codec = "vp09.00.51.08",
                            resolution = "2160p",
                            height = 2160,
                            bitrate = 15_000_000,
                            mediaFormat = MediaFormat.WEBM,
                        ),
                        videoStream(
                            itag = 266,
                            codec = "avc1.640033",
                            resolution = "2160p",
                            height = 2160,
                            bitrate = 9_000_000,
                            mediaFormat = MediaFormat.MPEG_4,
                        ),
                        videoStream(
                            itag = 137,
                            codec = "avc1.640028",
                            resolution = "1080p",
                            height = 1080,
                            bitrate = 6_000_000,
                            mediaFormat = MediaFormat.MPEG_4,
                        ),
                    ),
                targetHeight = 2160,
                supportedItags = setOf(266, 137),
                unsupportedItags = setOf(401),
            )

        assertEquals(266, selected?.getItag())
    }

    @Test
    @DisplayName("Should fall back to lower supported codec when same-resolution fallback is absent")
    fun testLowerResolutionFallbackWhenNeeded() {
        val selected =
            NewPipeHelper.selectBestVideoStreamForTest(
                streams =
                    listOf(
                        videoStream(
                            itag = 401,
                            codec = "vp09.00.51.08",
                            resolution = "2160p",
                            height = 2160,
                            bitrate = 15_000_000,
                            mediaFormat = MediaFormat.WEBM,
                        ),
                        videoStream(
                            itag = 137,
                            codec = "avc1.640028",
                            resolution = "1080p",
                            height = 1080,
                            bitrate = 6_000_000,
                            mediaFormat = MediaFormat.MPEG_4,
                        ),
                    ),
                targetHeight = 2160,
                supportedItags = setOf(137),
                unsupportedItags = setOf(401),
            )

        assertEquals(137, selected?.getItag())
    }

    @Test
    @DisplayName("Should prefer a stronger 1440p stream over a weak 4K stream")
    fun testPreferStrongerLowerResolutionWhen4kBitrateIsWeak() {
        val selected =
            NewPipeHelper.selectBestVideoStreamForTest(
                streams =
                    listOf(
                        videoStream(
                            itag = 401,
                            codec = "vp09.00.51.08",
                            resolution = "2160p",
                            height = 2160,
                            bitrate = 8_000_000,
                            mediaFormat = MediaFormat.WEBM,
                        ),
                        videoStream(
                            itag = 271,
                            codec = "vp09.00.50.08",
                            resolution = "1440p",
                            height = 1440,
                            bitrate = 13_000_000,
                            mediaFormat = MediaFormat.WEBM,
                        ),
                        videoStream(
                            itag = 137,
                            codec = "avc1.640028",
                            resolution = "1080p",
                            height = 1080,
                            bitrate = 6_000_000,
                            mediaFormat = MediaFormat.MPEG_4,
                        ),
                    ),
                targetHeight = 2160,
                supportedItags = setOf(401, 271, 137),
            )

        assertEquals(271, selected?.getItag())
    }

    @Test
    @DisplayName("Should accept 16:9 aspect ratios")
    fun testAcceptWideAspectRatio() {
        assertTrue(NewPipeHelper.hasPreferredAspectRatioForTest("1920x1080"))
    }

    @Test
    @DisplayName("Should reject obvious 4:3 aspect ratios")
    fun testRejectFourByThreeAspectRatio() {
        assertFalse(NewPipeHelper.hasPreferredAspectRatioForTest("1440x1080"))
    }

    @Test
    @DisplayName("Should prefer SDR stream over higher-bitrate HDR stream when display lacks HDR")
    fun testPreferSdrOnSdrDisplay() {
        val selected =
            NewPipeHelper.selectBestVideoStreamForTest(
                streams =
                    listOf(
                        videoStream(
                            itag = 639,
                            codec = "vp09.02.50.10.01.09.16.09.00",
                            resolution = "1440p",
                            height = 1440,
                            bitrate = 15_000_000,
                            mediaFormat = MediaFormat.WEBM,
                        ),
                        videoStream(
                            itag = 271,
                            codec = "vp09.00.50.08",
                            resolution = "1440p",
                            height = 1440,
                            bitrate = 9_500_000,
                            mediaFormat = MediaFormat.WEBM,
                        ),
                    ),
                targetHeight = 2160,
                supportedItags = setOf(639, 271),
                hdrSupported = false,
            )

        assertEquals(271, selected?.getItag())
    }

    @Test
    @DisplayName("Should keep HDR fallback when no SDR stream exists on SDR display")
    fun testKeepHdrFallbackWhenOnlyHdrExists() {
        val selected =
            NewPipeHelper.selectBestVideoStreamForTest(
                streams =
                    listOf(
                        videoStream(
                            itag = 639,
                            codec = "vp09.02.50.10.01.09.16.09.00",
                            resolution = "1440p",
                            height = 1440,
                            bitrate = 15_000_000,
                            mediaFormat = MediaFormat.WEBM,
                        ),
                    ),
                targetHeight = 2160,
                supportedItags = setOf(639),
                hdrSupported = false,
            )

        assertEquals(639, selected?.getItag())
    }

    @Test
    @DisplayName("Should not misclassify 8-bit level-1.0 VP9 codec string as HDR")
    fun testIsHdrCodecClassification() {
        assertFalse(NewPipeHelper.isHdrCodec("vp09.00.10.08"))
        assertFalse(NewPipeHelper.isHdrCodec("vp09.00.40.08"))
        assertFalse(NewPipeHelper.isHdrCodec("av01.0.08M.08"))
        assertTrue(NewPipeHelper.isHdrCodec("vp09.02.50.10.01.09.16.09.00"))
        assertTrue(NewPipeHelper.isHdrCodec("av01.0.12M.10.0.110.09.16.09.0"))
        assertTrue(NewPipeHelper.isHdrCodec("av01.0.08M.10"))
        assertTrue(NewPipeHelper.isHdrCodec("hvc1.2.4.L150.B0"))
        org.junit.jupiter.api.Assertions
            .assertFalse(NewPipeHelper.isHdrCodec("av01.0.10M.08"))
        org.junit.jupiter.api.Assertions
            .assertFalse(NewPipeHelper.isHdrCodec("av01.0.12M.08"))
    }

    private fun videoStream(
        itag: Int,
        codec: String,
        resolution: String,
        height: Int,
        bitrate: Int,
        mediaFormat: MediaFormat,
    ): VideoStream {
        val itagItem = ItagItem(itag, ItagItem.ItagType.VIDEO_ONLY, mediaFormat, resolution)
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
            .setIsVideoOnly(true)
            .setResolution(resolution)
            .setItagItem(itagItem)
            .build()
    }
}
