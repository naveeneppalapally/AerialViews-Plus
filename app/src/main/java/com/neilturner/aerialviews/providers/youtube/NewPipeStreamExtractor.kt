package com.neilturner.aerialviews.providers.youtube

import android.content.Context
import com.neilturner.aerialviews.youtube.core.YouTubeFailureCategory
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import timber.log.Timber

class NewPipeStreamExtractor private constructor(
    private val extractorFn: suspend (
        videoPageUrl: String,
        preferredQuality: String,
        preferVideoOnly: Boolean,
        allowAdaptiveManifests: Boolean,
        preferAdaptiveManifests: Boolean,
        preferManifests: Boolean,
    ) -> NewPipeHelper.PlaybackStreams,
    private val delayFn: suspend (Long) -> Unit,
    private val maxAttempts: Int,
) : StreamExtractor {
    constructor(appContext: Context) : this(
        extractorFn = { videoPageUrl, preferredQuality, preferVideoOnly, allowAdaptiveManifests, preferAdaptiveManifests, preferManifests ->
            NewPipeHelper.extractPlaybackStreams(
                videoPageUrl = videoPageUrl,
                context = appContext,
                preferredQuality = preferredQuality,
                preferVideoOnly = preferVideoOnly,
                allowAdaptiveManifests = allowAdaptiveManifests,
                preferAdaptiveManifests = preferAdaptiveManifests,
                preferManifests = preferManifests,
            )
        },
        delayFn = { delayMs -> delay(delayMs) },
        maxAttempts = DEFAULT_MAX_ATTEMPTS,
    )

    override suspend fun extractPlaybackStreams(
        videoPageUrl: String,
        preferredQuality: String,
        preferVideoOnly: Boolean,
        allowAdaptiveManifests: Boolean,
        preferAdaptiveManifests: Boolean,
        preferManifests: Boolean,
    ): YouTubePlaybackUrls {
        if (YouTubeThrottling.isBlocked()) {
            throw YouTubeBotBlockedException(YouTubeThrottling.remainingCooldownMinutes())
        }
        if (YouTubeThrottling.isIncidentCooldownActive()) {
            throw YouTubeExtractionException(
                YouTubeThrottling.unavailableReason()
                    ?: "YouTube extractions are temporarily paused",
            )
        }
        if (YouTubeThrottling.isVideoSuppressed(videoPageUrl)) {
            throw YouTubeExtractionException(
                "YouTube video is temporarily suppressed after recent extraction failures: $videoPageUrl",
            )
        }

        val attempts = maxAttempts.coerceAtLeast(1)
        for (attempt in 1..attempts) {
            try {
                val playback =
                    extractorFn(
                        videoPageUrl,
                        preferredQuality,
                        preferVideoOnly,
                        allowAdaptiveManifests,
                        preferAdaptiveManifests,
                        preferManifests,
                    )
                if (playback.videoUrl.isBlank()) {
                    throw YouTubeExtractionException(
                        "No playable stream found for $videoPageUrl",
                        diagnosticReason = YouTubeFailureCategory.MISSING_SUITABLE_FORMAT,
                    )
                }
                YouTubeThrottling.noteExtractionSuccess(videoPageUrl)
                return YouTubePlaybackUrls(
                    videoUrl = playback.videoUrl,
                    audioUrl = playback.audioUrl,
                    dashMediaSpec = playback.dashMediaSpec,
                )
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Throwable) {
                if (NewPipeHelper.isBotGateFailure(error)) {
                    YouTubeThrottling.noteBotBlock()
                    throw error
                }
                val retryable = NewPipeHelper.isRetryableExtractionFailure(error)
                if (attempt < attempts && retryable) {
                    val backoffMs = RETRY_BASE_DELAY_MS * attempt
                    Timber.tag(TAG).w(
                        error,
                        "Transient YouTube extraction failure (attempt %d/%d) for %s; retrying in %dms",
                        attempt,
                        attempts,
                        videoPageUrl,
                        backoffMs,
                    )
                    delayFn(backoffMs)
                    continue
                }

                val permanent = NewPipeHelper.isPermanentVideoFailure(error)
                YouTubeThrottling.noteVideoExtractionFailure(
                    videoPageUrlOrId = videoPageUrl,
                    permanent = permanent,
                )
                throw error
            }
        }

        throw YouTubeExtractionException("Failed to extract playable stream for $videoPageUrl")
    }

    internal companion object {
        private const val TAG = "NewPipeStreamExtractor"
        internal const val DEFAULT_MAX_ATTEMPTS = 3
        private const val RETRY_BASE_DELAY_MS = 250L

        internal fun forTest(
            maxAttempts: Int = DEFAULT_MAX_ATTEMPTS,
            delayFn: suspend (Long) -> Unit = {},
            extractorFn: suspend (
                videoPageUrl: String,
                preferredQuality: String,
                preferVideoOnly: Boolean,
                allowAdaptiveManifests: Boolean,
                preferAdaptiveManifests: Boolean,
                preferManifests: Boolean,
            ) -> NewPipeHelper.PlaybackStreams,
        ): NewPipeStreamExtractor =
            NewPipeStreamExtractor(
                extractorFn = extractorFn,
                delayFn = delayFn,
                maxAttempts = maxAttempts,
            )
    }
}
