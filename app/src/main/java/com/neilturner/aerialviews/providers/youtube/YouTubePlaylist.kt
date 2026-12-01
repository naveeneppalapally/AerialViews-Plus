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

internal fun applyYouTubeMixWeight(
    media: List<AerialMedia>,
    youtubeWeight: Int,
    random: Random = Random.Default,
): List<AerialMedia> {
    if (media.isEmpty()) {
        return emptyList()
    }

    val normalizedWeight = youtubeWeight.coerceIn(MIN_YOUTUBE_WEIGHT, MAX_YOUTUBE_WEIGHT)
    val hasYouTube = media.any { it.source == AerialMediaSource.YOUTUBE }
    val hasOtherSources = media.any { it.source != AerialMediaSource.YOUTUBE }
    val hasCuratedYouTube =
        media.any {
            it.source == AerialMediaSource.YOUTUBE && it.metadata.approvedSegmentId.isNotBlank()
        }
    if (!hasYouTube || !hasOtherSources) {
        return if (hasCuratedYouTube) media else media.shuffled(random)
    }

    val buckets = linkedMapOf<AerialMediaSource, ArrayDeque<AerialMedia>>()
    media
        .groupBy { it.source }
        .forEach { (source, items) ->
            // Keep CuratedQueuePlanner's unseen-first, source-diverse order intact for curated YouTube items.
            val ordered =
                if (source == AerialMediaSource.YOUTUBE &&
                    items.any { it.metadata.approvedSegmentId.isNotBlank() }
                ) {
                    items
                } else {
                    items.shuffled(random)
                }
            buckets[source] = ArrayDeque(ordered)
        }

    val weightedSources =
        buckets.keys.flatMap { source ->
            List(if (source == AerialMediaSource.YOUTUBE) normalizedWeight else 1) { source }
        }

    val mixedMedia = mutableListOf<AerialMedia>()
    while (mixedMedia.size < media.size) {
        var addedInCycle = false
        weightedSources.shuffled(random).forEach { source ->
            val bucket = buckets[source] ?: return@forEach
            val nextItem = bucket.pollFirst() ?: return@forEach
            mixedMedia += nextItem
            addedInCycle = true
        }

        if (!addedInCycle) {
            break
        }
    }

    return mixedMedia
}

private const val MIN_YOUTUBE_WEIGHT = 1
private const val MAX_YOUTUBE_WEIGHT = 3
