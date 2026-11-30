package com.neilturner.aerialviews.services

import android.content.Context
import android.os.Bundle
import androidx.preference.PreferenceManager
import com.neilturner.aerialviews.data.network.NetworkHelper
import com.neilturner.aerialviews.models.LoadingStatus
import com.neilturner.aerialviews.models.MediaFetchResult
import com.neilturner.aerialviews.models.MediaPlaylist
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.AerialMediaType
import com.neilturner.aerialviews.models.enums.ProviderSourceType
import com.neilturner.aerialviews.models.enums.TimeOfDay
import com.neilturner.aerialviews.models.music.MusicPlaylist
import com.neilturner.aerialviews.models.prefs.AmazonVideoPrefs
import com.neilturner.aerialviews.models.prefs.AppleVideoPrefs
import com.neilturner.aerialviews.models.prefs.Comm1VideoPrefs
import com.neilturner.aerialviews.models.prefs.Comm2VideoPrefs
import com.neilturner.aerialviews.models.prefs.CustomFeedPrefs
import com.neilturner.aerialviews.models.prefs.GeneralPrefs
import com.neilturner.aerialviews.models.prefs.ImmichMediaPrefs
import com.neilturner.aerialviews.models.prefs.LocalMediaPrefs
import com.neilturner.aerialviews.models.prefs.MusicPrefs
import com.neilturner.aerialviews.models.prefs.NCMemoriesMediaPrefs
import com.neilturner.aerialviews.models.prefs.SambaMediaPrefs
import com.neilturner.aerialviews.models.prefs.SambaMediaPrefs2
import com.neilturner.aerialviews.models.prefs.WebDavMediaPrefs
import com.neilturner.aerialviews.models.prefs.WebDavMediaPrefs2
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.providers.AmazonMediaProvider
import com.neilturner.aerialviews.providers.AppleMediaProvider
import com.neilturner.aerialviews.providers.Comm1MediaProvider
import com.neilturner.aerialviews.providers.Comm2MediaProvider
import com.neilturner.aerialviews.providers.LocalMediaProvider
import com.neilturner.aerialviews.providers.MediaProvider
import com.neilturner.aerialviews.providers.ProviderFetchResult
import com.neilturner.aerialviews.providers.custom.CustomFeedProvider
import com.neilturner.aerialviews.providers.immich.ImmichMediaProvider
import com.neilturner.aerialviews.providers.ncmemories.NCMemoriesMediaProvider
import com.neilturner.aerialviews.providers.samba.SambaMediaProvider
import com.neilturner.aerialviews.providers.webdav.WebDavMediaProvider
import com.neilturner.aerialviews.providers.youtube.YouTubeMediaProvider
import com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
import com.neilturner.aerialviews.services.MediaServiceHelper.addMetadataToManifestVideos
import com.neilturner.aerialviews.services.MediaServiceHelper.buildProviderContentWithErrors
import com.neilturner.aerialviews.providers.youtube.applyYouTubeMixWeight
import com.neilturner.aerialviews.providers.youtube.filterAvailableYouTubeMedia
import com.neilturner.aerialviews.services.MediaServiceHelper.weightedInterleavedShuffle
import com.neilturner.aerialviews.utils.FirebaseHelper
import com.neilturner.aerialviews.utils.filename
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import timber.log.Timber

class MediaService(
    val context: Context,
    private val providers: MutableList<MediaProvider> = mutableListOf(),
    private val config: Config = Config.fromPreferences(),
    private val hashFn: (() -> String)? = null,
) {
    @Volatile
    var lastFetchErrorSummary: String? = null
        private set

    data class Config(
        val removeDuplicates: Boolean,
        val ignoreNonManifestVideos: Boolean,
        val autoTimeOfDay: Boolean,
        val playlistTimeOfDayDayIncludes: Set<String>,
        val playlistTimeOfDayNightIncludes: Set<String>,
        val playlistCache: Boolean,
        val shuffleVideos: Boolean,
        val shuffleMusic: Boolean,
        val repeatMusic: Boolean,
        val wifiOnly: Boolean = false,
    ) {
        companion object {
            fun fromPreferences() =
                Config(
                    removeDuplicates = GeneralPrefs.removeDuplicates,
                    ignoreNonManifestVideos = GeneralPrefs.ignoreNonManifestVideos,
                    autoTimeOfDay = GeneralPrefs.autoTimeOfDay,
                    playlistTimeOfDayDayIncludes = GeneralPrefs.playlistTimeOfDayDayIncludes,
                    playlistTimeOfDayNightIncludes = GeneralPrefs.playlistTimeOfDayNightIncludes,
                    playlistCache = GeneralPrefs.playlistCache,
                    shuffleVideos = GeneralPrefs.shuffleVideos,
                    shuffleMusic = MusicPrefs.shuffle,
                    repeatMusic = MusicPrefs.repeat,
                    wifiOnly = GeneralPrefs.wifiOnly,
                )
        }
    }

    private fun buildCompositeHash(): String {
        val generalParts =
            buildList {
                add(GeneralPrefs.removeDuplicates.toString())
                add(GeneralPrefs.ignoreNonManifestVideos.toString())
                add(GeneralPrefs.autoTimeOfDay.toString())
                if (GeneralPrefs.autoTimeOfDay) add(TimeOfDayHelper.getCurrentTimePeriod().name)
                add(GeneralPrefs.playlistTimeOfDayDayIncludes.sorted().joinToString(","))
                add(GeneralPrefs.playlistTimeOfDayNightIncludes.sorted().joinToString(","))
                add(GeneralPrefs.playlistCache.toString())
                add(GeneralPrefs.shuffleVideos.toString())
                add(MusicPrefs.shuffle.toString())
                add(MusicPrefs.repeat.toString())
            }
        val generalHash = generalParts.joinToString("|")

        val providerHashes = providers.map { "${it.type}:${it.settingsHash()}" }
        return (listOf(generalHash) + providerHashes).joinToString("||").hashCode().toString()
    }

    init {
        if (providers.isEmpty()) {
            providers.add(Comm1MediaProvider(context, Comm1VideoPrefs))
            providers.add(Comm2MediaProvider(context, Comm2VideoPrefs))
            providers.add(AmazonMediaProvider(context, AmazonVideoPrefs))
            providers.add(LocalMediaProvider(context, LocalMediaPrefs))
            providers.add(SambaMediaProvider(context, SambaMediaPrefs))
            providers.add(SambaMediaProvider(context, SambaMediaPrefs2))
            providers.add(WebDavMediaProvider(context, WebDavMediaPrefs))
            providers.add(WebDavMediaProvider(context, WebDavMediaPrefs2))
            providers.add(ImmichMediaProvider(context, ImmichMediaPrefs))
            providers.add(NCMemoriesMediaProvider(context, NCMemoriesMediaPrefs))
            providers.add(AppleMediaProvider(context, AppleVideoPrefs))
            providers.add(CustomFeedProvider(context, CustomFeedPrefs))
            providers.add(YouTubeMediaProvider(context))
        }
        providers.sortBy { it.type == ProviderSourceType.REMOTE }
    }

    suspend fun fetchMedia(onStatus: (status: LoadingStatus) -> Unit = {}): MediaFetchResult =
        withContext(Dispatchers.IO) {
            normalizeYouTubeSourceModeIfNeeded()

            val settingsHash = hashFn?.invoke() ?: buildCompositeHash()
            val networkType = NetworkHelper.getNetworkType(context)
            val filterRemote = config.wifiOnly && !NetworkHelper.isOnWifiOrEthernet(context)
            Timber.i("MediaService: Network: $networkType | WiFi-only mode: ${config.wifiOnly} | Filtering remote sources: $filterRemote")
            val youtubeEnabled = isYouTubeEnabledSafely()
            val cacheRepo =
                if (config.playlistCache && !youtubeEnabled) {
                    com.neilturner.aerialviews.data
                        .PlaylistCacheRepository(context)
                } else {
                    null
                }

            if (config.playlistCache && !youtubeEnabled) {
                if (cacheRepo != null && cacheRepo.isCacheValid(settingsHash)) {
                    val cached = cacheRepo.getCachedPlaylist(filterRemote = filterRemote)
                    if (cached != null) {
                        lastFetchErrorSummary = null
                        onStatus(LoadingStatus.RESUMING)
                        Timber.i("MediaService: USING CACHED PLAYLIST")
                        return@withContext cached
                    } else {
                        Timber.w("MediaService: Cache reported valid but failed to load")
                    }
                } else {
                    Timber.i("MediaService: Cache INVALID or missing, fetching fresh items")
                }
                onStatus(LoadingStatus.BUILDING)
            } else {
                Timber.i("MediaService: Cache DISABLED, fetching fresh items")
                onStatus(LoadingStatus.LOADING)
            }

            val providerContent = buildProviderContentWithErrors(providers)
            val providerErrors = providerContent.errors.toMutableList()
            var media = filterAvailableYouTubeMedia(providerContent.media)
            val tracks = providerContent.tracks

            if (providerContent.media.size != media.size && media.none { it.source == AerialMediaSource.YOUTUBE }) {
                YouTubeThrottling.unavailableReason()?.let { reason ->
                    if (providerErrors.none { it.providerName == "YouTubeMediaProvider" }) {
                        providerErrors.add(
                            MediaServiceHelper.ProviderError(
                                providerType = ProviderSourceType.REMOTE,
                                providerName = "YouTubeMediaProvider",
                                message = reason,
                            ),
                        )
                    }
                }
            }

            if (media.isEmpty() && shouldTryDirectYouTubeFallback()) {
                val youtubeOnlyMedia = filterAvailableYouTubeMedia(tryYouTubeFallback())
                if (youtubeOnlyMedia.isNotEmpty()) {
                    Timber.i("Recovered empty playlist using direct YouTube fallback (%s items)", youtubeOnlyMedia.size)
                    media = youtubeOnlyMedia
                }
            }

            // Split into videos and photos
            var (videos, photos) = media.partition { it.type == AerialMediaType.VIDEO }
            Timber.i("Total media items: ${media.size}, videos ${videos.size}, photos ${photos.size}")

            // Remove duplicates based on filename (with extension!)
            if (config.removeDuplicates) {
                val numVideos = videos.size
                val numPhotos = photos.size
                videos =
                    videos.distinctBy { videos ->
                        when {
                            videos.metadata.approvedSegmentId.isNotBlank() -> videos.metadata.approvedSegmentId
                            videos.source == AerialMediaSource.IMMICH -> videos.uri.toString().lowercase()
                            videos.source == AerialMediaSource.YOUTUBE -> videos.metadata.exif.description?.lowercase()?.takeIf { it.isNotBlank() } ?: videos.uri.toString().lowercase()
                            else -> videos.uri.filename.lowercase()
                        }

                    }
                photos =
                    photos.distinctBy { photo ->
                        when (photo.source) {
                            AerialMediaSource.IMMICH -> photo.uri.toString().lowercase()
                            AerialMediaSource.YOUTUBE ->
                                photo.metadata.exif.description?.lowercase()?.takeIf { it.isNotBlank() }
                                    ?: photo.uri.toString().lowercase()

                            else -> photo.uri.filename.lowercase()
                        }
                    }
                Timber.i("Duplicates removed: videos ${numVideos - videos.size}, photos ${numPhotos - photos.size}")
            }

            // Try to match videos with Apple, Community metadata for location/description
            var (matchedVideos, unmatchedVideos) = addMetadataToManifestVideos(videos, providers)
            Timber.i("FeedManifests Videos: matched ${matchedVideos.size}, unmatched ${unmatchedVideos.size}")

            // Split photos in those with metadata and those without
            val (matchedPhotos, unmatchedPhotos) = photos.partition { it.source == AerialMediaSource.IMMICH }
            Timber.i("Photos with metadata: matched ${matchedPhotos.size}, unmatched ${unmatchedPhotos.size}")

            // Discard unmatched manifest videos
            if (config.ignoreNonManifestVideos) {
                val (youtubeVideos, otherUnmatchedVideos) =
                    unmatchedVideos.partition { video ->
                        video.source == AerialMediaSource.YOUTUBE || video.metadata.approvedSegmentId.isNotBlank()
                    }
                if (otherUnmatchedVideos.isNotEmpty()) {
                    Timber.i("Removing ${otherUnmatchedVideos.size} non-manifest videos")
                }
                if (youtubeVideos.isNotEmpty()) {
                    Timber.i("Preserving ${youtubeVideos.size} YouTube videos while ignoreNonManifestVideos is enabled")
                }
                unmatchedVideos = youtubeVideos
            }

            var filteredMedia = unmatchedVideos + matchedVideos + unmatchedPhotos + matchedPhotos

            if (config.autoTimeOfDay) {
                val currentTimePeriod = TimeOfDayHelper.getCurrentTimePeriod()
                val dayIncludes = config.playlistTimeOfDayDayIncludes
                val nightIncludes = config.playlistTimeOfDayNightIncludes
                val dayIncludesSunrise = dayIncludes.contains("SUNRISE")
                val dayIncludesSunset = dayIncludes.contains("SUNSET")
                val nightIncludesSunrise = nightIncludes.contains("SUNRISE")
                val nightIncludesSunset = nightIncludes.contains("SUNSET")
                Timber.i("Applying auto time-of-day filtering for period: $currentTimePeriod")
                val originalMedia = filteredMedia
                filteredMedia =
                    filteredMedia.filter { media ->
                        if (media.type == AerialMediaType.VIDEO) {
                            when (currentTimePeriod) {
                                TimeOfDay.DAY -> {
                                    media.metadata.timeOfDay == TimeOfDay.DAY ||
                                        (dayIncludesSunrise && media.metadata.timeOfDay == TimeOfDay.SUNRISE) ||
                                        (dayIncludesSunset && media.metadata.timeOfDay == TimeOfDay.SUNSET) ||
                                        media.metadata.timeOfDay == TimeOfDay.UNKNOWN
                                }

                                TimeOfDay.NIGHT -> {
                                    (nightIncludesSunrise && media.metadata.timeOfDay == TimeOfDay.SUNRISE) ||
                                        (nightIncludesSunset && media.metadata.timeOfDay == TimeOfDay.SUNSET) ||
                                        media.metadata.timeOfDay == TimeOfDay.NIGHT ||
                                        media.metadata.timeOfDay == TimeOfDay.UNKNOWN
                                }

                                else -> {
                                    true
                                }
                            }
                        } else {
                            true
                        }
                    }

                val remainingVideos = filteredMedia.count { it.type == AerialMediaType.VIDEO }
                if (remainingVideos == 0) {
                    Timber.w("Auto time-of-day filtering removed all videos; falling back to unfiltered media")
                    filteredMedia = originalMedia
                }
                Timber.i("Media items after time filtering: ${filteredMedia.size}")
            }

            if (config.shuffleVideos) {
                filteredMedia = weightedInterleavedShuffle(filteredMedia)
                val youtubeMixWeight = youtubeMixWeightSafely()
                filteredMedia = applyYouTubeMixWeight(filteredMedia, youtubeMixWeight)
                Timber.i("Shuffling media items with weighted source interleaving (YouTube mix weight %s)", youtubeMixWeight)
            }

            val musicPlaylist =
                tracks
                    .takeIf { it.isNotEmpty() }
                    ?.let { availableTracks ->
                        val orderedTracks = if (config.shuffleMusic) availableTracks.shuffled() else availableTracks
                        MusicPlaylist(
                            tracks = orderedTracks,
                            shuffle = config.shuffleMusic,
                            repeat = config.repeatMusic,
                        )
                    }

            Timber.i("Total media items: ${filteredMedia.size}")

            // Track enabled media sources and media counts
            trackMediaUsage(filteredMedia)

            if (config.playlistCache && cacheRepo != null && !youtubeEnabled) {
                // Cache enabled: save to DB, return windowed playlist that streams from DB
                cacheRepo.cachePlaylist(
                    media = filteredMedia,
                    musicPlaylist = musicPlaylist,
                    settingsHash = settingsHash,
                    shuffleEnabled = config.shuffleVideos,
                )

                val cachedResult = cacheRepo.getCachedPlaylist(filterRemote = filterRemote)
                if (cachedResult != null) {
                    Timber.i("MediaService: Fresh playlist cached and loaded from DB (${filteredMedia.size} items)")
                    return@withContext cachedResult
                }
                Timber.w("MediaService: Failed to read back cached playlist, falling back to in-memory")
            } else {
                Timber.i("MediaService: Cache disabled, using full in-memory playlist (${filteredMedia.size} items)")
            }

            // Cache disabled or cache read-back failed: all items in memory, no DB
            if (filterRemote) {
                val before = filteredMedia.size
                filteredMedia = filteredMedia.filter { it.source !in remoteSources }
                Timber.i("MediaService: WiFi-only filter removed ${before - filteredMedia.size} remote items (in-memory path)")
            }

            updateFetchErrorSummary(filteredMedia, providerErrors)

            MediaFetchResult(
                mediaPlaylist = MediaPlaylist(filteredMedia),
                musicPlaylist = musicPlaylist,
            )
        }

    private fun trackMediaUsage(media: List<AerialMedia>) {
        // Count distinct sources
        val sourceCount = media.map { it.source }.distinct().size

        // Count videos and photos
        val videoCount = media.count { it.type == AerialMediaType.VIDEO }
        val photoCount = media.count { it.type == AerialMediaType.IMAGE }

        val bundle = Bundle()
        bundle.putString("total_videos", generalizeCount(videoCount))
        bundle.putString("total_photos", generalizeCount(photoCount))
        bundle.putString("total_sources", sourceCount.toString())

        FirebaseHelper.analyticsEvent(
            "media_sources_usage",
            bundle,
        )

        Timber.d("Media usage tracked: ${bundle.keySet().joinToString(", ") { "$it=${bundle.getString(it)}" }}")
    }

    private fun generalizeCount(count: Int): String =
        when {
            count == 0 -> "0"

            count < 10 -> "<10"

            count < 100 -> "${(count / 10) * 10}"

            // Round to nearest 10
            count < 1000 -> "${(count / 100) * 100}"

            // Round to nearest 100
            else -> "${(count / 1000) * 1000}" // Round to nearest 1000
        }

    private fun normalizeYouTubeSourceModeIfNeeded() {
        val sourceMode =
            PreferenceManager
                .getDefaultSharedPreferences(context)
                .getString(KEY_SOURCE_MODE, SOURCE_MODE_YOUTUBE)
                ?.trim()
                ?.lowercase()
                ?: SOURCE_MODE_YOUTUBE
        if (sourceMode != SOURCE_MODE_YOUTUBE) {
            return
        }

        // Never force-enable YouTube here: a read-path fetch must not override
        // an explicit user disable. Fresh installs default it on in AerialApp;
        // an empty result falls through to the existing YouTube fallback and
        // loading-retry handling.
        var changed = false
        if (AppleVideoPrefs.enabled) {
            AppleVideoPrefs.enabled = false
            changed = true
        }
        if (AmazonVideoPrefs.enabled) {
            AmazonVideoPrefs.enabled = false
            changed = true
        }
        if (Comm1VideoPrefs.enabled) {
            Comm1VideoPrefs.enabled = false
            changed = true
        }
        if (Comm2VideoPrefs.enabled) {
            Comm2VideoPrefs.enabled = false
            changed = true
        }
        if (changed) {
            Timber.i("Normalized providers for source_mode=youtube (default aerial providers off)")
        }
    }

    private fun shouldTryDirectYouTubeFallback(): Boolean =
        providers.none { it is YouTubeMediaProvider && it.enabled } &&
            isYouTubeEnabledSafely() &&
            !YouTubeThrottling.isYouTubeUnavailable()

    private fun isYouTubeEnabledSafely(): Boolean =
        runCatching { YouTubeVideoPrefs.enabled }.getOrDefault(false)

    private fun youtubeMixWeightSafely(): Int =
        runCatching { YouTubeVideoPrefs.mixWeight.toIntOrNull() }.getOrNull() ?: 1

    private fun updateFetchErrorSummary(
        filteredMedia: List<AerialMedia>,
        providerErrors: List<MediaServiceHelper.ProviderError>,
    ) {
        if (filteredMedia.isEmpty()) {
            val summary =
                providerErrors
                    .takeIf { it.isNotEmpty() }
                    ?.joinToString("; ") { "${it.providerName}: ${it.message}" }
                    ?: YouTubeThrottling.unavailableReason()
                    ?: "No media available from any enabled source."
            lastFetchErrorSummary = summary
            Timber.w("MediaService: Playlist empty (%s)", summary)
            return
        }

        lastFetchErrorSummary = null
        if (providerErrors.isNotEmpty()) {
            val activeSources = filteredMedia.map { it.source }.distinct()
            val errorSummary = providerErrors.joinToString("; ") { "${it.providerName}: ${it.message}" }
            Timber.w(
                "MediaService: Falling back to %d item(s) from %s after provider error(s): %s",
                filteredMedia.size,
                activeSources,
                errorSummary,
            )
        }
    }

    private suspend fun tryYouTubeFallback() =
        runCatching {
            val result = YouTubeMediaProvider(context).fetch()
            (result as? ProviderFetchResult.Success)?.media ?: emptyList()
        }.onFailure { exception ->
            Timber.w(exception, "YouTube fallback fetch failed")
        }.getOrDefault(emptyList())

    companion object {
        private val remoteSources =
            setOf(
                AerialMediaSource.APPLE,
                AerialMediaSource.AMAZON,
                AerialMediaSource.COMM1,
                AerialMediaSource.COMM2,
                AerialMediaSource.CUSTOM,
                AerialMediaSource.RTSP,
                AerialMediaSource.HLS,
                AerialMediaSource.IMMICH,
                AerialMediaSource.NCMEMORIES,
                AerialMediaSource.YOUTUBE,
            )

        private const val KEY_SOURCE_MODE = "source_mode"
        private const val SOURCE_MODE_YOUTUBE = "youtube"
    }
}
