package com.neilturner.aerialviews.ui.core

import android.content.Context
import android.util.Pair
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.ColorInfo
import androidx.media3.common.Format
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlaybackException
import androidx.media3.exoplayer.RendererCapabilities
import androidx.media3.exoplayer.trackselection.DefaultTrackSelector
import androidx.media3.exoplayer.trackselection.ExoTrackSelection
import com.neilturner.aerialviews.providers.youtube.NewPipeHelper

/**
 * Prefers native 8-bit SDR BT.709 video tracks over HDR10/HLG/Dolby Vision tracks
 * when the display reports no HDR support, preventing un-tonemapped milky PQ output.
 */
@OptIn(UnstableApi::class)
internal class SdrPreferredTrackSelector(
    context: Context,
    private val hdrSupported: Boolean = NewPipeHelper.displaySupportsHdr(context),
) : DefaultTrackSelector(context) {
    @Volatile
    internal var forceSdrForCurrentMedia: Boolean = false

    @Throws(ExoPlaybackException::class)
    override fun selectVideoTrack(
        mappedTrackInfo: MappedTrackInfo,
        rendererFormatSupports: Array<Array<IntArray>>,
        mixedMimeTypeSupports: IntArray,
        params: Parameters,
        selectedAudioLanguage: String?,
    ): Pair<ExoTrackSelection.Definition, Int>? {
        val filteredSupports =
            if (hdrSupported && !forceSdrForCurrentMedia) {
                rendererFormatSupports
            } else {
                maskHdrFormatsWhenSdrExists(mappedTrackInfo, rendererFormatSupports)
            }
        return super.selectVideoTrack(
            mappedTrackInfo,
            filteredSupports,
            mixedMimeTypeSupports,
            params,
            selectedAudioLanguage,
        )
    }

    internal companion object {
        internal fun isHdrFormat(format: Format): Boolean {
            val colorInfo = format.colorInfo
            if (colorInfo != null) {
                if (ColorInfo.isTransferHdr(colorInfo) ||
                    colorInfo.colorSpace == C.COLOR_SPACE_BT2020 ||
                    colorInfo.lumaBitdepth > 8
                ) {
                    return true
                }
            }
            return NewPipeHelper.isHdrCodec(format.codecs)
        }

        internal fun maskHdrFormatsWhenSdrExists(
            mappedTrackInfo: MappedTrackInfo,
            rendererFormatSupports: Array<Array<IntArray>>,
        ): Array<Array<IntArray>> {
            var hasSupportedSdrTrack = false
            var hasHdrTrack = false

            for (rendererIndex in 0 until mappedTrackInfo.rendererCount) {
                if (mappedTrackInfo.getRendererType(rendererIndex) != C.TRACK_TYPE_VIDEO) continue
                val trackGroups = mappedTrackInfo.getTrackGroups(rendererIndex)
                for (groupIndex in 0 until trackGroups.length) {
                    val group = trackGroups[groupIndex]
                    for (trackIndex in 0 until group.length) {
                        val support = rendererFormatSupports[rendererIndex][groupIndex][trackIndex]
                        if (RendererCapabilities.getFormatSupport(support) != C.FORMAT_HANDLED) continue
                        if (isHdrFormat(group.getFormat(trackIndex))) {
                            hasHdrTrack = true
                        } else {
                            hasSupportedSdrTrack = true
                        }
                    }
                }
            }

            if (!hasHdrTrack || !hasSupportedSdrTrack) {
                return rendererFormatSupports
            }

            return Array(rendererFormatSupports.size) { rendererIndex ->
                val groupSupports = rendererFormatSupports[rendererIndex]
                // rendererFormatSupports has an extra trailing slot for unmapped tracks.
                if (rendererIndex >= mappedTrackInfo.rendererCount ||
                    mappedTrackInfo.getRendererType(rendererIndex) != C.TRACK_TYPE_VIDEO
                ) {
                    groupSupports
                } else {
                    val trackGroups = mappedTrackInfo.getTrackGroups(rendererIndex)
                    Array(groupSupports.size) { groupIndex ->
                        val trackSupports = groupSupports[groupIndex]
                        val group = trackGroups[groupIndex]
                        IntArray(trackSupports.size) { trackIndex ->
                            if (isHdrFormat(group.getFormat(trackIndex))) {
                                RendererCapabilities.create(C.FORMAT_UNSUPPORTED_SUBTYPE)
                            } else {
                                trackSupports[trackIndex]
                            }
                        }
                    }
                }
            }
        }
    }
}
