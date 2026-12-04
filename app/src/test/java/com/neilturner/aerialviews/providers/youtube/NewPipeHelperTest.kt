package com.neilturner.aerialviews.providers.youtube

import android.util.Log
import io.mockk.every
import io.mockk.mockkStatic
import io.mockk.unmockkStatic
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
    @DisplayName("Should prefer HDR vp09 stream over SDR vp9 stream when display supports HDR")
    fun testPreferHdrVp09OverSdrVp9WhenHdrSupported() {
        val selected =
            NewPipeHelper.selectBestVideoStreamForTest(
                streams =
                    listOf(
                        videoStream(
                            itag = 313,
                            codec = "vp9",
                            resolution = "2160p",
                            height = 2160,
                            bitrate = 40_000_000,
                            mediaFormat = MediaFormat.WEBM,
                        ),
                        videoStream(
                            itag = 337,
                            codec = "vp09.02.50.10.01.09.16.09.00",
                            resolution = "2160p",
                            height = 2160,
                            bitrate = 25_000_000,
                            mediaFormat = MediaFormat.WEBM,
                        ),
                    ),
                targetHeight = 2160,
                supportedItags = setOf(313, 337),
                hdrSupported = true,
            )

        assertEquals(337, selected?.getItag())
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

    @Test
    @DisplayName("Should prefer DASH over direct streams when preferManifests is enabled, not slow HLS")
    fun testPreferManifestsPrefersDashButNotHlsOverDirectStream() {
        mockkStatic(Log::class)
        every { Log.i(any(), any()) } returns 0
        every { Log.w(any(), any<String>()) } returns 0
        every { Log.d(any(), any()) } returns 0
        every { Log.e(any(), any()) } returns 0
        try {
            val progressive1080 =
                videoStream(
                    itag = 137,
                    codec = "avc1.640028",
                    resolution = "1080p",
                    height = 1080,
                    bitrate = 4_000_000,
                    mediaFormat = MediaFormat.MPEG_4,
                    isVideoOnly = false,
                )
            val dash = "https://manifest.googlevideo.com/api/manifest/dash/playback"
            val hls = "https://manifest.googlevideo.com/api/manifest/hls_variant/index.m3u8"

            val withDash =
                NewPipeHelper.selectBestStreamUrlForTest(
                    progressiveStreams = listOf(progressive1080),
                    dashUrl = dash,
                    hlsUrl = hls,
                    preferVideoOnly = false,
                    preferManifests = true,
                )
            assertEquals(dash, withDash?.videoUrl)

            val withoutDashUsesDirectOverHls =
                NewPipeHelper.selectBestStreamUrlForTest(
                    progressiveStreams = listOf(progressive1080),
                    dashUrl = null,
                    hlsUrl = hls,
                    preferVideoOnly = false,
                    preferManifests = true,
                )
            assertEquals("https://example.com/137", withoutDashUsesDirectOverHls?.videoUrl)

            val onlyHlsFallsBackToHls =
                NewPipeHelper.selectBestStreamUrlForTest(
                    progressiveStreams = emptyList(),
                    videoOnlyStreams = emptyList(),
                    dashUrl = null,
                    hlsUrl = hls,
                    preferVideoOnly = true,
                    preferManifests = true,
                )
            assertEquals(hls, onlyHlsFallsBackToHls?.videoUrl)
        } finally {
            unmockkStatic(Log::class)
        }
    }

    @Test
    @DisplayName("Should auto-prefer 4K SDR on displays without wide color modes while respecting on/off modes")
    fun testResolveHdrSupportForDisplayModes() {
        assertFalse(
            NewPipeHelper.resolveHdrSupportForDisplay(
                hdrCapable = true,
                wideColorOrRatioSupported = false,
                hdrMode = "auto",
            ),
        )
        assertTrue(
            NewPipeHelper.resolveHdrSupportForDisplay(
                hdrCapable = true,
                wideColorOrRatioSupported = true,
                hdrMode = "auto",
            ),
        )
        assertTrue(
            NewPipeHelper.resolveHdrSupportForDisplay(
                hdrCapable = true,
                wideColorOrRatioSupported = false,
                hdrMode = "on",
            ),
        )
        assertFalse(
            NewPipeHelper.resolveHdrSupportForDisplay(
                hdrCapable = true,
                wideColorOrRatioSupported = true,
                hdrMode = "off",
            ),
        )
    }

    @Test
    @DisplayName("Should keep full 4K resolution when preferring SDR over 4K HDR")
    fun testSdrPreferredKeeps4kResolution() {
        val selected =
            NewPipeHelper.selectBestVideoStreamForTest(
                streams =
                    listOf(
                        videoStream(
                            itag = 337,
                            codec = "vp09.02.51.10.01.09.16.09.00",
                            resolution = "2160p",
                            height = 2160,
                            bitrate = 25_000_000,
                            mediaFormat = MediaFormat.WEBM,
                        ),
                        videoStream(
                            itag = 315,
                            codec = "vp9",
                            resolution = "2160p",
                            height = 2160,
                            bitrate = 22_000_000,
                            mediaFormat = MediaFormat.WEBM,
                        ),
                    ),
                targetHeight = 2160,
                supportedItags = setOf(337, 315),
                hdrSupported = false,
            )

        assertEquals(315, selected?.getItag())
    }

    @Test
    @DisplayName("Best quality targets 1440p only on UHD-capable 1080p+ displays and never on 720p/768p or non-UHD 1080p")
    fun testResolveTargetHeightBestMatrix() {
        mockkStatic(Log::class)
        every { Log.i(any(), any()) } returns 0
        try {
            assertEquals(1080, NewPipeHelper.resolveTargetHeightForTest(720, "best", supportsUhdDecoding = false))
            assertEquals(1080, NewPipeHelper.resolveTargetHeightForTest(720, "best", supportsUhdDecoding = true))
            assertEquals(1080, NewPipeHelper.resolveTargetHeightForTest(768, "best", supportsUhdDecoding = true))
            assertEquals(1080, NewPipeHelper.resolveTargetHeightForTest(1080, "best", supportsUhdDecoding = false))
            assertEquals(1440, NewPipeHelper.resolveTargetHeightForTest(1080, "best", supportsUhdDecoding = true))
            assertEquals(1440, NewPipeHelper.resolveTargetHeightForTest(1440, "best", supportsUhdDecoding = false))
            assertEquals(2160, NewPipeHelper.resolveTargetHeightForTest(2160, "best", supportsUhdDecoding = true))
            assertEquals(2160, NewPipeHelper.resolveTargetHeightForTest(1080, "2160p", supportsUhdDecoding = true))
            assertEquals(1080, NewPipeHelper.resolveTargetHeightForTest(1080, "1080p", supportsUhdDecoding = true))
        } finally {
            unmockkStatic(Log::class)
        }
    }

    @Test
    @DisplayName("Rejects software decoders when inspecting hardware UHD capability")
    fun testIsHardwareVideoDecoderFiltersSoftwareCodecs() {
        assertTrue(
            NewPipeHelper.isHardwareVideoDecoderForTest(
                name = "OMX.amlogic.vp9.decoder.awesome2",
                isSoftwareOnly = false,
                isHardwareAccelerated = true,
            ),
        )
        assertTrue(
            NewPipeHelper.isHardwareVideoDecoderForTest(
                name = "OMX.Nvidia.vp9.decode",
                isSoftwareOnly = null,
                isHardwareAccelerated = null,
            ),
        )
        assertFalse(
            NewPipeHelper.isHardwareVideoDecoderForTest(
                name = "c2.android.vp9.decoder",
                isSoftwareOnly = true,
                isHardwareAccelerated = false,
            ),
        )
        assertFalse(
            NewPipeHelper.isHardwareVideoDecoderForTest(
                name = "OMX.google.vp9.decoder",
                isSoftwareOnly = false,
                isHardwareAccelerated = false,
            ),
        )
        assertFalse(
            NewPipeHelper.isHardwareVideoDecoderForTest(
                name = "OMX.google.vp9.decoder",
                isSoftwareOnly = null,
                isHardwareAccelerated = null,
            ),
        )
        assertFalse(
            NewPipeHelper.isHardwareVideoDecoderForTest(
                name = "OMX.amlogic.vp8.decoder.sw",
                isSoftwareOnly = false,
                isHardwareAccelerated = true,
            ),
        )
    }

    private fun videoStream(
        itag: Int,
        codec: String,
        resolution: String,
        height: Int,
        bitrate: Int,
        mediaFormat: MediaFormat,
        isVideoOnly: Boolean = true,
    ): VideoStream {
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
}
