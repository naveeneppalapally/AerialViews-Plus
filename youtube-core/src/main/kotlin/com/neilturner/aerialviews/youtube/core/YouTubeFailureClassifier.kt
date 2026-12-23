package com.neilturner.aerialviews.youtube.core

import org.schabi.newpipe.extractor.exceptions.AgeRestrictedContentException
import org.schabi.newpipe.extractor.exceptions.ContentNotAvailableException
import org.schabi.newpipe.extractor.exceptions.ExtractionException
import org.schabi.newpipe.extractor.exceptions.GeographicRestrictionException
import org.schabi.newpipe.extractor.exceptions.HttpResponseException
import org.schabi.newpipe.extractor.exceptions.ParsingException
import org.schabi.newpipe.extractor.exceptions.PrivateContentException
import org.schabi.newpipe.extractor.exceptions.ReCaptchaException
import org.schabi.newpipe.extractor.exceptions.SignInConfirmNotBotException
import java.io.IOException
import java.io.InterruptedIOException
import java.net.ConnectException
import java.net.NoRouteToHostException
import java.net.SocketException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import java.util.Locale
import javax.net.ssl.SSLException

/**
 * Granular failure classification for both runtime diagnostics and residential YouTube monitoring.
 *
 * Only explicit [VIDEO_DELETED] and [VIDEO_PRIVATE] classifications may ever qualify as
 * removal candidates after repeated, time-separated checks.
 */
enum class YouTubeFailureCategory {
    VIDEO_DELETED,
    VIDEO_PRIVATE,
    REGIONAL_RESTRICTION,
    AGE_RESTRICTION,
    TEMPORARY_UNAVAILABLE,
    NETWORK_OUTAGE,
    DNS_FAILURE,
    TIMEOUT,
    RATE_LIMITED,
    HTTP_403,
    HTTP_429,
    BOT_CHALLENGE,
    EXPIRED_STREAM_URL,
    NEWPIPE_PARSING_FAILURE,
    YOUTUBE_API_CHANGE,
    UNSUPPORTED_CODEC,
    MISSING_SUITABLE_FORMAT,
    INVALID_VIDEO_INPUT,
    MEDIA_DOWNLOAD_FAILURE,
    TLS_FAILURE,
    UNKNOWN_EXTRACTION_FAILURE,
    UNKNOWN_PLAYBACK_FAILURE,
    MONITOR_INFRASTRUCTURE_FAILURE,
}

class InvalidMonitorInputException(
    message: String,
    cause: Throwable? = null,
) : IllegalArgumentException(message, cause)

object YouTubeFailureClassifier {
    private val SENSITIVE_QUERY_PARAM_REGEX =
        Regex("([?&](?:sig|lsig|signature|n|sparams|token|key|ei|ip|c|cpn|cookie|authuser)=)[^&\\s]+", RegexOption.IGNORE_CASE)
    private val GOOGLEVIDEO_URL_REGEX =
        Regex("https?://[^\\s\"']*googlevideo\\.com[^\\s\"']*", RegexOption.IGNORE_CASE)
    private val HEADER_SECRET_REGEX =
        Regex("((?:Authorization|Cookie|Set-Cookie|X-Goog-[^:=]+)\\s*[:=]\\s*)[^\\r\\n]+", RegexOption.IGNORE_CASE)

    fun isRemovalEligible(category: YouTubeFailureCategory): Boolean =
        category == YouTubeFailureCategory.VIDEO_DELETED || category == YouTubeFailureCategory.VIDEO_PRIVATE

    fun isRetryableCategory(category: YouTubeFailureCategory): Boolean =
        when (category) {
            YouTubeFailureCategory.TEMPORARY_UNAVAILABLE,
            YouTubeFailureCategory.NETWORK_OUTAGE,
            YouTubeFailureCategory.DNS_FAILURE,
            YouTubeFailureCategory.TIMEOUT,
            YouTubeFailureCategory.RATE_LIMITED,
            YouTubeFailureCategory.HTTP_429,
            YouTubeFailureCategory.EXPIRED_STREAM_URL,
            YouTubeFailureCategory.MEDIA_DOWNLOAD_FAILURE,
            -> true

            else -> false
        }

    fun isWidespreadSignal(category: YouTubeFailureCategory): Boolean =
        when (category) {
            YouTubeFailureCategory.NETWORK_OUTAGE,
            YouTubeFailureCategory.DNS_FAILURE,
            YouTubeFailureCategory.TIMEOUT,
            YouTubeFailureCategory.RATE_LIMITED,
            YouTubeFailureCategory.HTTP_403,
            YouTubeFailureCategory.HTTP_429,
            YouTubeFailureCategory.BOT_CHALLENGE,
            YouTubeFailureCategory.NEWPIPE_PARSING_FAILURE,
            YouTubeFailureCategory.YOUTUBE_API_CHANGE,
            YouTubeFailureCategory.MONITOR_INFRASTRUCTURE_FAILURE,
            -> true

            else -> false
        }

    fun classifyThrowable(throwable: Throwable): YouTubeFailureCategory {
        val chain = generateSequence(throwable) { it.cause }.toList()
        val combinedMessage =
            chain
                .mapNotNull { it.message }
                .joinToString(" | ")
                .lowercase(Locale.US)

        for (error in chain) {
            when (error) {
                is InvalidMonitorInputException -> {
                    return YouTubeFailureCategory.INVALID_VIDEO_INPUT
                }

                is SignInConfirmNotBotException -> {
                    return YouTubeFailureCategory.BOT_CHALLENGE
                }

                is ReCaptchaException -> {
                    return if (combinedMessage.contains("429")) {
                        YouTubeFailureCategory.HTTP_429
                    } else {
                        YouTubeFailureCategory.RATE_LIMITED
                    }
                }

                is AgeRestrictedContentException -> {
                    return YouTubeFailureCategory.AGE_RESTRICTION
                }

                is GeographicRestrictionException -> {
                    return YouTubeFailureCategory.REGIONAL_RESTRICTION
                }

                is PrivateContentException -> {
                    return YouTubeFailureCategory.VIDEO_PRIVATE
                }

                is UnknownHostException -> {
                    return YouTubeFailureCategory.DNS_FAILURE
                }

                is SocketTimeoutException -> {
                    return YouTubeFailureCategory.TIMEOUT
                }

                is ConnectException,
                is NoRouteToHostException,
                is SocketException,
                is SSLException,
                -> {
                    return YouTubeFailureCategory.NETWORK_OUTAGE
                }
            }
        }

        if (chain.any { it is InterruptedIOException } && combinedMessage.contains("timeout")) {
            return YouTubeFailureCategory.TIMEOUT
        }

        classifyFromMessage(combinedMessage)?.let { return it }

        val contentNotAvailable = chain.any { it is ContentNotAvailableException }
        if (contentNotAvailable) {
            return classifyContentNotAvailableMessage(combinedMessage)
        }

        if (chain.any { it is ParsingException }) {
            return if (looksLikeApiChange(combinedMessage)) {
                YouTubeFailureCategory.YOUTUBE_API_CHANGE
            } else {
                YouTubeFailureCategory.NEWPIPE_PARSING_FAILURE
            }
        }

        if (chain.any { it is ExtractionException }) {
            return when {
                looksLikeApiChange(combinedMessage) -> YouTubeFailureCategory.YOUTUBE_API_CHANGE
                else -> YouTubeFailureCategory.NEWPIPE_PARSING_FAILURE
            }
        }

        if (chain.any { it is IOException }) {
            return YouTubeFailureCategory.NETWORK_OUTAGE
        }

        return YouTubeFailureCategory.MONITOR_INFRASTRUCTURE_FAILURE
    }

    /** Foreground evidence only: never infer an HTTP response from digits in URLs,
     * or a deletion, IP block or expired signature from a bare 403. Existing monitor
     * classifications and retry/removal policy are independent of app diagnostics.
     */
    fun classifyPlaybackFailure(
        chain: List<Throwable>,
        httpStatus: Int?,
        mediaRequest: Boolean,
        expiredStreamVerified: Boolean,
    ): YouTubeFailureCategory {
        val type = chain.take(12)
        if (type.any { it is SignInConfirmNotBotException }) return YouTubeFailureCategory.BOT_CHALLENGE
        if (httpStatus == 429) return YouTubeFailureCategory.HTTP_429
        if (expiredStreamVerified && mediaRequest && httpStatus in setOf(403, 410)) return YouTubeFailureCategory.EXPIRED_STREAM_URL
        if (httpStatus == 403) return YouTubeFailureCategory.HTTP_403
        if (httpStatus == 408 || httpStatus == 504) return YouTubeFailureCategory.TIMEOUT
        for (cause in type) {
            when (cause) {
                is ReCaptchaException -> return YouTubeFailureCategory.RATE_LIMITED
                is AgeRestrictedContentException -> return YouTubeFailureCategory.AGE_RESTRICTION
                is GeographicRestrictionException -> return YouTubeFailureCategory.REGIONAL_RESTRICTION
                is PrivateContentException -> return YouTubeFailureCategory.VIDEO_PRIVATE
                is UnknownHostException -> return YouTubeFailureCategory.DNS_FAILURE
                is SocketTimeoutException -> return YouTubeFailureCategory.TIMEOUT
                is SSLException -> return YouTubeFailureCategory.TLS_FAILURE
                is ConnectException, is NoRouteToHostException, is SocketException -> return YouTubeFailureCategory.NETWORK_OUTAGE
            }
        }
        type.filterIsInstance<ContentNotAvailableException>().firstOrNull()?.let {
            return classifyContentNotAvailableMessage(
                it.message
                    .orEmpty()
                    .take(1024)
                    .lowercase(Locale.US),
            )
        }
        type.filterIsInstance<ParsingException>().firstOrNull()?.let {
            // An extractor parser symptom, not proof that YouTube deployed a change.
            val message =
                it.message
                    .orEmpty()
                    .take(1024)
                    .lowercase(Locale.US)
            if ("missing player response" in message || "invalid innertube response" in message) {
                return YouTubeFailureCategory.YOUTUBE_API_CHANGE
            }
            return YouTubeFailureCategory.NEWPIPE_PARSING_FAILURE
        }
        return if (mediaRequest) YouTubeFailureCategory.MEDIA_DOWNLOAD_FAILURE else YouTubeFailureCategory.UNKNOWN_EXTRACTION_FAILURE
    }

    /** NewPipe v0.27.1 does not expose the integer on HttpResponseException.
     * Read only the status line in its Response constructor format, not the URL.
     */
    fun extractorHttpStatus(chain: List<Throwable>): Int? {
        for (e in chain.take(12)) {
            if (e is ReCaptchaException && e.message == "YouTube rate-limited request (HTTP 429)") return 429
            if (e is HttpResponseException) {
                val message = e.message ?: continue
                if (message.startsWith("Error in HTTP Response for ")) {
                    val line = message.substringAfter("\n\t", "").substringBefore(" - ")
                    if (line.length == 3) return line.toIntOrNull()?.takeIf { it in 100..599 }
                }
            }
        }
        return null
    }

    fun classifyMediaProbeFailure(
        httpStatus: Int?,
        error: Throwable?,
        plausibleMedia: Boolean,
    ): YouTubeFailureCategory {
        if (error != null) {
            val fromError = classifyThrowable(error)
            return if (fromError == YouTubeFailureCategory.MONITOR_INFRASTRUCTURE_FAILURE) {
                YouTubeFailureCategory.MEDIA_DOWNLOAD_FAILURE
            } else {
                fromError
            }
        }
        return when (httpStatus) {
            403 -> YouTubeFailureCategory.HTTP_403
            410 -> YouTubeFailureCategory.EXPIRED_STREAM_URL
            429 -> YouTubeFailureCategory.HTTP_429
            408, 504 -> YouTubeFailureCategory.TIMEOUT
            else -> if (!plausibleMedia) YouTubeFailureCategory.MEDIA_DOWNLOAD_FAILURE else YouTubeFailureCategory.MEDIA_DOWNLOAD_FAILURE
        }
    }

    fun sanitizeDiagnostic(message: String?): String {
        val raw = message?.trim().orEmpty()
        if (raw.isBlank()) return ""
        return raw
            .replace(GOOGLEVIDEO_URL_REGEX, "https://[REDACTED_MEDIA_HOST]")
            .replace(SENSITIVE_QUERY_PARAM_REGEX, "$1REDACTED")
            .replace(HEADER_SECRET_REGEX, "$1REDACTED")
            .take(360)
    }

    private fun classifyContentNotAvailableMessage(message: String): YouTubeFailureCategory =
        classifyRestrictedOrUnavailableMessage(message)
            ?: when {
                hasExplicitPrivateEvidence(message) -> YouTubeFailureCategory.VIDEO_PRIVATE
                hasExplicitDeletionEvidence(message) -> YouTubeFailureCategory.VIDEO_DELETED
                else -> YouTubeFailureCategory.TEMPORARY_UNAVAILABLE
            }

    private fun classifyRestrictedOrUnavailableMessage(message: String): YouTubeFailureCategory? =
        when {
            // Check explicit regional, copyright, age, auth, and members/temporary gates FIRST
            // so ambiguous messages like "no longer available in your region" or copyright notices
            // are never misclassified as permanent deletion.
            message.contains("in your region") ||
                message.contains("not available in your region") ||
                message.contains("no longer available in your region") ||
                message.contains("in your country") ||
                message.contains("not available in your country") ||
                message.contains("blocked it in your country") ||
                message.contains("geographic") ||
                message.contains("geo-blocked") -> YouTubeFailureCategory.REGIONAL_RESTRICTION

            message.contains("copyright") -> YouTubeFailureCategory.TEMPORARY_UNAVAILABLE

            message.contains("age-restricted") ||
                message.contains("confirm your age") ||
                message.contains("sign in to confirm your age") ||
                message.contains("inappropriate for some users") -> YouTubeFailureCategory.AGE_RESTRICTION

            message.contains("members-only") ||
                message.contains("members only") ||
                message.contains("join this channel") ||
                message.contains("sign in to watch") ||
                message.contains("sign in required") ||
                message.contains("login required") ||
                message.contains("authentication required") ||
                message.contains("premiere") ||
                message.contains("live event will begin") ||
                message.contains("live stream recording is not available") ||
                message.contains("being processed") -> YouTubeFailureCategory.TEMPORARY_UNAVAILABLE

            else -> null
        }

    private fun hasExplicitPrivateEvidence(message: String): Boolean =
        message.contains("this video is private") ||
            message.contains("video is private") ||
            message.contains("private video")

    private fun hasExplicitDeletionEvidence(message: String): Boolean =
        message.contains("video has been removed by the uploader") ||
            message.contains("has been removed for violating") ||
            message.contains("removed by the uploader") ||
            message.contains("account associated with this video has been terminated") ||
            message.contains("video has been deleted") ||
            message.contains("this video does not exist")

    private fun classifyFromMessage(message: String): YouTubeFailureCategory? {
        classifyRestrictedOrUnavailableMessage(message)?.let { return it }

        return when {
            message.contains("confirm you're not a bot") ||
                message.contains("confirm not a bot") ||
                message.contains("sign in to confirm") -> {
                YouTubeFailureCategory.BOT_CHALLENGE
            }

            message.contains("http 429") || message.contains("status code 429") || message.contains("too many requests") -> {
                YouTubeFailureCategory.HTTP_429
            }

            message.contains("rate limit") || message.contains("rate-limit") || message.contains("captcha") -> {
                YouTubeFailureCategory.RATE_LIMITED
            }

            message.contains("403") -> {
                YouTubeFailureCategory.HTTP_403
            }

            hasExplicitPrivateEvidence(message) -> {
                YouTubeFailureCategory.VIDEO_PRIVATE
            }

            hasExplicitDeletionEvidence(message) -> {
                YouTubeFailureCategory.VIDEO_DELETED
            }

            message.contains("rejected non-16:9") || message.contains("unsupported codec") -> {
                YouTubeFailureCategory.UNSUPPORTED_CODEC
            }

            message.contains("no playable stream") ||
                message.contains("no suitable stream") ||
                message.contains("no audio-only stream") -> {
                YouTubeFailureCategory.MISSING_SUITABLE_FORMAT
            }

            message.contains("timed out") || message.contains("timeout") -> {
                YouTubeFailureCategory.TIMEOUT
            }

            message.contains("unknownhost") || message.contains("name or service not known") -> {
                YouTubeFailureCategory.DNS_FAILURE
            }

            else -> {
                null
            }
        }
    }

    private fun looksLikeApiChange(message: String): Boolean =
        message.contains("innertube") ||
            message.contains("visitor") ||
            message.contains("player response") ||
            message.contains("could not get") ||
            message.contains("json") ||
            message.contains("regex") ||
            message.contains("signature") ||
            message.contains("deobfuscation")
}
