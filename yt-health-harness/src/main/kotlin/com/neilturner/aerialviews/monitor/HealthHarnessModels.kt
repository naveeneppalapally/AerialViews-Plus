package com.neilturner.aerialviews.monitor

import com.neilturner.aerialviews.youtube.core.YouTubeStreamSelectionCore
import kotlinx.serialization.Serializable

@Serializable
data class HarnessVideoRequest(
    val videoId: String,
    val quality: String = "1080p",
    val screenHeight: Int = 1080,
    val supportsUhdDecoding: Boolean = false,
    val hdrSupported: Boolean = false,
    val preferVideoOnly: Boolean = true,
    val allowAdaptiveManifests: Boolean = true,
    val preferAdaptiveManifests: Boolean = false,
    val preferManifests: Boolean? = null,
    val playbackProfile: String = YouTubeStreamSelectionCore.PlaybackSurface.SCREENSAVER.profileName,
    val excludeAv1: Boolean = false,
    val probeBytes: Int = 65_536,
) {
    fun resolvedSurface(): YouTubeStreamSelectionCore.PlaybackSurface =
        when (playbackProfile.trim().lowercase()) {
            "projectivy", "wallpaper" -> YouTubeStreamSelectionCore.PlaybackSurface.PROJECTIVY
            else -> YouTubeStreamSelectionCore.PlaybackSurface.SCREENSAVER
        }

    fun resolvedPreferManifests(): Boolean = preferManifests ?: resolvedSurface().preferManifests
}

@Serializable
data class HarnessBatchInput(
    val requests: List<HarnessVideoRequest>,
    val retryAttempts: Int = 2,
    val delayBetweenRequestsMs: Long = 1_500L,
)

@Serializable
data class HarnessVideoResult(
    val timestampUtc: String,
    val extractorVersion: String,
    val videoId: String,
    val status: String,
    val selectedQuality: String = "",
    val selectedCodec: String = "",
    val resolution: String = "",
    val isHdr: Boolean = false,
    val playbackProfile: String = "",
    val selectedStreamKind: String = "",
    val probedTarget: String = "",
    val separateAudioSelected: Boolean = false,
    val extractionDurationMs: Long = 0L,
    val mediaLatencyMs: Long? = null,
    val mediaHttpStatus: Int? = null,
    val mediaBytesSampled: Int = 0,
    val plausibleMedia: Boolean = false,
    val failureCategory: String? = null,
    val retryCount: Int = 0,
    val diagnosticNote: String = "",
)

@Serializable
data class HarnessBatchOutput(
    val extractorVersion: String,
    val results: List<HarnessVideoResult>,
)
