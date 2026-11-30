package com.neilturner.aerialviews.services

import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.ProviderSourceType
import com.neilturner.aerialviews.models.music.MusicTrack
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.providers.MediaProvider
import com.neilturner.aerialviews.providers.ProviderFetchResult
import com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
import com.neilturner.aerialviews.utils.parallelForEach
import java.util.ArrayDeque
import java.util.concurrent.CopyOnWriteArrayList
import kotlin.random.Random
import kotlinx.coroutines.CancellationException
import timber.log.Timber

internal object MediaServiceHelper {
    internal data class ProviderError(
        val providerType: ProviderSourceType,
        val providerName: String,
        val message: String,
    )

    internal data class ProviderContentResult(
        val media: List<AerialMedia>,
        val tracks: List<MusicTrack>,
        val errors: List<ProviderError> = emptyList(),
    )

    suspend fun addMetadataToManifestVideos(
        media: List<AerialMedia>,
        providers: List<MediaProvider>,
    ): Pair<List<AerialMedia>, List<AerialMedia>> {
        val matched = CopyOnWriteArrayList<AerialMedia>()
        val unmatched = CopyOnWriteArrayList<AerialMedia>()

        // Approved identity/bounds belong to the catalog, never filename enrichment.
        val approved = media.filter { it.metadata.approvedSegmentId.isNotBlank() }
        var enrichedMedia = media.filter { it.metadata.approvedSegmentId.isBlank() }
        providers.forEach {
            try {
                enrichedMedia = it.fetchMetadata(enrichedMedia)
            } catch (ex: Exception) {
                Timber.e(ex, "Exception while fetching metadata")
            }
        }

        // Split into matched (has metadata) and unmatched
        (enrichedMedia + approved).forEach { video ->
            if (video.metadata.shortDescription.isNotEmpty() || video.metadata.pointsOfInterest.isNotEmpty()) {
                matched.add(video)
            } else {
                unmatched.add(video)
            }
        }

        return Pair(matched, unmatched)
    }

    suspend fun buildProviderContent(providers: List<MediaProvider>): Pair<List<AerialMedia>, List<MusicTrack>> {
        val result = buildProviderContentWithErrors(providers)
        return Pair(result.media, result.tracks)
    }

    suspend fun buildProviderContentWithErrors(providers: List<MediaProvider>): ProviderContentResult {
        val media = CopyOnWriteArrayList<AerialMedia>()
        val tracks = CopyOnWriteArrayList<MusicTrack>()
        val errors = CopyOnWriteArrayList<ProviderError>()

        providers
            .filter { it.enabled }
            .parallelForEach { provider ->
                val providerName = provider::class.java.simpleName.ifBlank { provider.type.name }
                try {
                    provider.prepare()
                    when (val result = provider.fetch()) {
                        is ProviderFetchResult.Success -> media.addAll(result.media)
                        is ProviderFetchResult.Error -> {
                            Timber.w("Provider %s (%s) returned error: %s", providerName, provider.type, result.message)
                            errors.add(ProviderError(provider.type, providerName, result.message))
                        }
                    }
                    tracks.addAll(provider.fetchMusic())
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (ex: Exception) {
                    Timber.e(ex, "Exception while fetching media from %s (%s)", providerName, provider.type)
                    errors.add(
                        ProviderError(
                            providerType = provider.type,
                            providerName = providerName,
                            message = ex.message?.takeIf { it.isNotBlank() } ?: "Provider failed unexpectedly",
                        ),
                    )
                }
            }
        return ProviderContentResult(
            media = media.toList(),
            tracks = tracks.toList(),
            errors = errors.toList(),
        )
    }

    fun filterAvailableYouTubeMedia(media: List<AerialMedia>): List<AerialMedia> {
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
                YouTubeThrottling.isVideoSuppressed(item.metadata.exif.description.orEmpty())
        }
    }

    fun weightedInterleavedShuffle(
        media: List<AerialMedia>,
        random: Random = Random.Default,
    ): List<AerialMedia> {
        if (media.size < 2) return media

        val queues =
            media
                .groupBy { it.source }
                .values
                .map { items -> items.shuffled(random).toCollection(ArrayDeque()) }
                .filter { it.isNotEmpty() }

        val result = ArrayList<AerialMedia>(media.size)

        while (queues.any { it.isNotEmpty() }) {
            val totalRemaining = queues.sumOf { it.size }
            var selection = random.nextInt(totalRemaining)

            for (queue in queues) {
                if (queue.isEmpty()) continue
                if (selection < queue.size) {
                    result += queue.removeFirst()
                    break
                }
                selection -= queue.size
            }
        }

        return result
    }

    fun applyYouTubeMixWeight(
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
        if (!hasYouTube || !hasOtherSources) {
            return media.shuffled(random)
        }

        val buckets = linkedMapOf<AerialMediaSource, ArrayDeque<AerialMedia>>()
        media.shuffled(random).forEach { item ->
            buckets.getOrPut(item.source) { ArrayDeque() }.addLast(item)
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
}
