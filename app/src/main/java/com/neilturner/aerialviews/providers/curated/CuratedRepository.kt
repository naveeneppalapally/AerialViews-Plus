package com.neilturner.aerialviews.providers.curated

import android.content.Context
import android.net.Uri
import androidx.core.net.toUri
import androidx.room.withTransaction
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.models.videos.AerialMediaMetadata
import java.io.File
import java.net.URI
import java.util.UUID
import java.util.zip.GZIPInputStream
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.merge
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

class CuratedRepository internal constructor(
    private val context: Context?,
    private val dao: CuratedDao,
    private val transactionRunner: suspend (suspend () -> Any?) -> Any?,
    private val catalogLoader: () -> ApprovedCatalog,
    private val legacySeenLoader: suspend () -> List<String>,
    private val prefsProvider: () -> PrefsSnapshot,
    private val clockMs: () -> Long = System::currentTimeMillis,
    private val uriParser: (String) -> Uri = { it.toUri() },
) {
    internal data class PrefsSnapshot(
        val enabled: Boolean,
        val approvedOnly: Boolean,
        val approvedTheme: String,
        val enabledCategories: Set<CatalogCategory>,
        val playbackLengthMode: String,
        val playbackMaxMinutes: Int,
        val shuffle: Boolean,
        val strictNoRepeat: Boolean,
        val quality: String,
    )

    private val owner = UUID.randomUUID().toString()
    private val importLock = Mutex()
    private var importedIdentity: String? = null

    fun historyChanges() = merge(dao.observeExecutions().map { Unit }, dao.observeWatched().map { Unit })

    private data class PreloadedStream(
        val page: String,
        val quality: String,
        val expiresAt: Long,
        val streams: com.neilturner.aerialviews.providers.youtube.YouTubePlaybackUrls,
    )

    @Volatile
    private var preloadedStream: PreloadedStream? = null

    @Suppress("UNCHECKED_CAST")
    private suspend fun <T> runInTransaction(block: suspend () -> T): T = transactionRunner { block() } as T

    private suspend fun blockers(nowMs: Long = clockMs()): List<FootageReservation> =
        CuratedQueuePlanner.allBlockers(dao.ledger(), dao.watched(), dao.executions(), nowMs)

    private fun selected(
        segment: ApprovedSegment,
        history: List<FootageReservation>,
        prefs: PrefsSnapshot,
    ): FootageInterval? {
        val minimum = if (segment.legacyShort && !prefs.approvedOnly) 1L else FootagePolicy.MIN_MS
        val maximum = if (prefs.playbackLengthMode == "full") {
            segment.endMs - segment.startMs
        } else {
            maxOf(minimum, prefs.playbackMaxMinutes.toLong() * 60_000)
        }
        return IntervalPlanner.select(IntervalPlanner.available(segment, history), maximum, minimum)
    }

    private fun eligible(segment: ApprovedSegment, prefs: PrefsSnapshot): Boolean =
        FootagePolicy.eligible(segment, prefs.approvedOnly) &&
            FootagePolicy.matchesTheme(segment, prefs.approvedTheme) &&
            FootagePolicy.matchesCategories(segment, prefs.enabledCategories)

    suspend fun statistics(): CatalogStatistics = withContext(Dispatchers.IO) {
        importCatalog()
        val prefs = prefsProvider()
        runInTransaction {
            val now = clockMs()
            val segments = dao.active()
            val history = blockers(now)
            val base = CatalogStatistics.calculate(segments, prefs.enabledCategories, prefs.enabled)
            val enabled = segments.filter {
                prefs.enabled &&
                    FootagePolicy.matchesCategories(it, prefs.enabledCategories) &&
                    FootagePolicy.eligible(it, prefs.approvedOnly)
            }
            base.copy(
                enabledMs = enabled.sumOf { it.endMs - it.startMs },
                enabledSegments = enabled.size,
                verifiedMs = segments.filter { FootagePolicy.eligible(it, true) }.sumOf { it.endMs - it.startMs },
                unseenMs = segments.filter { prefs.enabled && eligible(it, prefs) }.sumOf { segment ->
                    val minWindow = if (segment.legacyShort && !prefs.approvedOnly) 1L else FootagePolicy.MIN_MS
                    IntervalPlanner.available(segment, history).filter { it.durationMs >= minWindow }.sumOf { it.durationMs }
                },
            )
        }
    }

    suspend fun playlist(): List<AerialMedia> = withContext(Dispatchers.IO) {
        importCatalog()
        val prefs = prefsProvider()
        runInTransaction {
            val now = clockMs()
            val eligibleSegments = dao.active().filter { eligible(it, prefs) }
            if (eligibleSegments.isEmpty()) return@runInTransaction emptyList()

            val ledger = dao.ledger()
            val watched = dao.watched()
            val executions = dao.executions()
            var history = CuratedQueuePlanner.allBlockers(ledger, watched, executions, now)
            var candidates = eligibleSegments.mapNotNull { segment ->
                selected(segment, history, prefs)?.let { segment to it }
            }

            if (candidates.isEmpty() && !prefs.strictNoRepeat) {
                wrapCycle(eligibleSegments, ledger, watched, executions, now)
                history = CuratedQueuePlanner.activeInFlightBlockers(dao.executions(), now)
                candidates = eligibleSegments.mapNotNull { segment ->
                    selected(segment, history, prefs)?.let { segment to it }
                }
            }
            if (candidates.isEmpty()) return@runInTransaction emptyList()

            val allHistory = dao.allPlayHistory()
            val historyBySegmentId = allHistory.associateBy { it.segmentId }
            val allHistoryBySourceId = allHistory.groupBy { it.sourceId }
                .mapValues { (_, rows) -> rows.maxOf { it.lastPlayedAt } }
            val ordered = CuratedQueuePlanner.orderWithSourceDiversity(
                candidates = candidates,
                historyBySegmentId = historyBySegmentId,
                allHistoryBySourceId = allHistoryBySourceId,
                shuffle = prefs.shuffle,
            )

            ordered.map { (segment, interval, _, _) ->
                val source = requireNotNull(dao.source(segment.sourceId))
                AerialMedia(
                    uri = uriParser(source.url),
                    source = if (isYouTube(source.url)) AerialMediaSource.YOUTUBE else AerialMediaSource.CUSTOM,
                    metadata = AerialMediaMetadata(
                        shortDescription = source.title,
                        title = source.title,
                        albumName = source.creatorName,
                        approvedSegmentId = segment.segmentId,
                        approvedStartMs = interval.startMs,
                        approvedEndMs = interval.endMs,
                        approvedEvidenceIdentity = segment.evidenceIdentity,
                        startTimeSeconds = (interval.startMs / 1000).toInt(),
                        endTimeSeconds = (interval.endMs / 1000).toInt(),
                        exif = com.neilturner.aerialviews.models.videos.AerialExifMetadata(
                            description = source.externalId,
                            durationSeconds = (source.durationMs / 1000).toInt(),
                        ),
                    ),
                )
            }
        }
    }

    suspend fun unavailableMessage(): String = withContext(Dispatchers.IO) {
        importCatalog()
        val prefs = prefsProvider()
        val now = clockMs()
        val rows = dao.active()
        val activeExecutions = dao.executions().filter { CuratedQueuePlanner.isBlockingExecution(it, now) }
        val currentBlockers = blockers(now)
        when {
            prefs.approvedOnly && rows.none { FootagePolicy.eligible(it, true) } ->
                "No verified segments installed. The legacy library is awaiting review."
            rows.none { eligible(it, prefs) } ->
                "No catalog footage matches the enabled themes and categories."
            rows.filter { eligible(it, prefs) }.any { selected(it, currentBlockers, prefs) != null } ->
                "Catalog footage is available, but playback could not be prepared. Check the network and stream extraction."
            activeExecutions.isNotEmpty() ->
                "Catalog footage is currently reserved or in use."
            prefs.strictNoRepeat ->
                "No eligible unseen footage remains in strict no-repeat mode."
            else ->
                "Catalog footage is temporarily unavailable. Try Refresh Now."
        }
    }

    private suspend fun wrapCycle(
        eligibleSegments: List<ApprovedSegment>,
        ledger: List<FootageReservation>,
        watched: List<WatchedSpan>,
        executions: List<PlaybackExecution>,
        nowMs: Long,
    ) {
        val watchedIds = watched.filter { span ->
            CuratedQueuePlanner.overlapsAny(
                span.sourceId,
                span.sourceStartMs,
                span.sourceEndMs,
                span.footageId,
                span.footageStartMs,
                span.footageEndMs,
                eligibleSegments,
            )
        }.map { it.spanId }
        if (watchedIds.isNotEmpty()) dao.removeSpans(watchedIds)

        val ledgerIds = ledger.filter { row ->
            CuratedQueuePlanner.overlapsAny(
                row.sourceId,
                row.sourceStartMs,
                row.sourceEndMs,
                row.footageId,
                row.startMs,
                row.endMs,
                eligibleSegments,
            )
        }.map { it.reservationId }
        if (ledgerIds.isNotEmpty()) dao.removeLedger(ledgerIds)

        executions.filter { row ->
            !CuratedQueuePlanner.isInFlightExecution(row, nowMs) &&
                row.status != "CLOSED" &&
                CuratedQueuePlanner.overlapsAny(
                    row.sourceId,
                    row.sourceStartMs,
                    row.sourceEndMs,
                    row.footageId,
                    row.footageStartMs,
                    row.footageEndMs,
                    eligibleSegments,
                )
        }.forEach { row ->
            dao.execution(row.copy(status = "CLOSED", updatedAt = nowMs))
        }
    }

    private suspend fun importCatalog() {
        val catalog = catalogLoader()
        importLock.withLock {
            val identity = ApprovedCatalog.sha256(catalog.toString().toByteArray())
            if (identity != importedIdentity || (catalog.sources.isNotEmpty() && dao.source(catalog.sources.first().sourceId) == null)) {
                importRows(catalog)
                importedIdentity = identity
            }
        }
    }

    private suspend fun importRows(catalog: ApprovedCatalog) {
        val retained = legacySeenLoader()
        runInTransaction {
            dao.recover(owner)
            dao.deactivate()
            dao.legacySeen(retained.distinct().map { LegacySeenSource(it) })
            dao.revoke(catalog.revocations.map { SegmentRevocation(it) })
            val revoked = dao.revoked().toSet()
            dao.sources(catalog.sources)
            dao.segments(catalog.segments.filter { it.segmentId !in revoked })
            // Footage ledger and play history survive catalog replacement, revocations and removal.
        }
    }

    suspend fun reserve(media: AerialMedia): String = withContext(Dispatchers.IO) {
        importCatalog()
        val prefs = prefsProvider()
        runInTransaction {
            val now = clockMs()
            val segment = dao.segment(media.metadata.approvedSegmentId)
                ?: throw FootageUnavailable(FootageFailure.STALE_CATALOG)
            val source = requireNotNull(dao.source(segment.sourceId))
            FootagePolicy.validate(segment, source)
            if (!eligible(segment, prefs)) throw FootageUnavailable(FootageFailure.FILTERED)
            if (media.uri.toString() != source.url && media.uri != uriParser(source.url)) {
                throw FootageUnavailable(FootageFailure.STALE_CATALOG)
            }
            if (media.metadata.approvedEvidenceIdentity != segment.evidenceIdentity) {
                throw FootageUnavailable(FootageFailure.STALE_CATALOG)
            }

            val ledger = dao.ledger()
            val watched = dao.watched()
            val executions = dao.executions()
            val history = CuratedQueuePlanner.allBlockers(ledger, watched, executions, now)
            var interval = selected(segment, history, prefs)

            if (interval == null && !prefs.strictNoRepeat) {
                val eligibleSegments = dao.active().filter { eligible(it, prefs) }
                if (eligibleSegments.none { selected(it, history, prefs) != null }) {
                    wrapCycle(eligibleSegments, ledger, watched, executions, now)
                    val activeHistory = CuratedQueuePlanner.activeInFlightBlockers(dao.executions(), now)
                    interval = selected(segment, activeHistory, prefs)
                }
            }

            val chosen = interval ?: throw FootageUnavailable(
                if (prefs.strictNoRepeat) FootageFailure.EXHAUSTED else FootageFailure.RESERVED,
            )
            if (media.metadata.approvedStartMs != chosen.startMs || media.metadata.approvedEndMs != chosen.endMs) {
                throw FootageUnavailable(FootageFailure.STALE_CATALOG)
            }
            UUID.randomUUID().toString().also { id ->
                val offset = chosen.startMs - segment.startMs
                dao.execution(
                    PlaybackExecution(
                        executionId = id,
                        owner = owner,
                        segmentId = segment.segmentId,
                        sourceId = segment.sourceId,
                        sourceStartMs = chosen.startMs,
                        sourceEndMs = chosen.endMs,
                        footageId = segment.footageId,
                        footageStartMs = segment.footageStartMs + offset,
                        footageEndMs = segment.footageStartMs + offset + chosen.durationMs,
                        evidenceIdentity = segment.evidenceIdentity,
                        updatedAt = now,
                    ),
                )
            }
        }
    }

    // Must commit before prepare/playWhenReady can output even a first frame or audio sample.
    suspend fun executionValid(id: String): Boolean = withContext(Dispatchers.IO) {
        importCatalog()
        val prefs = prefsProvider()
        runInTransaction {
            val row = dao.execution(id) ?: return@runInTransaction false
            val segment = dao.segment(row.segmentId) ?: return@runInTransaction false
            row.owner == owner &&
                row.status in setOf("ARMED", "PLAYING") &&
                CuratedQueuePlanner.isInFlightExecution(row, clockMs()) &&
                eligible(segment, prefs) &&
                row.evidenceIdentity == segment.evidenceIdentity &&
                row.sourceStartMs >= segment.startMs &&
                row.sourceEndMs <= segment.endMs
        }
    }

    suspend fun arm(id: String) = withContext(Dispatchers.IO) {
        importCatalog()
        val prefs = prefsProvider()
        runInTransaction {
            val row = requireNotNull(dao.execution(id))
            require(row.owner == owner && row.status == "RESERVED")
            val segment = dao.segment(row.segmentId) ?: throw FootageUnavailable(FootageFailure.STALE_CATALOG)
            require(eligible(segment, prefs) && segment.evidenceIdentity == row.evidenceIdentity)
            dao.execution(row.copy(status = "ARMED", updatedAt = clockMs()))
        }
    }

    private suspend fun recordSpan(row: PlaybackExecution, start: Long, end: Long) {
        if (end <= start) return
        val connected = dao.connectedSpans(row.executionId, row.sourceStartMs + start, row.sourceStartMs + end)
        val first = minOf(row.sourceStartMs + start, connected.minOfOrNull { it.sourceStartMs } ?: Long.MAX_VALUE)
        val last = maxOf(row.sourceStartMs + end, connected.maxOfOrNull { it.sourceEndMs } ?: 0)
        if (connected.isNotEmpty()) dao.removeSpans(connected.map { it.spanId })
        dao.watched(
            WatchedSpan(
                spanId = connected.firstOrNull()?.spanId ?: UUID.randomUUID().toString(),
                executionId = row.executionId,
                sourceId = row.sourceId,
                sourceStartMs = first,
                sourceEndMs = last,
                footageId = row.footageId,
                footageStartMs = row.footageStartMs + first - row.sourceStartMs,
                footageEndMs = row.footageStartMs + last - row.sourceStartMs,
            ),
        )
    }

    private suspend fun recordPlayHistory(row: PlaybackExecution, nowMs: Long) {
        val existing = dao.playHistory(row.segmentId)
        val nextCount = if (row.status == "PLAYING") (existing?.playCount ?: 1) else (existing?.playCount ?: 0) + 1
        dao.upsertPlayHistory(
            SegmentPlayHistory(
                segmentId = row.segmentId,
                sourceId = row.sourceId,
                lastPlayedAt = nowMs,
                playCount = nextCount,
            ),
        )
    }

    /** Source-local positions, captured by the owning player. A forward seek ends one span and starts another. */
    suspend fun progress(
        id: String,
        positionMs: Long,
        discontinuity: Boolean = false,
        close: Boolean = false,
        rendered: Boolean = true,
    ) = withContext(Dispatchers.IO) {
        runInTransaction {
            val row = dao.execution(id) ?: return@runInTransaction
            if (row.owner != owner || row.status in setOf("CLOSED", "UNCERTAIN")) return@runInTransaction
            if (!rendered && !close) return@runInTransaction
            val now = clockMs()
            val duration = row.sourceEndMs - row.sourceStartMs
            val position = positionMs.coerceIn(0, duration)
            // An unarmed reservation has demonstrably never been passed to a renderer.
            if (row.status == "RESERVED") {
                if (close) dao.execution(row.copy(status = "CLOSED", updatedAt = now))
                return@runInTransaction
            }
            if (rendered && row.cursorMs >= 0 && position >= row.cursorMs) {
                val start = row.cursorMs
                // Conservative 1-second output guard, constrained to this selected portion.
                val end = minOf(duration, maxOf(start + 1, position + 1000))
                recordSpan(row, start, end)
            } else if (rendered && row.cursorMs < 0 && !discontinuity) {
                val end = minOf(duration, position + 1000)
                recordSpan(row, position, end)
            }
            if (rendered) {
                recordPlayHistory(row, now)
            }
            // Only an execution that already rendered frames can enter UNCERTAIN on abnormal exit.
            // Unrendered ARMED reservations close cleanly without burning the segment.
            val nextStatus = when {
                close && !rendered && row.status == "PLAYING" -> "UNCERTAIN"
                close -> "CLOSED"
                else -> "PLAYING"
            }
            dao.execution(
                row.copy(
                    status = nextStatus,
                    cursorMs = if (discontinuity) -1 else maxOf(row.cursorMs, position),
                    updatedAt = now,
                ),
            )
        }
    }

    suspend fun abandon(id: String) = withContext(Dispatchers.IO) {
        runInTransaction {
            val row = dao.execution(id) ?: return@runInTransaction
            if (row.owner == owner && row.status != "CLOSED") {
                val nextStatus = if (row.status == "RESERVED" || row.status == "ARMED") "CLOSED" else "UNCERTAIN"
                dao.execution(row.copy(status = nextStatus, updatedAt = clockMs()))
            }
        }
    }

    suspend fun resolvePlayback(
        media: AerialMedia,
        extractor: com.neilturner.aerialviews.providers.youtube.StreamExtractor =
            com.neilturner.aerialviews.providers.youtube.NewPipeStreamExtractor(requireNotNull(context)),
    ): AerialMedia = withContext(Dispatchers.IO) {
        if (media.source != AerialMediaSource.YOUTUBE || !isYouTube(media.uri.toString())) return@withContext media
        val quality = prefsProvider().quality
        // Match the established screensaver path: adaptive manifests first, then high-bitrate
        // video-only renditions with separately merged audio. The player enforces the quality cap.
        val streams = preloadedStream?.takeIf {
            it.page == media.uri.toString() && it.quality == quality &&
                android.os.SystemClock.elapsedRealtime() < it.expiresAt
        }?.streams ?: extractor.extractPlaybackStreams(
            videoPageUrl = media.uri.toString(),
            preferredQuality = quality,
            preferVideoOnly = true,
            allowAdaptiveManifests = true,
            preferAdaptiveManifests = false,
            preferManifests = true,
        )
        media.copy(uri = uriParser(streams.videoUrl), streamUrl = streams.videoUrl, audioStreamUrl = streams.audioUrl)
    }

    suspend fun preloadPlayback(
        media: AerialMedia,
        extractor: com.neilturner.aerialviews.providers.youtube.StreamExtractor =
            com.neilturner.aerialviews.providers.youtube.NewPipeStreamExtractor(requireNotNull(context)),
    ) {
        if (media.source != AerialMediaSource.YOUTUBE || !isYouTube(media.uri.toString())) return
        val quality = prefsProvider().quality
        if (preloadedStream?.let {
                it.page == media.uri.toString() && it.quality == quality &&
                    android.os.SystemClock.elapsedRealtime() < it.expiresAt
            } == true
        ) {
            return
        }
        val resolved = resolvePlayback(media, extractor)
        if (prefsProvider().quality != quality) return
        // Keep one short-lived rendition, never substitute a stream URL for catalog identity.
        // Expired preloads and quality changes resolve again at playback; no history is reserved here.
        preloadedStream = PreloadedStream(
            page = media.uri.toString(),
            quality = quality,
            expiresAt = android.os.SystemClock.elapsedRealtime() + 60_000,
            streams = com.neilturner.aerialviews.providers.youtube.YouTubePlaybackUrls(
                resolved.streamUrl,
                resolved.audioStreamUrl,
            ),
        )
    }

    fun invalidatePlayback(media: AerialMedia) {
        if (preloadedStream?.page == media.uri.toString()) preloadedStream = null
    }

    private fun isYouTube(url: String): Boolean {
        val host = runCatching { URI(url).host?.lowercase().orEmpty() }.getOrDefault("")
        return listOf("youtube.com", "youtu.be").any { host == it || host.endsWith(".$it") }
    }

    suspend fun rendered(reservationId: String, media: AerialMedia, localPositionMs: Long) {
        val row = dao.execution(reservationId) ?: return
        require(
            row.segmentId == media.metadata.approvedSegmentId &&
                row.sourceStartMs == media.metadata.approvedStartMs &&
                row.sourceEndMs == media.metadata.approvedEndMs,
        )
        progress(reservationId, localPositionMs)
    }

    companion object {
        @Volatile
        private var instance: CuratedRepository? = null

        fun get(context: Context): CuratedRepository = instance ?: synchronized(this) {
            instance ?: createProduction(context.applicationContext).also { instance = it }
        }

        private fun createProduction(appContext: Context): CuratedRepository {
            val database = CuratedDatabase.get(appContext)
            return CuratedRepository(
                context = appContext,
                dao = database.dao(),
                transactionRunner = { block -> database.withTransaction { block() } },
                catalogLoader = { loadCatalogFromContext(appContext) },
                legacySeenLoader = { loadLegacySeenFromContext(appContext) },
                prefsProvider = {
                    PrefsSnapshot(
                        enabled = YouTubeVideoPrefs.enabled,
                        approvedOnly = YouTubeVideoPrefs.approvedOnly,
                        approvedTheme = YouTubeVideoPrefs.approvedTheme,
                        enabledCategories = YouTubeVideoPrefs.enabledCategories(),
                        playbackLengthMode = YouTubeVideoPrefs.playbackLengthMode,
                        playbackMaxMinutes = YouTubeVideoPrefs.playbackMaxMinutes,
                        shuffle = YouTubeVideoPrefs.shuffle,
                        strictNoRepeat = YouTubeVideoPrefs.strictNoRepeat,
                        quality = YouTubeVideoPrefs.quality,
                    )
                },
            )
        }

        private fun loadCatalogFromContext(context: Context): ApprovedCatalog {
            val local = File(context.filesDir, "youtube_catalog")
            val installedManifest = File(local, "current.json")
            val bundledManifest = runCatching {
                context.assets.open("youtube_catalog/current.json").use { it.readBytes() }
            }.getOrNull()
            if (installedManifest.exists() || bundledManifest != null) {
                fun read(path: String): ByteArray = if (installedManifest.exists()) {
                    File(local, path).readBytes()
                } else {
                    context.assets.open("youtube_catalog/$path").use { it.readBytes() }
                }
                val manifestBytes = if (installedManifest.exists()) installedManifest.readBytes() else requireNotNull(bundledManifest)
                return YouTubeCatalog.readGeneration(manifestBytes, ::read)
            }
            // A reviewed generation can be installed in filesDir; otherwise use bundled v2 assets.
            // No search/legacy JSON is ever interpreted as independently approved footage.
            val v2Local = File(context.filesDir, "curation_v2")
            fun read(path: String): ByteArray = if (File(v2Local, "current.json").exists()) {
                File(v2Local, path).readBytes()
            } else {
                context.assets.open("curation_v2/$path").use { it.readBytes() }
            }
            val manifest = Json.parseToJsonElement(read("current.json").toString(Charsets.UTF_8)).jsonObject
            val generation = manifest.getValue("generation").jsonPrimitive.content
            require(generation.matches(Regex("[a-f0-9]{64}")))
            val bytes = read("$generation/catalog.json")
            val compressed = read("$generation/catalog.gzip")
            require(ApprovedCatalog.sha256(bytes) == generation && generation == manifest.getValue("json_sha256").jsonPrimitive.content)
            require(ApprovedCatalog.sha256(compressed) == manifest.getValue("gzip_sha256").jsonPrimitive.content)
            require(GZIPInputStream(compressed.inputStream()).use { it.readBytes() }.contentEquals(bytes))
            return ApprovedCatalog.parse(bytes)
        }

        private suspend fun loadLegacySeenFromContext(context: Context): List<String> =
            if (context.getDatabasePath("youtube_cache.db").exists()) {
                val old = com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase.getInstance(context)
                old.youtubeWatchHistoryDao().allRetainedVideoIds() +
                    old.youtubeCacheDao().getAll()
                        .filter { it.lastPlayedAt > 0 || it.consumedSegmentsMask != 0L }
                        .map { it.videoId }
            } else {
                emptyList()
            }
    }
}
