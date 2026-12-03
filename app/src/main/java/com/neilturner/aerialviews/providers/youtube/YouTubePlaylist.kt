package com.neilturner.aerialviews.providers.youtube

import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.videos.AerialMedia
import java.util.ArrayDeque
import kotlin.random.Random

internal fun filterAvailableYouTubeMedia(media: List<AerialMedia>): List<AerialMedia> {
    if (media.none { it.source == AerialMediaSource.YOUTUBE }) {
        return media
    }
    val youtubeUnavailable = YouTubeThrottling.isYouTubeUnavailable()
    return media.filterNot { item ->
        if (item.source != AerialMediaSource.YOUTUBE) {
            return@filterNot false
        }
        youtubeUnavailable ||
            YouTubeThrottling.isVideoSuppressed(item.uri.toString()) ||
            YouTubeThrottling.isVideoSuppressed(
                item.metadata.exif.description
                    .orEmpty(),
            )
    }
}

internal fun youTubeCycleCountForLevel(level: Int): Int =
    when (level.coerceIn(MIN_YOUTUBE_WEIGHT, MAX_YOUTUBE_WEIGHT)) {
        1 -> 1
        2 -> 4
        else -> 8
    }

/**
 * Interleaves YouTube videos with all non-YouTube AerialViews providers treated as one combined stream
 * so the configured ratio (1:1, 4:1, or 8:1) reflects YouTube vs AerialViews overall rather than
 * per-provider buckets.
 */
internal fun applyYouTubeMixWeight(
    media: List<AerialMedia>,
    youtubeWeight: Int,
    random: Random = Random.Default,
): List<AerialMedia> {
    if (media.isEmpty()) {
        return emptyList()
    }

    val youtubeItems = media.filter { it.source == AerialMediaSource.YOUTUBE }
    val aerialViewsItems = media.filter { it.source != AerialMediaSource.YOUTUBE }
    if (youtubeItems.isEmpty() || aerialViewsItems.isEmpty()) {
        return media
    }

    val youtubePerCycle = youTubeCycleCountForLevel(youtubeWeight)
    val youtubeQueue = ArrayDeque(youtubeItems)
    val aerialViewsQueue = ArrayDeque(aerialViewsItems)
    val mixedMedia = ArrayList<AerialMedia>(media.size)

    while (youtubeQueue.isNotEmpty() && aerialViewsQueue.isNotEmpty()) {
        repeat(youtubePerCycle) {
            youtubeQueue.pollFirst()?.let { mixedMedia += it }
        }
        aerialViewsQueue.pollFirst()?.let { mixedMedia += it }
    }

    while (youtubeQueue.isNotEmpty()) {
        mixedMedia += youtubeQueue.removeFirst()
    }
    while (aerialViewsQueue.isNotEmpty()) {
        mixedMedia += aerialViewsQueue.removeFirst()
    }

    return mixedMedia
}

private const val MIN_YOUTUBE_WEIGHT = 1
private const val MAX_YOUTUBE_WEIGHT = 3
