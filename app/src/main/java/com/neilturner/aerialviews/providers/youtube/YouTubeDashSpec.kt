package com.neilturner.aerialviews.providers.youtube

import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import java.net.URI
import java.net.URLDecoder
import java.nio.charset.StandardCharsets

/**
 * DASH Initialization + SegmentBase byte-range metadata for a single adaptive
 * media representation extracted from YouTube.
 */
@Serializable
data class YouTubeDashTrackSpec(
    val url: String,
    val mimeType: String,
    val codecs: String = "",
    val bandwidth: Int = 0,
    val width: Int = 0,
    val height: Int = 0,
    val frameRate: Int = 0,
    val initStart: Int,
    val initEnd: Int,
    val indexStart: Int,
    val indexEnd: Int,
) {
    fun hasValidRanges(): Boolean =
        url.isNotBlank() &&
            mimeType.isNotBlank() &&
            initStart >= 0 &&
            initEnd >= initStart &&
            indexStart > initEnd &&
            indexEnd >= indexStart
}

/**
 * Combined DASH track bundle (video plus optional adaptive audio) used to build
 * local static MPD manifests with a `presentationTimeOffset` intro-skip.
 */
@Serializable
data class YouTubeDashMediaSpec(
    val video: YouTubeDashTrackSpec,
    val audio: YouTubeDashTrackSpec? = null,
    val durationMs: Long = 0L,
) {
    fun isUsable(): Boolean = video.hasValidRanges() && (audio == null || audio.hasValidRanges())
}

internal object YouTubeDashSpecCodec {
    private val json =
        Json {
            ignoreUnknownKeys = true
            encodeDefaults = false
        }

    fun encode(spec: YouTubeDashMediaSpec): String = if (spec.isUsable()) json.encodeToString(spec) else ""

    fun decodeOrNull(raw: String?): YouTubeDashMediaSpec? {
        val text = raw?.trim().orEmpty()
        if (text.isBlank()) return null
        return runCatching { json.decodeFromString<YouTubeDashMediaSpec>(text) }
            .getOrNull()
            ?.takeIf { it.isUsable() }
    }

    fun resolveVideoMimeType(
        formatMimeType: String?,
        codecs: String?,
        streamUrl: String,
    ): String {
        val explicit = formatMimeType?.trim()?.lowercase().orEmpty()
        if (explicit == "video/mp4" || explicit == "video/webm") {
            return explicit
        }
        val queryMime = extractMimeParam(streamUrl)
        if (queryMime == "video/mp4" || queryMime == "video/webm") {
            return queryMime
        }
        val normalizedCodecs = codecs?.trim()?.lowercase().orEmpty()
        return when {
            normalizedCodecs.startsWith("vp9") || normalizedCodecs.startsWith("vp09") -> "video/webm"
            normalizedCodecs.startsWith("avc") || normalizedCodecs.startsWith("av01") -> "video/mp4"
            else -> explicit.ifBlank { queryMime }
        }
    }

    fun resolveAudioMimeType(
        formatMimeType: String?,
        codecs: String?,
        streamUrl: String,
    ): String {
        val explicit = formatMimeType?.trim()?.lowercase().orEmpty()
        if (explicit == "audio/mp4" || explicit == "audio/webm") {
            return explicit
        }
        val queryMime = extractMimeParam(streamUrl)
        if (queryMime == "audio/mp4" || queryMime == "audio/webm") {
            return queryMime
        }
        val normalizedCodecs = codecs?.trim()?.lowercase().orEmpty()
        return when {
            normalizedCodecs.startsWith("opus") || normalizedCodecs.startsWith("vorbis") -> "audio/webm"
            normalizedCodecs.startsWith("mp4a") -> "audio/mp4"
            else -> explicit.ifBlank { queryMime }
        }
    }

    private fun extractMimeParam(streamUrl: String): String {
        val query = runCatching { URI(streamUrl).rawQuery }.getOrNull().orEmpty()
        if (query.isBlank()) return ""
        return query
            .split('&')
            .firstNotNullOfOrNull { pair ->
                val parts = pair.split('=', limit = 2)
                if (parts.size == 2 && parts[0] == "mime") {
                    runCatching {
                        URLDecoder.decode(parts[1], StandardCharsets.UTF_8.name())
                    }.getOrDefault(parts[1]).lowercase().trim()
                } else {
                    null
                }
            }.orEmpty()
    }
}
