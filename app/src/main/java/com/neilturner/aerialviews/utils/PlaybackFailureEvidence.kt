package com.neilturner.aerialviews.utils

import androidx.annotation.OptIn
import androidx.media3.common.PlaybackException
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.HttpDataSource
import androidx.media3.exoplayer.source.ClippingMediaSource
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.videos.AerialMedia
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import java.time.ZoneOffset
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import java.time.format.DateTimeParseException
import java.time.format.ResolverStyle
import java.util.Locale

internal enum class MediaObservation : DiagnosticValue {
    CLIPPING_FAILURE,
    CLIPPED_SOURCE_ENDED_BEFORE_EXPECTED,
    EXPECTED_AUDIO_NOT_SELECTED,
}

internal enum class RendererFailure : DiagnosticValue {
    INITIALIZATION,
    DECODING,
    RESOURCES_RECLAIMED,
    UNSUPPORTED_CODEC,
    EXCEEDS_CAPABILITIES,
    AUDIO_OUTPUT_INIT,
    AUDIO_OUTPUT_WRITE,
}

// Local URI equality identifies the failing request; neither the URI nor the exception is sent.
@OptIn(UnstableApi::class)
internal object PlaybackFailureEvidence {
    // IMF-fixdate only. The generic RFC 1123 parser also admits missing weekdays and seconds.
    private val httpDate =
        DateTimeFormatter
            .ofPattern("EEE, dd MMM uuuu HH:mm:ss 'GMT'", Locale.US)
            .withResolverStyle(ResolverStyle.STRICT)
            .withZone(ZoneOffset.UTC)

    fun fields(
        error: Throwable,
        media: AerialMedia?,
        rendered: Boolean,
    ): Array<Pair<DiagnosticField, Enum<*>>> {
        val fallback = if (rendered) YouTubeDiagnosticStage.ACTIVE_PLAYBACK else YouTubeDiagnosticStage.PLAYBACK_PREPARATION
        if (generateSequence(error) { it.cause }.take(8).any { it is ClippingMediaSource.IllegalClippingException }) {
            return arrayOf(DiagnosticField.STAGE to fallback, DiagnosticField.REASON to MediaObservation.CLIPPING_FAILURE)
        }
        val code = (error as? PlaybackException)?.errorCode
        val renderer = rendererFailure(code)
        if (renderer != null) return arrayOf(DiagnosticField.STAGE to fallback, DiagnosticField.REASON to renderer)
        if (media == null || media.source != AerialMediaSource.YOUTUBE) return arrayOf(DiagnosticField.STAGE to fallback)
        val http = generateSequence(error) { it.cause }.take(8).filterIsInstance<HttpDataSource.HttpDataSourceException>().firstOrNull()
        val request = http?.dataSpec?.uri
        val stream = media.uri
        val manifestParsing =
            code == PlaybackException.ERROR_CODE_PARSING_MANIFEST_MALFORMED ||
                code == PlaybackException.ERROR_CODE_PARSING_MANIFEST_UNSUPPORTED
        val stage =
            when {
                request != null && (request == media.audioUri || request.toString() == media.audioStreamUrl) -> {
                    YouTubeDiagnosticStage.AUDIO_REQUEST
                }

                (manifestParsing || request == stream) && media.audioStreamUrl.isBlank() -> {
                    val path = stream.path.orEmpty()
                    when {
                        path.contains("manifest/dash", true) || path.endsWith(".mpd", true) -> YouTubeDiagnosticStage.DASH_MANIFEST
                        path.contains("manifest/hls", true) || path.endsWith(".m3u8", true) -> YouTubeDiagnosticStage.HLS_MANIFEST
                        request == stream -> YouTubeDiagnosticStage.VIDEO_REQUEST
                        else -> fallback
                    }
                }

                request == stream -> {
                    YouTubeDiagnosticStage.VIDEO_REQUEST
                }

                else -> {
                    fallback
                } // A failed segment is not automatically a failed manifest or audio request.
            }
        val expired =
            (stage == YouTubeDiagnosticStage.VIDEO_REQUEST || stage == YouTubeDiagnosticStage.AUDIO_REQUEST) &&
                http is HttpDataSource.InvalidResponseCodeException &&
                declaredDeadlinePassed(http)
        return YouTubeDiagnosticEvidence.from(error, stage, expiredStreamVerified = expired).fields
    }

    // The rejected, selected rendition carried its own expiry. Room and Projectivy cache TTLs
    // are our eviction policy, not evidence about the provider. No URL or timestamp leaves here.
    private fun declaredDeadlinePassed(response: HttpDataSource.InvalidResponseCodeException): Boolean {
        if (response.responseCode != 403 && response.responseCode != 410) return false
        val raw = response.dataSpec.uri.toString()
        if (raw.length > 16_384) return false
        val url = raw.toHttpUrlOrNull() ?: return false
        if (!url.isHttps || url.port != 443 || url.username.isNotEmpty() || url.password.isNotEmpty() ||
            url.fragment != null || !url.host.endsWith(".googlevideo.com") || url.encodedPath != "/videoplayback"
        ) {
            return false
        }
        val deadline =
            url
                .queryParameterValues("expire")
                .singleOrNull()
                ?.takeIf { it.length == 10 && it.first() != '0' && it.all { c -> c in '0'..'9' } }
                ?.toLongOrNull() ?: return false
        val signedFields = url.queryParameterValues("sparams").singleOrNull()?.split(',') ?: return false
        val signatures = url.queryParameterValues("sig") + url.queryParameterValues("signature")
        if (signedFields.count { it == "expire" } != 1 || signatures.singleOrNull().isNullOrBlank()) return false

        // A bad device clock, stale response, malformed/ambiguous Date or boundary second
        // cannot establish expiry. The deadline passing does not establish why the CDN refused.
        val date =
            response.headerFields.entries
                .singleOrNull { it.key.equals("Date", ignoreCase = true) }
                ?.value
                ?.singleOrNull()
                ?.takeIf { it.length == 29 } ?: return false
        val responseTime =
            try {
                ZonedDateTime.parse(date, httpDate).toEpochSecond()
            } catch (_: DateTimeParseException) {
                return false
            }
        val now = System.currentTimeMillis() / 1000
        return responseTime in (now - 300)..(now + 300) && deadline < minOf(responseTime, now)
    }

    // Historical Analytics events can arrive after setMediaSource on the SAME player. In particular
    // a delayed old renderer must not spend the new item's one-hour frame-drop budget.
    fun currentDrop(
        eventTimeline: Any,
        eventCurrentTimeline: Any,
        activeTimeline: Any,
        eventWindow: Int,
        eventCurrentWindow: Int,
        activeWindow: Int,
        period: Any?,
        currentPeriod: Any?,
    ): Boolean =
        eventWindow >= 0 && eventWindow == eventCurrentWindow && eventWindow == activeWindow &&
            eventTimeline == eventCurrentTimeline && eventCurrentTimeline == activeTimeline &&
            period != null && period == currentPeriod

    // Only a known, non-live clipped source proven shorter than its promised window can qualify.
    fun earlyClipEnd(
        expectedMs: Long,
        durationMs: Long,
        positionMs: Long,
    ): Boolean =
        durationMs > 0 && expectedMs > durationMs && expectedMs - durationMs > 2_000 &&
            positionMs in (durationMs - 1_000).coerceAtLeast(0)..durationMs

    fun rendererFailure(code: Int?): RendererFailure? =
        when (code) {
            PlaybackException.ERROR_CODE_DECODER_INIT_FAILED -> RendererFailure.INITIALIZATION
            PlaybackException.ERROR_CODE_DECODING_FAILED -> RendererFailure.DECODING
            PlaybackException.ERROR_CODE_DECODING_RESOURCES_RECLAIMED -> RendererFailure.RESOURCES_RECLAIMED
            PlaybackException.ERROR_CODE_DECODING_FORMAT_UNSUPPORTED -> RendererFailure.UNSUPPORTED_CODEC
            PlaybackException.ERROR_CODE_DECODING_FORMAT_EXCEEDS_CAPABILITIES -> RendererFailure.EXCEEDS_CAPABILITIES
            PlaybackException.ERROR_CODE_AUDIO_TRACK_INIT_FAILED -> RendererFailure.AUDIO_OUTPUT_INIT
            PlaybackException.ERROR_CODE_AUDIO_TRACK_WRITE_FAILED -> RendererFailure.AUDIO_OUTPUT_WRITE
            else -> null
        }
}
