package com.neilturner.aerialviews.services

import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.ProviderSourceType
import com.neilturner.aerialviews.models.music.MusicTrack
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.providers.MediaProvider
import com.neilturner.aerialviews.providers.ProviderFetchResult
import com.neilturner.aerialviews.utils.parallelForEach
import kotlinx.coroutines.CancellationException
import timber.log.Timber
import java.util.concurrent.CopyOnWriteArrayList
import kotlin.random.Random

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
        // YouTube items never match Apple/Amazon/Comm feed metadata; skip reading
        // raw provider JSONs when there are no non-YouTube items to enrich.
        if (enrichedMedia.any { it.source != AerialMediaSource.YOUTUBE }) {
            providers.forEach {
                try {
                    enrichedMedia = it.fetchMetadata(enrichedMedia)
                } catch (ex: Exception) {
                    Timber.e(ex, "Exception while fetching metadata")
                }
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
                        is ProviderFetchResult.Success -> {
                            media.addAll(result.media)
                        }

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

    fun weightedInterleavedShuffle(
        media: List<AerialMedia>,
        random: Random = Random.Default,
    ): List<AerialMedia> {
        if (media.size < 2) return media

        val queues =
            media
                .groupBy { it.source }
                .values
                .map { items ->
                    // Preserve CuratedQueuePlanner's unseen-first, source-diverse order for YouTube segments.
                    val ordered =
                        if (items.firstOrNull()?.source == AerialMediaSource.YOUTUBE &&
                            items.any { it.metadata.approvedSegmentId.isNotBlank() }
                        ) {
                            items
                        } else {
                            items.shuffled(random)
                        }
                    ordered.toCollection(ArrayDeque())
                }.filter { it.isNotEmpty() }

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
}
