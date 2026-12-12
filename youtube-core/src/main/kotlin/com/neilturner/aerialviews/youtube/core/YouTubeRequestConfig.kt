package com.neilturner.aerialviews.youtube.core

import java.util.Locale

/**
 * Shared YouTube HTTP request headers, timeouts, and video ID parsing reused across
 * both the Android TV application and the standalone JVM health-monitoring harness.
 */
object YouTubeRequestConfig {
    // Matches NewPipeExtractor v0.27.x Firefox ESR default client header.
    const val USER_AGENT =
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:153.0) Gecko/20100101 Firefox/153.0"
    const val REFERER = "https://www.youtube.com/"
    const val ORIGIN = "https://www.youtube.com"
    const val MAX_DOWNLOAD_BYTES = 8L * 1024L * 1024L
    const val CONNECT_TIMEOUT_SECONDS = 10L
    const val READ_TIMEOUT_SECONDS = 15L
    const val WRITE_TIMEOUT_SECONDS = 10L

    private val YOUTUBE_VIDEO_ID_REGEX = Regex("^[A-Za-z0-9_-]{11}$")
    private val QUERY_VIDEO_ID_REGEX = Regex("(?:^|[?&])v=([^&#]+)")
    private val ALLOWED_HOSTS =
        setOf(
            "youtube.com",
            "youtu.be",
            "youtube-nocookie.com",
        )
    private val SUPPORTED_EMBED_SEGMENTS = setOf("embed", "shorts", "live", "v")
    private val NON_VIDEO_ID_PATH_SEGMENTS =
        setOf(
            "watch",
            "results",
            "playlist",
            "channel",
            "feed",
            "hashtag",
            "shorts",
            "live",
            "embed",
        )

    fun playbackRequestHeaders(): Map<String, String> =
        mapOf(
            "User-Agent" to USER_AGENT,
            "Referer" to REFERER,
            "Origin" to ORIGIN,
        )

    fun isValidVideoId(candidate: String): Boolean = YOUTUBE_VIDEO_ID_REGEX.matches(candidate)

    fun extractVideoId(input: String): String? {
        val trimmed = input.trim()
        if (trimmed.isBlank() || trimmed.any(Char::isWhitespace)) {
            return null
        }

        if ('/' !in trimmed && ':' !in trimmed && '?' !in trimmed && '#' !in trimmed) {
            return trimmed.takeIf(::isValidVideoId)
        }

        val hasScheme = trimmed.contains("://")
        var host = ""
        var pathAndQuery = trimmed
        if (hasScheme) {
            val scheme = trimmed.substringBefore("://").lowercase(Locale.US)
            if (scheme != "http" && scheme != "https") {
                return null
            }
            val afterScheme = trimmed.substringAfter("://")
            val authority = afterScheme.substringBefore('/').substringBefore('?').substringBefore('#')
            host = authority.substringAfterLast('@').substringBefore(':').lowercase(Locale.US)
            if (!isAllowedYouTubeHost(host)) {
                return null
            }
            pathAndQuery =
                if ('/' in afterScheme) {
                    "/" + afterScheme.substringAfter('/')
                } else {
                    ""
                }
        } else if (!trimmed.startsWith("/") && !trimmed.startsWith("?")) {
            val firstSegment =
                trimmed
                    .substringBefore('/')
                    .substringBefore('?')
                    .substringBefore('#')
                    .lowercase(Locale.US)
            if (isAllowedYouTubeHost(firstSegment)) {
                host = firstSegment
                pathAndQuery = if ('/' in trimmed) "/" + trimmed.substringAfter('/') else ""
            } else {
                return null
            }
        }

        val queryPart = pathAndQuery.substringAfter('?', "").substringBefore('#')
        if (queryPart.isNotEmpty()) {
            val queryMatch = QUERY_VIDEO_ID_REGEX.find(queryPart)?.groupValues?.getOrNull(1)
            if (queryMatch != null) {
                return queryMatch.takeIf(::isValidVideoId)
            }
        }

        val cleanPath = pathAndQuery.substringBefore('?').substringBefore('#')
        val segments = cleanPath.split('/').filter { it.isNotBlank() }
        if (segments.isEmpty()) {
            return null
        }

        val candidate =
            if (host == "youtu.be" || host.endsWith(".youtu.be")) {
                segments.singleOrNull()
            } else if (segments.first().lowercase(Locale.US) in SUPPORTED_EMBED_SEGMENTS) {
                segments.getOrNull(1)
            } else {
                null
            }

        return candidate?.takeIf {
            it.lowercase(Locale.US) !in NON_VIDEO_ID_PATH_SEGMENTS && isValidVideoId(it)
        }
    }

    private fun isAllowedYouTubeHost(host: String): Boolean {
        if (host.isBlank()) return false
        return ALLOWED_HOSTS.any { allowed -> host == allowed || host.endsWith(".$allowed") }
    }
}
