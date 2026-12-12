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

    private val QUERY_VIDEO_ID_REGEX = Regex("[?&]v=([^&#]+)")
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
        )

    fun playbackRequestHeaders(): Map<String, String> =
        mapOf(
            "User-Agent" to USER_AGENT,
            "Referer" to REFERER,
            "Origin" to ORIGIN,
        )

    fun extractVideoId(videoPageUrl: String): String? {
        QUERY_VIDEO_ID_REGEX
            .find(videoPageUrl)
            ?.groupValues
            ?.getOrNull(1)
            ?.takeIf { it.isNotBlank() }
            ?.let { return it }

        val trimmedPath =
            videoPageUrl
                .substringAfter("://", videoPageUrl)
                .substringAfter('/', "")
                .substringBefore('?')
                .substringBefore('#')
                .substringAfterLast('/')

        // A bare endpoint path (".../watch" with no ?v=) is not a video ID.
        return trimmedPath.takeIf { it.isNotBlank() && it.lowercase(Locale.US) !in NON_VIDEO_ID_PATH_SEGMENTS }
    }
}
