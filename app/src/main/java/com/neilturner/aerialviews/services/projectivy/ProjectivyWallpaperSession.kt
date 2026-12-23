package com.neilturner.aerialviews.services.projectivy

import android.content.Context
import android.net.Uri
import android.os.Build
import android.util.Log
import androidx.preference.PreferenceManager
import com.neilturner.aerialviews.R
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.AerialMediaType
import com.neilturner.aerialviews.models.prefs.ProjectivyAmazonPrefs
import com.neilturner.aerialviews.models.prefs.ProjectivyApplePrefs
import com.neilturner.aerialviews.models.prefs.ProjectivyComm1Prefs
import com.neilturner.aerialviews.models.prefs.ProjectivyComm2Prefs
import com.neilturner.aerialviews.models.prefs.ProjectivyLocalMediaPrefs
import com.neilturner.aerialviews.models.prefs.ProjectivyPrefs
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.models.videos.AerialExifMetadata
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.models.videos.AerialMediaMetadata
import com.neilturner.aerialviews.providers.AmazonMediaProvider
import com.neilturner.aerialviews.providers.AppleMediaProvider
import com.neilturner.aerialviews.providers.Comm1MediaProvider
import com.neilturner.aerialviews.providers.Comm2MediaProvider
import com.neilturner.aerialviews.providers.LocalMediaProvider
import com.neilturner.aerialviews.providers.MediaProvider
import com.neilturner.aerialviews.providers.ProviderFetchResult
import com.neilturner.aerialviews.providers.curated.CuratedQueuePlanner
import com.neilturner.aerialviews.providers.curated.CuratedRepository
import com.neilturner.aerialviews.providers.youtube.YouTubeFeature
import com.neilturner.aerialviews.providers.youtube.YouTubeMediaProvider
import com.neilturner.aerialviews.providers.youtube.YouTubeSourceRepository
import com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
import com.neilturner.aerialviews.utils.DeliverySurface
import com.neilturner.aerialviews.utils.DiagnosticField
import com.neilturner.aerialviews.utils.DiagnosticValue
import com.neilturner.aerialviews.utils.PlaybackIssue
import com.neilturner.aerialviews.utils.YouTubeDiagnosticStage
import com.neilturner.aerialviews.utils.reportYouTubeFailure
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.supervisorScope
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeoutOrNull
import timber.log.Timber
import tv.projectivy.plugin.wallpaperprovider.api.Event
import tv.projectivy.plugin.wallpaperprovider.api.Wallpaper
import tv.projectivy.plugin.wallpaperprovider.api.WallpaperDisplayMode
import tv.projectivy.plugin.wallpaperprovider.api.WallpaperType
import java.net.SocketTimeoutException

internal enum class WallpaperReason : DiagnosticValue {
    EMPTY_ELIGIBLE_POOL,
    NO_PLAYABLE_CANDIDATE,
    MANIFEST_UNAVAILABLE,
    EXPIRED_MANIFEST_UNAVAILABLE,
    MANIFEST_GENERATION_FAILED,
    URI_GRANT_FAILED,
}

internal enum class WallpaperFallback : DiagnosticValue {
    NEXT_CANDIDATE,
    REPEATED_THEN_FALLBACK,
    CANDIDATES_EXHAUSTED,
    REPEATED_AND_EXHAUSTED,
    DIRECT_STREAM,
}

/**
 * Process-wide Projectivy wallpaper session holding the candidate pool, prepared
 * batch, novelty history, and background prewarm scope across [WallpaperProviderService]
 * bind/unbind cycles (e.g. returning from Android Dream screensaver).
 *
 * Holds only `appContext` (`applicationContext`) and never retains a [WallpaperProviderService]
 * instance, so destroyed service instances can be garbage-collected immediately.
 */
internal class ProjectivyWallpaperSession private constructor(
    private val appContext: Context,
) {
    private val appleProvider by lazy { AppleMediaProvider(appContext, ProjectivyApplePrefs) }
    private val amazonProvider by lazy { AmazonMediaProvider(appContext, ProjectivyAmazonPrefs) }
    private val comm1Provider by lazy { Comm1MediaProvider(appContext, ProjectivyComm1Prefs) }
    private val comm2Provider by lazy { Comm2MediaProvider(appContext, ProjectivyComm2Prefs) }
    private val localProvider by lazy { LocalMediaProvider(appContext, ProjectivyLocalMediaPrefs) }
    private val youtubeProvider by lazy { YouTubeMediaProvider(appContext) }

    @Volatile
    private var cachedCandidateMedia: List<AerialMedia> = emptyList()

    @Volatile
    private var cachedCandidateMediaAt: Long = 0L

    @Volatile
    private var cachedWallpaperConfigSignature: String = ""

    @Volatile
    private var lastServedMedia: AerialMedia? = null

    @Volatile
    private var lastServedWallpapers: List<Wallpaper> = emptyList()

    @Volatile
    private var lastServedAtMs: Long = 0L

    @Volatile
    private var nextPreparedEntry: PreparedWallpaperEntry<AerialMedia, Wallpaper>? = null

    @Volatile
    private var inFlightPrepareJob: Deferred<PreparedWallpaperEntry<AerialMedia, Wallpaper>?>? = null

    @Volatile
    private var prewarmJob: Job? = null

    @Volatile
    private var historyInitialized: Boolean = false

    private val wallpaperCacheLock = Any()
    private val serveMutex = Mutex()
    private val prepareMutex = Mutex()
    private val candidatePoolMutex = Mutex()
    private val prewarmMutex = Mutex()
    private val serveHistoryLock = Any()
    private val servedWallpaperKeys = ArrayDeque<String>()
    private val servedVideoIds = ArrayDeque<String>()
    private val servedCreators = ArrayDeque<String>()
    private val servedPrimaryThemes = ArrayDeque<String>()
    private var serveRotationCursor: Int = 0
    private val sessionScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var lastRecordedYouTubeKey: String = ""
    private var lastRecordedYouTubePlaybackAtMs: Long = 0L

    fun ensureInitialized() {
        if (!YouTubeFeature.isInitialized()) {
            YouTubeFeature.initialize(appContext)
        }
        val prefs = PreferenceManager.getDefaultSharedPreferences(appContext)
        val storedVersion = prefs.getInt(KEY_PROJECTIVY_SERVED_WALLPAPER_HISTORY_VERSION, 0)
        val versionMismatch = storedVersion != PROJECTIVY_SERVED_WALLPAPER_HISTORY_VERSION
        if (!historyInitialized || versionMismatch) {
            loadServedWallpaperHistory()
            historyInitialized = true
        }

        val nowMs = System.currentTimeMillis()
        val needsPrepare =
            synchronized(wallpaperCacheLock) {
                if (versionMismatch) {
                    resetWallpaperCacheLocked(currentWallpaperConfigSignature())
                } else if (cachedWallpaperConfigSignature.isBlank()) {
                    cachedWallpaperConfigSignature = currentWallpaperConfigSignature()
                } else {
                    invalidateWallpaperCacheIfConfigChangedLocked()
                }
                val candidate = nextPreparedEntry
                candidate == null || !candidate.isValid(cachedWallpaperConfigSignature, nowMs) || isMediaSuppressed(candidate.media)
            }
        if (needsPrepare) {
            schedulePrepareNextAsync(refreshStalePool = isCandidatePoolStale())
        }
    }

    fun getWallpapers(event: Event?): List<Wallpaper> {
        ensureInitialized()
        Log.i(
            LOG_TAG,
            "getWallpapers event=${event?.javaClass?.simpleName ?: "null"} idleEvent=${(event as? Event.LauncherIdleModeChanged)?.isIdle}",
        )
        return when (event) {
            null -> wallpaperResponseForEvent("null")
            is Event.TimeElapsed -> wallpaperResponseForEvent("TimeElapsed")
            is Event.LauncherIdleModeChanged -> wallpaperResponseForEvent("LauncherIdleModeChanged(isIdle=${event.isIdle})")
            else -> emptyList() // Returning an empty list won't change the currently displayed wallpaper
        }
    }

    private fun wallpaperResponseForEvent(eventLabel: String): List<Wallpaper> =
        runBlocking {
            serveMutex.withLock {
                val now = System.currentTimeMillis()
                synchronized(wallpaperCacheLock) {
                    invalidateWallpaperCacheIfConfigChangedLocked()
                    val recentWallpapers = lastServedWallpapers
                    val coalesceWindowMs = duplicateCoalesceMsOverrideForTest ?: DUPLICATE_EVENT_COALESCE_MS
                    if (recentWallpapers.isNotEmpty() && coalesceWindowMs > 0L && now - lastServedAtMs in 0 until coalesceWindowMs) {
                        Timber.i("Coalescing duplicate Projectivy request for %s", eventLabel)
                        return@runBlocking recentWallpapers
                    }
                }

                takeValidPreparedEntryLocked(System.currentTimeMillis())?.let { prepared ->
                    val served = commitServedPreparedEntry(prepared, eventLabel = eventLabel, sourceTag = "prepared-cache")
                    schedulePrepareNextAsync(refreshStalePool = isCandidatePoolStale())
                    return@runBlocking served
                }

                val pendingPrepare =
                    synchronized(wallpaperCacheLock) {
                        invalidateWallpaperCacheIfConfigChangedLocked()
                        inFlightPrepareJob
                    }
                if (pendingPrepare != null) {
                    runCatching { pendingPrepare.await() }
                        .onFailure { error ->
                            if (error is CancellationException) throw error
                            Timber.w(error, "In-flight Projectivy preparation failed for %s", eventLabel)
                        }
                    takeValidPreparedEntryLocked(System.currentTimeMillis())?.let { prepared ->
                        val served = commitServedPreparedEntry(prepared, eventLabel = eventLabel, sourceTag = "in-flight")
                        schedulePrepareNextAsync(refreshStalePool = isCandidatePoolStale())
                        return@runBlocking served
                    }
                }

                var unavailable = WallpaperReason.NO_PLAYABLE_CANDIDATE
                val resolvedEntry =
                    prepareMutex.withLock {
                        buildPreparedWallpaperEntry(allowBlockingPoolBuild = true, refreshStalePool = false) { unavailable = it }
                    }
                if (resolvedEntry == null) {
                    if (selectedProviderKeys().isNotEmpty()) {
                        PlaybackIssue.PROJECTIVY_NO_WALLPAPER.report(DiagnosticField.REASON to unavailable)
                    }
                    Log.w(LOG_TAG, "No playable Projectivy candidate resolved for $eventLabel")
                    schedulePrepareNextAsync(refreshStalePool = true)
                    return@runBlocking emptyList()
                }

                val served = commitServedPreparedEntry(resolvedEntry, eventLabel = eventLabel, sourceTag = "on-demand")
                schedulePrepareNextAsync(refreshStalePool = isCandidatePoolStale())
                served.also { prepared ->
                    Log.i(LOG_TAG, "returning wallpapers=${prepared.size} for $eventLabel")
                }
            }
        }

    private fun commitServedPreparedEntry(
        entry: PreparedWallpaperEntry<AerialMedia, Wallpaper>,
        eventLabel: String,
        sourceTag: String,
    ): List<Wallpaper> {
        commitRotationCursorIfChanged(entry.nextRotationCursor)
        val activeItems =
            entry.allItems().filterIndexed { index, (media, _) ->
                index == 0 || !isMediaSuppressed(media)
            }
        val firstMedia = activeItems.first().first
        val firstWallpaper = activeItems.first().second
        Log.i(
            LOG_TAG,
            "Projectivy serving batch=${activeItems.size} ($sourceTag) for $eventLabel key=${mediaHistoryKey(
                firstMedia,
            )} videoId=${firstMedia.metadata.exif.description.orEmpty()} uri=${firstWallpaper.uri}",
        )
        recordServedBatchSelection(activeItems)
        return activeItems.map { it.second }
    }

    private fun isMediaSuppressed(media: AerialMedia): Boolean =
        media.source == AerialMediaSource.YOUTUBE &&
            (
                YouTubeThrottling.isVideoSuppressed(media.uri.toString()) ||
                    YouTubeThrottling.isVideoSuppressed(
                        media.metadata.exif.description
                            .orEmpty(),
                    )
            )

    private fun takeValidPreparedEntryLocked(nowMs: Long): PreparedWallpaperEntry<AerialMedia, Wallpaper>? =
        synchronized(wallpaperCacheLock) {
            invalidateWallpaperCacheIfConfigChangedLocked()
            val candidate = nextPreparedEntry ?: return@synchronized null
            nextPreparedEntry = null
            if (!candidate.isValid(cachedWallpaperConfigSignature, nowMs) || isMediaSuppressed(candidate.media)) {
                return@synchronized null
            }
            candidate
        }

    private fun isCandidatePoolStale(): Boolean {
        val (candidates, cachedAt) =
            synchronized(wallpaperCacheLock) {
                invalidateWallpaperCacheIfConfigChangedLocked()
                cachedCandidateMedia to cachedCandidateMediaAt
            }
        val (recentKeySet, _) = snapshotServeHistory()
        val hasUnseenInPool = candidates.any { candidate -> mediaHistoryKey(candidate) !in recentKeySet }
        return ProjectivyPreparedWallpaperCache.assessCandidatePool(
            candidates = candidates,
            cachedAtMs = cachedAt,
            nowMs = System.currentTimeMillis(),
            ttlMs = CANDIDATE_POOL_TTL_MS,
            hasUnseenInPool = hasUnseenInPool,
        ) != CandidatePoolFreshness.FRESH
    }

    private fun schedulePrepareNextAsync(refreshStalePool: Boolean) {
        synchronized(wallpaperCacheLock) {
            invalidateWallpaperCacheIfConfigChangedLocked()
            val currentInFlight = inFlightPrepareJob
            if (currentInFlight != null && currentInFlight.isActive) {
                return
            }
            lateinit var deferred: Deferred<PreparedWallpaperEntry<AerialMedia, Wallpaper>?>
            deferred =
                sessionScope.async {
                    try {
                        val prepared =
                            prepareMutex.withLock {
                                buildPreparedWallpaperEntry(
                                    allowBlockingPoolBuild = true,
                                    refreshStalePool = refreshStalePool,
                                )
                            }
                        if (prepared != null) {
                            val stored =
                                synchronized(wallpaperCacheLock) {
                                    invalidateWallpaperCacheIfConfigChangedLocked()
                                    if (inFlightPrepareJob === deferred) {
                                        inFlightPrepareJob = null
                                    }
                                    if (prepared.configSignature == cachedWallpaperConfigSignature) {
                                        nextPreparedEntry = prepared
                                        true
                                    } else {
                                        false
                                    }
                                }
                            if (stored) {
                                schedulePrewarmUpcoming(prepared.upcomingCandidates)
                            }
                        }
                        prepared
                    } finally {
                        synchronized(wallpaperCacheLock) {
                            if (inFlightPrepareJob === deferred) {
                                inFlightPrepareJob = null
                            }
                        }
                    }
                }
            inFlightPrepareJob = deferred
        }
    }

    private suspend fun buildPreparedWallpaperEntry(
        allowBlockingPoolBuild: Boolean,
        refreshStalePool: Boolean,
        onUnavailable: (WallpaperReason) -> Unit = {},
    ): PreparedWallpaperEntry<AerialMedia, Wallpaper>? {
        val targetSignature =
            synchronized(wallpaperCacheLock) {
                invalidateWallpaperCacheIfConfigChangedLocked()
                cachedWallpaperConfigSignature
            }
        val candidates =
            loadOrBuildCandidateMedia(
                allowBlockingBuild = allowBlockingPoolBuild,
                refreshIfStale = refreshStalePool,
            )
        if (candidates.isEmpty()) {
            onUnavailable(WallpaperReason.EMPTY_ELIGIBLE_POOL)
            return null
        }

        val (noveltyOrdered, nextRotationCursor) = prioritizeMediaForNoveltyWithCursor(candidates)
        val diversified = diversifyYouTubeCandidates(noveltyOrdered)
        val youtubeWeight = youtubeMixWeightSafely()
        val leadingYouTubeCount =
            ProjectivyWallpaperPlanner.remainingYouTubeBeforeNonYouTube(
                recentHistoryKeysInOrder = snapshotServeHistoryKeysInOrder(),
                youtubeWeight = youtubeWeight,
            )
        val ordered =
            ProjectivyWallpaperPlanner.mixWithYouTubeWeight(
                candidates = diversified,
                sourceSelector = { media -> media.source },
                isYouTube = { media -> media.source == AerialMediaSource.YOUTUBE },
                isCuratedYouTube = { media ->
                    media.source == AerialMediaSource.YOUTUBE && media.metadata.approvedSegmentId.isNotBlank()
                },
                youtubeWeight = youtubeWeight,
                shuffle = ProjectivyPrefs.shuffleVideos,
                leadingYouTubeCount = leadingYouTubeCount,
            )
        val (selectedIndex, selectedMedia) = resolveFirstPlayableCandidate(ordered) ?: return null
        val wallpaper = toProjectivyWallpaper(selectedMedia)
        val remainingAfterPrimary = ordered.drop(selectedIndex + 1)
        val (extraMedia, scannedExtras) =
            resolveAdditionalCachedBatchCandidates(
                remainingCandidates = remainingAfterPrimary,
                primaryMedia = selectedMedia,
            )
        val additionalItems = extraMedia.map { extra -> extra to toProjectivyWallpaper(extra) }
        val containsYouTubeVideo =
            (selectedMedia.source == AerialMediaSource.YOUTUBE && selectedMedia.type == AerialMediaType.VIDEO) ||
                extraMedia.any { it.source == AerialMediaSource.YOUTUBE && it.type == AerialMediaType.VIDEO }
        return PreparedWallpaperEntry(
            media = selectedMedia,
            wallpaper = wallpaper,
            upcomingCandidates = remainingAfterPrimary.drop(scannedExtras),
            nextRotationCursor = nextRotationCursor,
            configSignature = targetSignature,
            preparedAtMs = System.currentTimeMillis(),
            maxAgeMs = ProjectivyPreparedWallpaperCache.maxAgeMsFor(containsYouTubeVideo),
            additionalItems = additionalItems,
        )
    }

    private suspend fun loadOrBuildCandidateMedia(
        allowBlockingBuild: Boolean,
        refreshIfStale: Boolean,
    ): List<AerialMedia> {
        val (candidates, cachedAt) =
            synchronized(wallpaperCacheLock) {
                invalidateWallpaperCacheIfConfigChangedLocked()
                cachedCandidateMedia to cachedCandidateMediaAt
            }
        val (recentKeySet, _) = snapshotServeHistory()
        val hasUnseenInPool = candidates.any { candidate -> mediaHistoryKey(candidate) !in recentKeySet }
        val freshness =
            ProjectivyPreparedWallpaperCache.assessCandidatePool(
                candidates = candidates,
                cachedAtMs = cachedAt,
                nowMs = System.currentTimeMillis(),
                ttlMs = CANDIDATE_POOL_TTL_MS,
                hasUnseenInPool = hasUnseenInPool,
            )
        return when (freshness) {
            CandidatePoolFreshness.FRESH -> candidates
            CandidatePoolFreshness.STALE_USABLE -> if (refreshIfStale) buildCandidateMediaPool(forceRefresh = true) else candidates
            CandidatePoolFreshness.EMPTY -> if (allowBlockingBuild) buildCandidateMediaPool(forceRefresh = true) else emptyList()
        }
    }

    private fun toProjectivyWallpaper(media: AerialMedia): Wallpaper {
        val wallpaperType =
            when (media.type) {
                AerialMediaType.VIDEO -> WallpaperType.VIDEO
                AerialMediaType.IMAGE -> WallpaperType.IMAGE
            }
        return Wallpaper(
            wallpaperUri(media),
            wallpaperType,
            WallpaperDisplayMode.CROP,
            title = media.metadata.shortDescription,
        )
    }

    private fun snapshotServeHistory(): Pair<Map<String, Int>, Map<String, Int>> =
        synchronized(serveHistoryLock) {
            val keyOrder = servedWallpaperKeys.withIndex().associate { indexed -> indexed.value to indexed.index }
            val videoOrder = servedVideoIds.withIndex().associate { indexed -> indexed.value to indexed.index }
            keyOrder to videoOrder
        }

    private fun snapshotServeHistoryKeysInOrder(): List<String> = synchronized(serveHistoryLock) { servedWallpaperKeys.toList() }

    private data class DiversityHistory(
        val seenKeys: Set<String>,
        val seenVideos: Set<String>,
        val lastVideoId: String?,
        val recentCreators: List<String>,
        val recentThemes: List<String>,
    )

    private fun diversifyYouTubeCandidates(candidates: List<AerialMedia>): List<AerialMedia> {
        if (candidates.size <= 1) {
            return candidates
        }
        val youtubeItems = candidates.filter { it.source == AerialMediaSource.YOUTUBE }
        if (youtubeItems.size <= 1) {
            return candidates
        }
        val history =
            synchronized(serveHistoryLock) {
                DiversityHistory(
                    seenKeys = servedWallpaperKeys.toSet(),
                    seenVideos = servedVideoIds.toSet(),
                    lastVideoId = servedVideoIds.lastOrNull(),
                    recentCreators = servedCreators.toList(),
                    recentThemes = servedPrimaryThemes.toList(),
                )
            }

        val diversifiedYt =
            ArrayDeque(
                ProjectivyWallpaperPlanner.applyRecentDiversity(
                    candidates = youtubeItems,
                    isSeen = { media ->
                        mediaHistoryKey(media) in history.seenKeys ||
                            (mediaVideoId(media)?.let { it in history.seenVideos } == true)
                    },
                    videoIdSelector = ::mediaVideoId,
                    creatorSelector = ::mediaCreatorKey,
                    primaryThemeSelector = ::mediaPrimaryTheme,
                    lastServedVideoId = history.lastVideoId,
                    recentCreators = history.recentCreators,
                    recentPrimaryThemes = history.recentThemes,
                ),
            )
        return candidates.map { item ->
            if (item.source == AerialMediaSource.YOUTUBE) {
                diversifiedYt.removeFirst()
            } else {
                item
            }
        }
    }

    private fun prioritizeMediaForNoveltyWithCursor(candidates: List<AerialMedia>): Pair<List<AerialMedia>, Int?> {
        if (candidates.size <= 1) {
            return candidates to null
        }
        val (keyOrder, videoOrder) = snapshotServeHistory()
        val currentCursor = synchronized(serveHistoryLock) { serveRotationCursor }
        val (ordered, nextCursor) =
            ProjectivyWallpaperPlanner.prioritizeCandidates(
                candidates = candidates,
                historyKeySelector = ::mediaHistoryKey,
                videoIdSelector = ::mediaVideoId,
                recentHistoryOrder = keyOrder,
                recentVideoOrder = videoOrder,
                rotationCursor = currentCursor,
            )
        return ordered to nextCursor.takeIf { it != currentCursor }
    }

    private fun commitRotationCursorIfChanged(nextCursor: Int?) {
        if (nextCursor == null) {
            return
        }
        synchronized(serveHistoryLock) {
            if (serveRotationCursor != nextCursor) {
                serveRotationCursor = nextCursor
                persistServeRotationCursorLocked()
            }
        }
    }

    private fun prioritizeMediaForNovelty(
        candidates: List<AerialMedia>,
        advanceCursor: Boolean = false,
    ): List<AerialMedia> {
        val (ordered, nextCursor) = prioritizeMediaForNoveltyWithCursor(candidates)
        if (advanceCursor) {
            commitRotationCursorIfChanged(nextCursor)
        }
        return ordered
    }

    private fun recordServedBatchSelection(servedItems: List<Pair<AerialMedia, Wallpaper>>) {
        val (firstMedia, firstWallpaper) = servedItems.first()
        val firstKey = mediaHistoryKey(firstMedia).ifBlank { wallpaperHistoryKey(firstWallpaper.uri) }
        val firstVideoId = mediaVideoId(firstMedia) ?: ProjectivyWallpaperPlanner.extractYouTubeVideoId(firstWallpaper.uri)
        val firstSegmentId = firstMedia.metadata.approvedSegmentId.trim()

        synchronized(wallpaperCacheLock) {
            lastServedMedia = firstMedia
            lastServedWallpapers = servedItems.map { it.second }
            lastServedAtMs = System.currentTimeMillis()
        }

        synchronized(serveHistoryLock) {
            var updatedHistory = false
            for ((media, wallpaper) in servedItems) {
                val key = mediaHistoryKey(media).ifBlank { wallpaperHistoryKey(wallpaper.uri) }
                if (key.isBlank()) continue
                updatedHistory = true
                val videoId = mediaVideoId(media) ?: ProjectivyWallpaperPlanner.extractYouTubeVideoId(wallpaper.uri)
                val creatorKey = mediaCreatorKey(media)
                val primaryTheme = mediaPrimaryTheme(media)

                servedWallpaperKeys.remove(key)
                servedWallpaperKeys.addLast(key)
                while (servedWallpaperKeys.size > MAX_SERVED_WALLPAPER_HISTORY) {
                    servedWallpaperKeys.removeFirst()
                }
                if (!videoId.isNullOrBlank()) {
                    servedVideoIds.remove(videoId)
                    servedVideoIds.addLast(videoId)
                    while (servedVideoIds.size > MAX_SERVED_WALLPAPER_HISTORY) {
                        servedVideoIds.removeFirst()
                    }
                }
                if (creatorKey.isNotEmpty()) {
                    servedCreators.remove(creatorKey)
                    servedCreators.addLast(creatorKey)
                    while (servedCreators.size > MAX_SERVED_CREATOR_HISTORY) {
                        servedCreators.removeFirst()
                    }
                }
                if (primaryTheme.isNotEmpty()) {
                    servedPrimaryThemes.addLast(primaryTheme)
                    while (servedPrimaryThemes.size > MAX_SERVED_THEME_HISTORY) {
                        servedPrimaryThemes.removeFirst()
                    }
                }
            }
            if (updatedHistory) {
                persistServedWallpaperHistoryLocked()
            }
        }

        val isYouTubeVideo =
            firstMedia.source == AerialMediaSource.YOUTUBE &&
                firstMedia.type == AerialMediaType.VIDEO
        PreferenceManager
            .getDefaultSharedPreferences(appContext)
            .edit()
            .putBoolean(ProjectivyYouTubeRotationWorker.KEY_LAST_SERVED_IS_YOUTUBE, isYouTubeVideo)
            .apply()
        if (isYouTubeVideo) {
            val delayMs =
                ProjectivyWallpaperPlanner.resolveYouTubeRotationDelayMs(
                    approvedSegmentId = firstMedia.metadata.approvedSegmentId,
                    approvedStartMs = firstMedia.metadata.approvedStartMs,
                    approvedEndMs = firstMedia.metadata.approvedEndMs,
                    playbackMaxMinutes = YouTubeVideoPrefs.playbackMaxMinutes,
                )
            ProjectivyYouTubeRotationWorker.schedule(appContext, delayMs)
        } else {
            ProjectivyYouTubeRotationWorker.cancel(appContext)
        }

        val trackVideoId = firstVideoId ?: if (firstKey.startsWith("yt:")) firstKey.removePrefix("yt:") else null
        if (!trackVideoId.isNullOrBlank()) {
            maybeRecordYouTubePlayback(trackVideoId)
        }
        if (firstSegmentId.isNotBlank()) {
            sessionScope.launch {
                runCatching {
                    CuratedRepository
                        .get(appContext)
                        .recordExternalPlay(firstSegmentId)
                }.onFailure { exception ->
                    Timber.w(exception, "Failed to record external play history for segment=%s", firstSegmentId)
                }
            }
        }
    }

    private fun maybeRecordYouTubePlayback(videoId: String) {
        val normalizedId = videoId.trim()
        if (normalizedId.isBlank()) {
            return
        }

        val shouldRecord =
            synchronized(serveHistoryLock) {
                val now = System.currentTimeMillis()
                val duplicateKey = normalizedId == lastRecordedYouTubeKey
                val withinCooldown = now - lastRecordedYouTubePlaybackAtMs < PLAYBACK_RECORD_COOLDOWN_MS
                if (duplicateKey && withinCooldown) {
                    false
                } else {
                    lastRecordedYouTubeKey = normalizedId
                    lastRecordedYouTubePlaybackAtMs = now
                    true
                }
            }
        if (!shouldRecord) {
            return
        }

        sessionScope.launch {
            runCatching {
                YouTubeFeature.repository(appContext).markAsPlayed(normalizedId)
            }.onFailure { exception ->
                Timber.w(exception, "Failed to record Projectivy playback for YouTube videoId=%s", normalizedId)
            }
        }
    }

    private fun loadServedWallpaperHistory() {
        val prefs = PreferenceManager.getDefaultSharedPreferences(appContext)
        val storedVersion = prefs.getInt(KEY_PROJECTIVY_SERVED_WALLPAPER_HISTORY_VERSION, 0)
        if (storedVersion != PROJECTIVY_SERVED_WALLPAPER_HISTORY_VERSION) {
            synchronized(serveHistoryLock) {
                servedWallpaperKeys.clear()
                servedVideoIds.clear()
                servedCreators.clear()
                servedPrimaryThemes.clear()
                serveRotationCursor = 0
                lastRecordedYouTubeKey = ""
                persistServedWallpaperHistoryLocked()
            }
            return
        }

        val loadedKeys =
            prefs
                .getString(KEY_PROJECTIVY_SERVED_WALLPAPER_HISTORY, "")
                .orEmpty()
                .split(SERVED_WALLPAPER_SEPARATOR)
                .map(String::trim)
                .filter(String::isNotBlank)
                .takeLast(MAX_SERVED_WALLPAPER_HISTORY)
        val loadedVideos =
            prefs
                .getString(KEY_PROJECTIVY_SERVED_VIDEO_HISTORY, "")
                .orEmpty()
                .split(SERVED_WALLPAPER_SEPARATOR)
                .map(String::trim)
                .filter(String::isNotBlank)
                .takeLast(MAX_SERVED_WALLPAPER_HISTORY)
        val loadedCreators =
            prefs
                .getString(KEY_PROJECTIVY_SERVED_CREATOR_HISTORY, "")
                .orEmpty()
                .split(SERVED_WALLPAPER_SEPARATOR)
                .map { it.trim().lowercase() }
                .filter(String::isNotBlank)
                .takeLast(MAX_SERVED_CREATOR_HISTORY)
        val loadedThemes =
            prefs
                .getString(KEY_PROJECTIVY_SERVED_THEME_HISTORY, "")
                .orEmpty()
                .split(SERVED_WALLPAPER_SEPARATOR)
                .map { it.trim().uppercase() }
                .filter(String::isNotBlank)
                .takeLast(MAX_SERVED_THEME_HISTORY)
        val loadedCursor = prefs.getInt(KEY_PROJECTIVY_SERVED_ROTATION_CURSOR, 0).coerceAtLeast(0)
        synchronized(serveHistoryLock) {
            servedWallpaperKeys.clear()
            loadedKeys.forEach(servedWallpaperKeys::addLast)
            servedVideoIds.clear()
            loadedVideos.forEach(servedVideoIds::addLast)
            servedCreators.clear()
            loadedCreators.forEach(servedCreators::addLast)
            servedPrimaryThemes.clear()
            loadedThemes.forEach(servedPrimaryThemes::addLast)
            lastRecordedYouTubeKey = loadedVideos.lastOrNull().orEmpty()
            serveRotationCursor = loadedCursor
        }
    }

    private fun persistServedWallpaperHistoryLocked() {
        PreferenceManager
            .getDefaultSharedPreferences(appContext)
            .edit()
            .putInt(
                KEY_PROJECTIVY_SERVED_WALLPAPER_HISTORY_VERSION,
                PROJECTIVY_SERVED_WALLPAPER_HISTORY_VERSION,
            ).putString(
                KEY_PROJECTIVY_SERVED_WALLPAPER_HISTORY,
                servedWallpaperKeys.joinToString(SERVED_WALLPAPER_SEPARATOR),
            ).putString(
                KEY_PROJECTIVY_SERVED_VIDEO_HISTORY,
                servedVideoIds.joinToString(SERVED_WALLPAPER_SEPARATOR),
            ).putString(
                KEY_PROJECTIVY_SERVED_CREATOR_HISTORY,
                servedCreators.joinToString(SERVED_WALLPAPER_SEPARATOR),
            ).putString(
                KEY_PROJECTIVY_SERVED_THEME_HISTORY,
                servedPrimaryThemes.joinToString(SERVED_WALLPAPER_SEPARATOR),
            ).putInt(
                KEY_PROJECTIVY_SERVED_ROTATION_CURSOR,
                serveRotationCursor,
            ).apply()
    }

    private fun persistServeRotationCursorLocked() {
        PreferenceManager
            .getDefaultSharedPreferences(appContext)
            .edit()
            .putInt(KEY_PROJECTIVY_SERVED_ROTATION_CURSOR, serveRotationCursor)
            .apply()
    }

    private fun wallpaperHistoryKey(uri: String): String = ProjectivyWallpaperPlanner.historyKeyForUri(uri)

    private fun mediaVideoId(media: AerialMedia): String? {
        if (media.source != AerialMediaSource.YOUTUBE) {
            return null
        }
        return media.metadata.exif.description
            ?.trim()
            ?.takeIf(String::isNotBlank)
            ?: ProjectivyWallpaperPlanner.extractYouTubeVideoId(media.uri.toString())
    }

    private fun mediaCreatorKey(media: AerialMedia): String {
        if (media.source != AerialMediaSource.YOUTUBE) {
            return ""
        }
        return CuratedQueuePlanner.normalizeCreatorKey(media.metadata.albumName)
    }

    private fun mediaPrimaryTheme(media: AerialMedia): String {
        if (media.source != AerialMediaSource.YOUTUBE) {
            return ""
        }
        return CuratedQueuePlanner.primaryThemeOf(media.metadata.approvedThemes)
    }

    private fun mediaHistoryKey(media: AerialMedia): String =
        ProjectivyWallpaperPlanner.historyKeyForMedia(
            rawUri = media.uri.toString(),
            approvedSegmentId = media.metadata.approvedSegmentId,
            youtubeVideoId = mediaVideoId(media),
        )

    private fun getEnabledProviders(): List<MediaProvider> {
        val selectedProviders = selectedProviderKeys()

        if (selectedProviders.contains(PROJECTIVY_PROVIDER_YOUTUBE)) {
            if (!YouTubeVideoPrefs.enabled) {
                YouTubeVideoPrefs.enabled = true
                Timber.i("Re-enabled YouTube provider for Projectivy wallpaper mode")
            }
            if (!YouTubeFeature.isInitialized()) {
                YouTubeFeature.initialize(appContext)
            }
        }

        Log.i(LOG_TAG, "Projectivy selected sources: $selectedProviders")
        Log.i(LOG_TAG, "YouTube enabled: ${YouTubeVideoPrefs.enabled}")

        val providers =
            mutableListOf<MediaProvider>().apply {
                if (selectedProviders.contains(PROJECTIVY_PROVIDER_APPLE)) {
                    add(appleProvider)
                }
                if (selectedProviders.contains(PROJECTIVY_PROVIDER_AMAZON)) {
                    add(amazonProvider)
                }
                if (selectedProviders.contains(PROJECTIVY_PROVIDER_COMM1)) {
                    add(comm1Provider)
                }
                if (selectedProviders.contains(PROJECTIVY_PROVIDER_COMM2)) {
                    add(comm2Provider)
                }
                if (selectedProviders.contains(PROJECTIVY_PROVIDER_LOCAL)) {
                    add(localProvider)
                }
                if (selectedProviders.contains(PROJECTIVY_PROVIDER_YOUTUBE)) {
                    add(youtubeProvider)
                }
            }

        return if (providers.isEmpty()) {
            Timber.w("No providers selected for Projectivy, falling back to YouTube provider")
            listOf(youtubeProvider)
        } else {
            providers
        }
    }

    private fun selectedProviderKeys(): Set<String> {
        val sharedPrefs = PreferenceManager.getDefaultSharedPreferences(appContext)
        val defaults = appContext.resources.getStringArray(R.array.projectivy_shared_providers_default).toSet()
        return sharedPrefs
            .getStringSet("projectivy_shared_providers", defaults)
            .orEmpty()
            .map { provider -> provider.trim().lowercase() }
            .filter { provider -> provider.isNotBlank() }
            .toSet()
    }

    private fun currentWallpaperConfigSignature(): String =
        buildString {
            append(selectedProviderKeys().toList().sorted().joinToString(","))
            append("|yt=")
            append(YouTubeVideoPrefs.enabled)
            append("|ytApprovedOnly=")
            append(YouTubeVideoPrefs.approvedOnly)
            append("|ytQuality=")
            append(YouTubeVideoPrefs.quality)
            append("|ytHdrMode=")
            append(YouTubeVideoPrefs.hdrMode)
            append("|ytMix=")
            append(YouTubeVideoPrefs.mixWeight)
            append("|ytPlaybackMode=")
            append(YouTubeVideoPrefs.playbackLengthMode)
            append("|ytPlaybackMaxMinutes=")
            append(YouTubeVideoPrefs.playbackMaxMinutes)
            append("|ytThemes=")
            append(YouTubeVideoPrefs.approvedThemes.sorted().joinToString(","))
            append("|shuffle=")
            append(ProjectivyPrefs.shuffleVideos)
            append("|appleQuality=")
            append(ProjectivyApplePrefs.quality)
            append("|appleScene=")
            append(ProjectivyApplePrefs.scene.sorted().joinToString(","))
            append("|appleTime=")
            append(ProjectivyApplePrefs.timeOfDay.sorted().joinToString(","))
            append("|amazonQuality=")
            append(ProjectivyAmazonPrefs.quality)
            append("|amazonScene=")
            append(ProjectivyAmazonPrefs.scene.sorted().joinToString(","))
            append("|amazonTime=")
            append(ProjectivyAmazonPrefs.timeOfDay.sorted().joinToString(","))
            append("|comm1Quality=")
            append(ProjectivyComm1Prefs.quality)
            append("|comm1Scene=")
            append(ProjectivyComm1Prefs.scene.sorted().joinToString(","))
            append("|comm1Time=")
            append(ProjectivyComm1Prefs.timeOfDay.sorted().joinToString(","))
            append("|comm2Quality=")
            append(ProjectivyComm2Prefs.quality)
            append("|comm2Scene=")
            append(ProjectivyComm2Prefs.scene.sorted().joinToString(","))
            append("|comm2Time=")
            append(ProjectivyComm2Prefs.timeOfDay.sorted().joinToString(","))
            append("|localSearchType=")
            append(ProjectivyLocalMediaPrefs.searchType)
            append("|localMediaType=")
            append(ProjectivyLocalMediaPrefs.mediaType)
            append("|localFilterEnabled=")
            append(ProjectivyLocalMediaPrefs.filterEnabled)
            append("|localFilterFolder=")
            append(ProjectivyLocalMediaPrefs.filterFolder)
        }

    private fun invalidateWallpaperCacheIfConfigChangedLocked() {
        val currentSignature = currentWallpaperConfigSignature()
        if (cachedWallpaperConfigSignature == currentSignature) {
            return
        }
        Timber.i(
            "Projectivy config changed. Invalidating wallpaper cache (old=%s, new=%s)",
            cachedWallpaperConfigSignature,
            currentSignature,
        )
        resetWallpaperCacheLocked(currentSignature)
    }

    private fun resetWallpaperCacheLocked(newSignature: String) {
        cachedCandidateMedia = emptyList()
        cachedCandidateMediaAt = 0L
        nextPreparedEntry = null
        inFlightPrepareJob?.cancel()
        inFlightPrepareJob = null
        lastServedMedia = null
        lastServedWallpapers = emptyList()
        lastServedAtMs = 0L
        cachedWallpaperConfigSignature = newSignature
    }

    private suspend fun buildCandidateMediaPool(forceRefresh: Boolean = false): List<AerialMedia> =
        candidatePoolMutex.withLock {
            val (existingCandidates, existingAt) =
                synchronized(wallpaperCacheLock) {
                    invalidateWallpaperCacheIfConfigChangedLocked()
                    cachedCandidateMedia to cachedCandidateMediaAt
                }
            if (!forceRefresh) {
                val (recentKeySet, _) = snapshotServeHistory()
                val hasUnseenInPool = existingCandidates.any { mediaHistoryKey(it) !in recentKeySet }
                if (
                    ProjectivyPreparedWallpaperCache.assessCandidatePool(
                        candidates = existingCandidates,
                        cachedAtMs = existingAt,
                        nowMs = System.currentTimeMillis(),
                        ttlMs = CANDIDATE_POOL_TTL_MS,
                        hasUnseenInPool = hasUnseenInPool,
                    ) == CandidatePoolFreshness.FRESH
                ) {
                    return existingCandidates
                }
            }

            val enabledProviders = getEnabledProviders()
            Timber.i("Enabled providers for Projectivy: %s", enabledProviders.size)

            var providerMediaBatches =
                supervisorScope {
                    enabledProviders
                        .map { provider ->
                            async(Dispatchers.IO) {
                                val providerKey = provider.javaClass.simpleName
                                val startedAt = System.currentTimeMillis()
                                val media: List<AerialMedia> =
                                    runCatching {
                                        withTimeoutOrNull(PROVIDER_FETCH_TIMEOUT_MS) {
                                            when (val result = provider.fetch()) {
                                                is ProviderFetchResult.Success -> result.media
                                                is ProviderFetchResult.Error -> emptyList()
                                            }
                                        } ?: emptyList()
                                    }.onFailure { exception ->
                                        Timber.w(exception, "Projectivy provider failed: %s", provider.javaClass.simpleName)
                                    }.getOrDefault(emptyList())

                                if (media.isNotEmpty()) {
                                    Timber.i(
                                        "Projectivy provider %s returned %s items (elapsed=%sms)",
                                        provider.javaClass.simpleName,
                                        media.size,
                                        System.currentTimeMillis() - startedAt,
                                    )
                                }
                                providerKey to media
                            }
                        }.awaitAll()
                }
            Log.i(
                LOG_TAG,
                "provider batches: ${
                    providerMediaBatches.joinToString { (key, media) -> "$key=${media.size}" }
                }",
            )

            val youtubeProviderEnabled = enabledProviders.any { it is YouTubeMediaProvider }
            if (providerMediaBatches.none { (_, media) -> media.isNotEmpty() } && youtubeProviderEnabled &&
                !YouTubeVideoPrefs.approvedOnly
            ) {
                Timber.w("Projectivy providers returned no media; using YouTube bootstrap fallback list")
                providerMediaBatches = listOf(PROJECTIVY_BOOTSTRAP_PROVIDER_KEY to projectivyBootstrapMedia())
            }

            val fairMediaSelection =
                buildFairMediaSelection(
                    providerMediaBatches = providerMediaBatches,
                    limit = PROJECTIVY_WALLPAPER_LIMIT,
                )
            Log.i(LOG_TAG, "selected candidate pool=${fairMediaSelection.size}")

            synchronized(wallpaperCacheLock) {
                if (fairMediaSelection.isNotEmpty()) {
                    cachedCandidateMedia = fairMediaSelection
                    cachedCandidateMediaAt = System.currentTimeMillis()
                    cachedWallpaperConfigSignature = currentWallpaperConfigSignature()
                }
            }
            fairMediaSelection
        }

    private fun projectivyBootstrapMedia(): List<AerialMedia> =
        PROJECTIVY_BOOTSTRAP_VIDEO_URLS.shuffled().map { videoPageUrl ->
            AerialMedia(
                uri = Uri.parse(videoPageUrl),
                type = AerialMediaType.VIDEO,
                source = AerialMediaSource.YOUTUBE,
                metadata =
                    AerialMediaMetadata(
                        shortDescription = "Projectivy YouTube Bootstrap",
                        exif =
                            AerialExifMetadata(
                                description = videoPageUrl,
                                durationSeconds = 0,
                            ),
                    ),
            )
        }

    private fun buildFairMediaSelection(
        providerMediaBatches: List<Pair<String, List<AerialMedia>>>,
        limit: Int,
    ): List<AerialMedia> {
        if (limit <= 0 || providerMediaBatches.isEmpty()) {
            return emptyList()
        }

        val orderedBuckets =
            providerMediaBatches.mapNotNull { (providerKey, media) ->
                if (media.isEmpty()) {
                    return@mapNotNull null
                }
                val isCuratedYouTubeBatch =
                    providerKey.equals("YouTubeMediaProvider", ignoreCase = true) ||
                        (
                            media.firstOrNull()?.source == AerialMediaSource.YOUTUBE &&
                                media.any { it.metadata.approvedSegmentId.isNotBlank() }
                        )
                val preparedMedia =
                    if (ProjectivyPrefs.shuffleVideos && media.size > 1 && !isCuratedYouTubeBatch) {
                        media.shuffled()
                    } else {
                        media
                    }
                val prioritized = prioritizeMediaForNovelty(preparedMedia, advanceCursor = false)
                if (isCuratedYouTubeBatch) diversifyYouTubeCandidates(prioritized) else prioritized
            }
        if (orderedBuckets.isEmpty()) {
            return emptyList()
        }

        val youtubeWeight = youtubeMixWeightSafely()
        val leadingYouTubeCount =
            ProjectivyWallpaperPlanner.remainingYouTubeBeforeNonYouTube(
                recentHistoryKeysInOrder = snapshotServeHistoryKeysInOrder(),
                youtubeWeight = youtubeWeight,
            )
        val mixed =
            ProjectivyWallpaperPlanner.mixWithYouTubeWeight(
                candidates = orderedBuckets.flatten(),
                sourceSelector = { media -> media.source },
                isYouTube = { media -> media.source == AerialMediaSource.YOUTUBE },
                isCuratedYouTube = { media ->
                    media.source == AerialMediaSource.YOUTUBE && media.metadata.approvedSegmentId.isNotBlank()
                },
                youtubeWeight = youtubeWeight,
                shuffle = ProjectivyPrefs.shuffleVideos,
                leadingYouTubeCount = leadingYouTubeCount,
            )
        return mixed.take(limit)
    }

    private fun youtubeMixWeightSafely(): Int = runCatching { YouTubeVideoPrefs.mixWeight.toIntOrNull() }.getOrNull() ?: 3

    private suspend fun resolveFirstPlayableCandidate(candidates: List<AerialMedia>): Pair<Int, AerialMedia>? {
        if (candidates.isEmpty()) {
            return null
        }

        val repository by lazy { YouTubeFeature.repository(appContext) }
        var youtubeAttempts = 0
        var failures = 0
        var lastFailure: Throwable? = null

        fun reportAttempts(fallbackSelected: Boolean) {
            if (failures == 0) return
            val fallback =
                when {
                    fallbackSelected && failures == 1 -> WallpaperFallback.NEXT_CANDIDATE
                    fallbackSelected -> WallpaperFallback.REPEATED_THEN_FALLBACK
                    failures == 1 -> WallpaperFallback.CANDIDATES_EXHAUSTED
                    else -> WallpaperFallback.REPEATED_AND_EXHAUSTED
                }
            reportYouTubeFailure(
                PlaybackIssue.PROJECTIVY_YOUTUBE_RESOLUTION,
                lastFailure,
                surface = DeliverySurface.PROJECTIVY,
                fallback = fallback,
            )
        }
        for ((index, media) in candidates.withIndex()) {
            if (media.source != AerialMediaSource.YOUTUBE || media.type != AerialMediaType.VIDEO) {
                reportAttempts(true)
                return index to media
            }
            if (youtubeAttempts >= PROJECTIVY_SYNC_RESOLVE_ATTEMPTS) {
                continue
            }
            youtubeAttempts += 1
            var failure: Throwable? = null
            val resolvedPlayback =
                try {
                    // Distinguish completed-null (no candidate) from expiration of this scope.
                    var completed = false
                    withTimeoutOrNull(YOUTUBE_PROJECTIVY_DIRECT_RESOLVE_TIMEOUT_MS) {
                        resolveProjectivyYouTubePlayback(
                            repository = repository,
                            media = media,
                            captureFailure = { failure = it },
                        ).also { completed = true }
                    }.also { if (!completed) failure = SocketTimeoutException() }
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (error: Exception) {
                    failure = error
                    Timber.w(error, "Failed preparing Projectivy wallpaper candidate")
                    null
                }

            if (resolvedPlayback != null && resolvedPlayback.streamUrl.isNotBlank()) {
                val preparedMedia = applyResolvedProjectivyPlayback(media, resolvedPlayback)
                Log.i(
                    LOG_TAG,
                    "Projectivy resolved YouTube candidate at attempt=$youtubeAttempts (mpd=${preparedMedia.uri.scheme == "content"})",
                )
                reportAttempts(true)
                return index to preparedMedia
            }
            failures++
            lastFailure = failure
        }

        reportAttempts(false)
        Log.w(LOG_TAG, "Projectivy exhausted $youtubeAttempts YouTube candidate resolve attempts")
        return null
    }

    private suspend fun resolveAdditionalCachedBatchCandidates(
        remainingCandidates: List<AerialMedia>,
        primaryMedia: AerialMedia,
    ): Pair<List<AerialMedia>, Int> {
        val repository by lazy { YouTubeFeature.repository(appContext) }
        return ProjectivyWallpaperPlanner.collectAdditionalReadyBatch(
            remainingCandidates = remainingCandidates,
            primaryKey = mediaHistoryKey(primaryMedia),
            historyKeySelector = ::mediaHistoryKey,
            maxExtraCount = PROJECTIVY_BATCH_MAX_SIZE - 1,
            shouldSkip = ::isMediaSuppressed,
        ) { media ->
            if (media.source != AerialMediaSource.YOUTUBE || media.type != AerialMediaType.VIDEO) {
                return@collectAdditionalReadyBatch media
            }
            val directReadyPlayback =
                resolveCachedProjectivyYouTubePlayback(
                    repository = repository,
                    media = media,
                )
            if (directReadyPlayback == null || directReadyPlayback.streamUrl.isBlank()) {
                null
            } else {
                applyResolvedProjectivyPlayback(media, directReadyPlayback)
            }
        }
    }

    private suspend fun resolveCachedProjectivyYouTubePlayback(
        repository: YouTubeSourceRepository,
        media: AerialMedia,
    ): YouTubeSourceRepository.ProjectivyResolvedPlayback? {
        directNonWatchStreamUrl(media)?.let { directUrl ->
            return YouTubeSourceRepository.ProjectivyResolvedPlayback(streamUrl = directUrl)
        }
        val watchUrl = projectivyYouTubeWatchUrl(media) ?: return null
        return runCatching { repository.getCachedProjectivyPlayback(watchUrl) }.getOrNull()
    }

    private fun directNonWatchStreamUrl(media: AerialMedia): String? =
        media.streamUrl
            .takeIf { streamUrl -> streamUrl.isNotBlank() && !isYouTubeWatchUrl(streamUrl) }
            ?: media.uri
                .toString()
                .substringBefore('#')
                .takeIf { rawUri ->
                    rawUri.isNotBlank() && !isYouTubeWatchUrl(rawUri) && !rawUri.startsWith("content://", ignoreCase = true)
                }

    private fun schedulePrewarmUpcoming(upcomingCandidates: List<AerialMedia>) {
        val toPrewarm =
            upcomingCandidates
                .asSequence()
                .filter { media -> media.source == AerialMediaSource.YOUTUBE && media.type == AerialMediaType.VIDEO }
                .take(PROJECTIVY_BACKGROUND_PREWARM_COUNT)
                .toList()
        if (toPrewarm.isEmpty()) {
            return
        }

        prewarmJob?.cancel()
        prewarmJob =
            sessionScope.launch {
                prewarmMutex.withLock {
                    val repository = YouTubeFeature.repository(appContext)
                    for (media in toPrewarm) {
                        val watchUrl = projectivyYouTubeWatchUrl(media) ?: continue
                        runCatching {
                            withTimeoutOrNull(YOUTUBE_PROJECTIVY_DIRECT_RESOLVE_TIMEOUT_MS) {
                                repository.preloadProjectivyPlayback(watchUrl)
                            }
                        }.onFailure { error ->
                            if (error is CancellationException) throw error
                            Timber.d(error, "Background Projectivy prewarm skipped for %s", watchUrl)
                        }
                    }
                }
            }
    }

    private suspend fun resolveProjectivyYouTubePlayback(
        repository: YouTubeSourceRepository,
        media: AerialMedia,
        captureFailure: (Throwable) -> Unit,
    ): YouTubeSourceRepository.ProjectivyResolvedPlayback? {
        directNonWatchStreamUrl(media)?.let { directUrl ->
            return YouTubeSourceRepository.ProjectivyResolvedPlayback(streamUrl = directUrl)
        }
        val watchUrl = projectivyYouTubeWatchUrl(media) ?: return null
        return repository.preloadProjectivyPlayback(watchUrl, captureFailure)
    }

    private fun applyResolvedProjectivyPlayback(
        media: AerialMedia,
        resolved: YouTubeSourceRepository.ProjectivyResolvedPlayback,
    ): AerialMedia {
        val knownDurationSeconds =
            media.metadata.exif.durationSeconds
                ?.toLong()
                ?.takeIf { it > 0L } ?: 0L
        val timeFragment =
            ProjectivyWallpaperPlanner.buildTimeFragment(
                approvedSegmentId = media.metadata.approvedSegmentId,
                approvedStartMs = media.metadata.approvedStartMs,
                approvedEndMs = media.metadata.approvedEndMs,
                knownDurationSeconds = knownDurationSeconds,
                playbackLengthMode = YouTubeVideoPrefs.playbackLengthMode,
                playbackMaxMinutes = YouTubeVideoPrefs.playbackMaxMinutes,
            )
        val startOffsetMs =
            ProjectivyWallpaperPlanner.resolveStartOffsetSeconds(
                approvedSegmentId = media.metadata.approvedSegmentId,
                approvedStartMs = media.metadata.approvedStartMs,
                approvedEndMs = media.metadata.approvedEndMs,
                knownDurationSeconds = knownDurationSeconds,
                playbackLengthMode = YouTubeVideoPrefs.playbackLengthMode,
                playbackMaxMinutes = YouTubeVideoPrefs.playbackMaxMinutes,
            ) * 1000L
        val videoId = mediaVideoId(media)
        val dashSpec = resolved.dashMediaSpec
        if (dashSpec != null && !videoId.isNullOrBlank()) {
            val fragmentOnly =
                ProjectivyWallpaperPlanner
                    .buildWallpaperUri(
                        rawUri = "https://mpd.local/clip",
                        isYouTubeVideo = true,
                        timeFragment = timeFragment,
                        youtubeVideoId = videoId,
                        approvedSegmentId = media.metadata.approvedSegmentId,
                    ).substringAfter('#', "")
                    .takeIf(String::isNotBlank)
            val mpdUri =
                ProjectivyDashManifestStore.prepareMpdUri(
                    context = appContext,
                    videoId = videoId,
                    startMs = startOffsetMs,
                    expiresAtMs = resolved.streamUrlExpiresAt,
                    spec = dashSpec,
                    fallbackDurationMs = knownDurationSeconds * 1000L,
                    fragments = fragmentOnly,
                )
            if (!mpdUri.isNullOrBlank()) {
                return media.copy(
                    uri = Uri.parse(mpdUri),
                    streamUrl = resolved.streamUrl,
                )
            }
            PlaybackIssue.PROJECTIVY_MANIFEST_UNAVAILABLE.report(
                DiagnosticField.REASON to WallpaperReason.MANIFEST_GENERATION_FAILED,
                DiagnosticField.STAGE to YouTubeDiagnosticStage.DASH_MANIFEST,
                DiagnosticField.FALLBACK to WallpaperFallback.DIRECT_STREAM,
            )
        }
        return media.copy(
            uri = Uri.parse(resolved.streamUrl),
            streamUrl = resolved.streamUrl,
        )
    }

    private fun projectivyYouTubeWatchUrl(media: AerialMedia): String? {
        val rawUri = media.uri.toString().substringBefore('#')
        if (isYouTubeWatchUrl(rawUri)) {
            return rawUri
        }

        val videoId =
            media.metadata.exif.description
                ?.trim()
                .orEmpty()
        if (videoId.isBlank()) {
            return null
        }

        return "https://www.youtube.com/watch?v=$videoId"
    }

    private fun isYouTubeWatchUrl(url: String): Boolean {
        val parsed = runCatching { Uri.parse(url) }.getOrNull() ?: return false
        val host = parsed.host.orEmpty().lowercase()
        return host.contains("youtube.com") || host.contains("youtu.be")
    }

    private fun wallpaperUri(media: AerialMedia): String {
        val rawUri = media.uri.toString()
        if (rawUri.startsWith("content://", ignoreCase = true)) {
            return rawUri
        }
        if (media.type == AerialMediaType.VIDEO && media.source == AerialMediaSource.APPLE) {
            return AppleWallpaperAsset.wallpaper(rawUri, "${appContext.packageName}.projectivy.apple", Build.VERSION.SDK_INT >= 26)
                ?: rawUri
        }
        val isYouTubeVideo = media.type == AerialMediaType.VIDEO && media.source == AerialMediaSource.YOUTUBE
        if (!isYouTubeVideo) {
            return rawUri
        }

        val knownDurationSeconds =
            media.metadata.exif.durationSeconds
                ?.toLong()
                ?.takeIf { it > 0L } ?: 0L
        val timeFragment =
            ProjectivyWallpaperPlanner.buildTimeFragment(
                approvedSegmentId = media.metadata.approvedSegmentId,
                approvedStartMs = media.metadata.approvedStartMs,
                approvedEndMs = media.metadata.approvedEndMs,
                knownDurationSeconds = knownDurationSeconds,
                playbackLengthMode = YouTubeVideoPrefs.playbackLengthMode,
                playbackMaxMinutes = YouTubeVideoPrefs.playbackMaxMinutes,
            )
        return ProjectivyWallpaperPlanner.buildWallpaperUri(
            rawUri = rawUri,
            isYouTubeVideo = true,
            timeFragment = timeFragment,
            youtubeVideoId = mediaVideoId(media),
            approvedSegmentId = media.metadata.approvedSegmentId,
        )
    }

    companion object {
        @Volatile
        private var instance: ProjectivyWallpaperSession? = null

        fun get(context: Context): ProjectivyWallpaperSession {
            val appContext = context.applicationContext
            return instance ?: synchronized(this) {
                instance ?: ProjectivyWallpaperSession(appContext).also { instance = it }
            }
        }

        @Volatile
        private var duplicateCoalesceMsOverrideForTest: Long? = null

        internal fun setDuplicateCoalesceWindowForTest(ms: Long?) {
            duplicateCoalesceMsOverrideForTest = ms
        }

        internal fun resetForTest(context: Context? = null) {
            duplicateCoalesceMsOverrideForTest = null
            val existing =
                synchronized(this) {
                    val current = instance
                    instance = null
                    current
                }
            existing?.let { session ->
                synchronized(session.wallpaperCacheLock) {
                    session.resetWallpaperCacheLocked("")
                }
                synchronized(session.serveHistoryLock) {
                    session.servedWallpaperKeys.clear()
                    session.servedVideoIds.clear()
                    session.servedCreators.clear()
                    session.servedPrimaryThemes.clear()
                    session.serveRotationCursor = 0
                    session.lastRecordedYouTubeKey = ""
                    session.lastRecordedYouTubePlaybackAtMs = 0L
                }
                session.prewarmJob?.cancel()
                session.prewarmJob = null
                session.historyInitialized = false
            }
            context?.let { ProjectivyYouTubeRotationWorker.cancel(it) }
        }

        private const val LOG_TAG = "WallpaperProviderService"
        private const val PROJECTIVY_PROVIDER_APPLE = "apple"
        private const val PROJECTIVY_PROVIDER_AMAZON = "amazon"
        private const val PROJECTIVY_PROVIDER_COMM1 = "comm1"
        private const val PROJECTIVY_PROVIDER_COMM2 = "comm2"
        private const val PROJECTIVY_PROVIDER_LOCAL = "local"
        private const val PROJECTIVY_PROVIDER_YOUTUBE = "youtube"
        private const val DUPLICATE_EVENT_COALESCE_MS = 2_000L
        private const val CANDIDATE_POOL_TTL_MS = 120_000L
        private const val PROVIDER_FETCH_TIMEOUT_MS = 25_000L
        private const val KEY_PROJECTIVY_SERVED_WALLPAPER_HISTORY = "projectivy_served_wallpaper_history"
        private const val KEY_PROJECTIVY_SERVED_VIDEO_HISTORY = "projectivy_served_video_history"
        private const val KEY_PROJECTIVY_SERVED_CREATOR_HISTORY = "projectivy_served_creator_history"
        private const val KEY_PROJECTIVY_SERVED_THEME_HISTORY = "projectivy_served_theme_history"
        private const val KEY_PROJECTIVY_SERVED_WALLPAPER_HISTORY_VERSION = "projectivy_served_wallpaper_history_version"
        private const val KEY_PROJECTIVY_SERVED_ROTATION_CURSOR = "projectivy_served_rotation_cursor"
        private const val MAX_SERVED_WALLPAPER_HISTORY = 1_000
        private const val MAX_SERVED_CREATOR_HISTORY = 32
        private const val MAX_SERVED_THEME_HISTORY = 8
        private const val SERVED_WALLPAPER_SEPARATOR = "|"
        private const val PROJECTIVY_SERVED_WALLPAPER_HISTORY_VERSION = 3
        private const val PLAYBACK_RECORD_COOLDOWN_MS = 2_000L
        private const val PROJECTIVY_WALLPAPER_LIMIT = 120
        private const val PROJECTIVY_SYNC_RESOLVE_ATTEMPTS = 6
        private const val PROJECTIVY_BACKGROUND_PREWARM_COUNT = 8
        private const val PROJECTIVY_BATCH_MAX_SIZE = ProjectivyWallpaperPlanner.DEFAULT_BATCH_SIZE
        private const val YOUTUBE_PROJECTIVY_DIRECT_RESOLVE_TIMEOUT_MS = 20_000L
        private const val PROJECTIVY_BOOTSTRAP_PROVIDER_KEY = "youtube_bootstrap"
        private val PROJECTIVY_BOOTSTRAP_VIDEO_URLS =
            listOf(
                "https://www.youtube.com/watch?v=BHACKCNDMW8",
                "https://www.youtube.com/watch?v=LXb3EKWsInQ",
            )
    }
}
