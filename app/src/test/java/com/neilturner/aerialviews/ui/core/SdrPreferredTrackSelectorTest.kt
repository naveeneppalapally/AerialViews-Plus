package com.neilturner.aerialviews.ui.core

import androidx.media3.common.C
import androidx.media3.common.ColorInfo
import androidx.media3.common.Format
import androidx.media3.common.MimeTypes
import androidx.media3.common.TrackGroup
import androidx.media3.exoplayer.RendererCapabilities
import androidx.media3.exoplayer.source.TrackGroupArray
import androidx.media3.exoplayer.trackselection.MappingTrackSelector.MappedTrackInfo
import io.mockk.every
import io.mockk.mockk
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertSame
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

internal class SdrPreferredTrackSelectorTest {
    @Test
    fun `isHdrFormat detects PQ HLG BT2020 10-bit and HDR codec strings`() {
        val sdrFormat =
            Format
                .Builder()
                .setSampleMimeType(MimeTypes.VIDEO_VP9)
                .setCodecs("vp09.00.40.08")
                .setColorInfo(ColorInfo.SDR_BT709_LIMITED)
                .build()
        val pqFormat =
            Format
                .Builder()
                .setSampleMimeType(MimeTypes.VIDEO_VP9)
                .setCodecs("vp09.02.41.10")
                .setColorInfo(
                    ColorInfo
                        .Builder()
                        .setColorSpace(C.COLOR_SPACE_BT2020)
                        .setColorRange(C.COLOR_RANGE_LIMITED)
                        .setColorTransfer(C.COLOR_TRANSFER_ST2084)
                        .setLumaBitdepth(10)
                        .setChromaBitdepth(10)
                        .build(),
                ).build()
        val codecOnlyHdrFormat =
            Format
                .Builder()
                .setSampleMimeType(MimeTypes.VIDEO_VP9)
                .setCodecs("vp09.02.51.10.01.09.16.09.00")
                .build()

        assertFalse(SdrPreferredTrackSelector.isHdrFormat(sdrFormat))
        assertTrue(SdrPreferredTrackSelector.isHdrFormat(pqFormat))
        assertTrue(SdrPreferredTrackSelector.isHdrFormat(codecOnlyHdrFormat))
    }

    @Test
    fun `maskHdrFormatsWhenSdrExists masks HDR tracks when supported SDR track exists`() {
        val sdrFormat =
            Format
                .Builder()
                .setSampleMimeType(MimeTypes.VIDEO_VP9)
                .setCodecs("vp09.00.40.08")
                .setColorInfo(ColorInfo.SDR_BT709_LIMITED)
                .build()
        val hdrFormat =
            Format
                .Builder()
                .setSampleMimeType(MimeTypes.VIDEO_VP9)
                .setCodecs("vp09.02.41.10")
                .setColorInfo(
                    ColorInfo
                        .Builder()
                        .setColorSpace(C.COLOR_SPACE_BT2020)
                        .setColorRange(C.COLOR_RANGE_LIMITED)
                        .setColorTransfer(C.COLOR_TRANSFER_ST2084)
                        .setLumaBitdepth(10)
                        .setChromaBitdepth(10)
                        .build(),
                ).build()
        val videoGroup = mockTrackGroup(sdrFormat, hdrFormat)
        val mapped =
            mockk<MappedTrackInfo> {
                every { rendererCount } returns 1
                every { getRendererType(0) } returns C.TRACK_TYPE_VIDEO
                every { getTrackGroups(0) } returns mockTrackGroupArray(videoGroup)
            }
        val handled = RendererCapabilities.create(C.FORMAT_HANDLED)
        // Real Media3 MappedTrackInfo supplies rendererCount + 1 slots (trailing unmapped slot).
        val supports =
            arrayOf(
                arrayOf(intArrayOf(handled, handled)),
                arrayOf(intArrayOf(handled)),
            )

        val masked = SdrPreferredTrackSelector.maskHdrFormatsWhenSdrExists(mapped, supports)

        assertEquals(2, masked.size)
        assertEquals(C.FORMAT_HANDLED, RendererCapabilities.getFormatSupport(masked[0][0][0]))
        assertEquals(C.FORMAT_UNSUPPORTED_SUBTYPE, RendererCapabilities.getFormatSupport(masked[0][0][1]))
        assertSame(supports[1], masked[1])
    }

    @Test
    fun `maskHdrFormatsWhenSdrExists preserves original supports when only HDR tracks exist`() {
        val hdrFormat =
            Format
                .Builder()
                .setSampleMimeType(MimeTypes.VIDEO_VP9)
                .setCodecs("vp09.02.41.10")
                .build()
        val videoGroup = mockTrackGroup(hdrFormat)
        val mapped =
            mockk<MappedTrackInfo> {
                every { rendererCount } returns 1
                every { getRendererType(0) } returns C.TRACK_TYPE_VIDEO
                every { getTrackGroups(0) } returns mockTrackGroupArray(videoGroup)
            }
        val handled = RendererCapabilities.create(C.FORMAT_HANDLED)
        val supports = arrayOf(arrayOf(intArrayOf(handled)))

        val result = SdrPreferredTrackSelector.maskHdrFormatsWhenSdrExists(mapped, supports)

        assertSame(supports, result)
    }

    private fun mockTrackGroup(vararg formats: Format): TrackGroup {
        val group = mockk<TrackGroup>()
        formats.forEachIndexed { index, format ->
            every { group.getFormat(index) } returns format
        }
        val lengthField = TrackGroup::class.java.getField("length")
        lengthField.isAccessible = true
        lengthField.setInt(group, formats.size)
        return group
    }

    private fun mockTrackGroupArray(vararg groups: TrackGroup): TrackGroupArray {
        val groupArray = mockk<TrackGroupArray>()
        groups.forEachIndexed { index, group ->
            every { groupArray[index] } returns group
        }
        val lengthField = TrackGroupArray::class.java.getField("length")
        lengthField.isAccessible = true
        lengthField.setInt(groupArray, groups.size)
        return groupArray
    }
}
