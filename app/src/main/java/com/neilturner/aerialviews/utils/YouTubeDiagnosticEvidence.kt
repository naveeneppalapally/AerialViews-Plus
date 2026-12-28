package com.neilturner.aerialviews.utils

import androidx.annotation.OptIn
import androidx.media3.common.PlaybackException
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.HttpDataSource.InvalidResponseCodeException
import com.neilturner.aerialviews.providers.youtube.YouTubeBotBlockedException
import com.neilturner.aerialviews.providers.youtube.YouTubeExtractionException
import com.neilturner.aerialviews.youtube.core.YouTubeFailureCategory
import com.neilturner.aerialviews.youtube.core.YouTubeFailureClassifier
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.withTimeoutOrNull

internal enum class YouTubeDiagnosticStage : DiagnosticValue {
    METADATA_EXTRACTION,
    STREAM_EXTRACTION,
    STREAM_SELECTION,
    DASH_MANIFEST,
    HLS_MANIFEST,
    VIDEO_REQUEST,
    AUDIO_REQUEST,
    PLAYBACK_PREPARATION,
    ACTIVE_PLAYBACK,
    RETRY,
    FALLBACK,
}

internal enum class DeliverySurface : DiagnosticValue { SCREENSAVER, PROJECTIVY }

internal enum class ResponseBucket : DiagnosticValue { HTTP_403, HTTP_429, HTTP_410, OTHER_4XX, HTTP_5XX, OTHER, UNKNOWN }

internal data class YouTubeDiagnosticEvidence(
    val reason: YouTubeFailureCategory,
    val stage: YouTubeDiagnosticStage,
    val response: ResponseBucket,
) {
    val fields: Array<Pair<DiagnosticField, Enum<*>>>
        get() = arrayOf(DiagnosticField.REASON to reason, DiagnosticField.STAGE to stage, DiagnosticField.HTTP_STATUS to response)

    companion object {
        @OptIn(UnstableApi::class)
        fun from(
            error: Throwable?,
            stage: YouTubeDiagnosticStage,
            httpStatus: Int? = null,
            expiredStreamVerified: Boolean = false,
        ): YouTubeDiagnosticEvidence {
            val chain = generateSequence(error) { it.cause }.take(12).toList()
            val status =
                httpStatus ?: chain.filterIsInstance<InvalidResponseCodeException>().firstOrNull()?.responseCode
                    ?: YouTubeFailureClassifier.extractorHttpStatus(chain)
            val typed = chain.filterIsInstance<YouTubeExtractionException>().firstNotNullOfOrNull { it.diagnosticReason }
            val media =
                stage in
                    setOf(
                        YouTubeDiagnosticStage.VIDEO_REQUEST,
                        YouTubeDiagnosticStage.AUDIO_REQUEST,
                        YouTubeDiagnosticStage.DASH_MANIFEST,
                        YouTubeDiagnosticStage.HLS_MANIFEST,
                    )
            val classified =
                typed
                    ?: if (chain.filterIsInstance<PlaybackException>().any {
                            it.errorCode ==
                                PlaybackException.ERROR_CODE_DECODING_FORMAT_UNSUPPORTED
                        }
                    ) {
                        YouTubeFailureCategory.UNSUPPORTED_CODEC
                    } else {
                        YouTubeFailureClassifier.classifyPlaybackFailure(chain, status, media, expiredStreamVerified)
                    }
            // A local hold is shared by 429 and bot gates. Do not replace actual HTTP/bot evidence or invent a new status.
            val reason =
                if (classified == YouTubeFailureCategory.UNKNOWN_EXTRACTION_FAILURE &&
                    chain.any { it is YouTubeBotBlockedException }
                ) {
                    YouTubeFailureCategory.RATE_LIMITED
                } else if (classified == YouTubeFailureCategory.UNKNOWN_EXTRACTION_FAILURE && stage !in
                    setOf(
                        YouTubeDiagnosticStage.METADATA_EXTRACTION,
                        YouTubeDiagnosticStage.STREAM_EXTRACTION,
                        YouTubeDiagnosticStage.STREAM_SELECTION,
                    )
                ) {
                    YouTubeFailureCategory.UNKNOWN_PLAYBACK_FAILURE
                } else {
                    classified
                }
            val effectiveStage =
                when {
                    stage != YouTubeDiagnosticStage.STREAM_EXTRACTION -> stage

                    reason in
                        setOf(
                            YouTubeFailureCategory.INVALID_VIDEO_INPUT,
                            YouTubeFailureCategory.AGE_RESTRICTION,
                            YouTubeFailureCategory.REGIONAL_RESTRICTION,
                            YouTubeFailureCategory.VIDEO_PRIVATE,
                            YouTubeFailureCategory.VIDEO_DELETED,
                        )
                    -> YouTubeDiagnosticStage.METADATA_EXTRACTION

                    reason in
                        setOf(
                            YouTubeFailureCategory.UNSUPPORTED_CODEC,
                            YouTubeFailureCategory.MISSING_SUITABLE_FORMAT,
                        )
                    -> YouTubeDiagnosticStage.STREAM_SELECTION

                    else -> stage
                }
            return YouTubeDiagnosticEvidence(
                reason,
                effectiveStage,
                when (status) {
                    null -> ResponseBucket.UNKNOWN
                    403 -> ResponseBucket.HTTP_403
                    429 -> ResponseBucket.HTTP_429
                    410 -> ResponseBucket.HTTP_410
                    in 400..499 -> ResponseBucket.OTHER_4XX
                    in 500..599 -> ResponseBucket.HTTP_5XX
                    else -> ResponseBucket.OTHER
                },
            )
        }
    }
}

internal fun reportYouTubeFailure(
    issue: PlaybackIssue,
    failure: Throwable?,
    stage: YouTubeDiagnosticStage = YouTubeDiagnosticStage.STREAM_EXTRACTION,
    surface: DeliverySurface = DeliverySurface.SCREENSAVER,
    fallback: Enum<*>? = null,
) {
    if (generateSequence(failure) { it.cause }.take(12).any { it is CancellationException }) return
    val evidence = YouTubeDiagnosticEvidence.from(failure, stage).fields
    if (fallback != null) {
        issue.report(DiagnosticField.SURFACE to surface, DiagnosticField.FALLBACK to fallback, *evidence)
    } else {
        issue.report(DiagnosticField.SURFACE to surface, *evidence)
    }
}

/** The caller's bounded stream-resolution operation (not proof of a socket or HTTP failure). */
internal suspend fun <T : Any> resolveWithinYouTubeDeadline(
    timeoutMs: Long,
    resolve: suspend () -> T,
): T =
    withTimeoutOrNull(timeoutMs) { resolve() }
        ?: throw YouTubeExtractionException(
            "YouTube resolution deadline elapsed",
            diagnosticReason = YouTubeFailureCategory.TIMEOUT,
        )
