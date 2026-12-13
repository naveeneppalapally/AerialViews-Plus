package com.neilturner.aerialviews.providers.curated

import android.content.Context
import android.net.Uri
import androidx.core.net.toUri
import androidx.room3.withWriteTransaction
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.prefs.GeneralPrefs
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.models.videos.AerialMediaMetadata
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.merge
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.io.File
import java.net.URI
import java.util.UUID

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
        val approvedThemes: Set<String>,
        val playbackLengthMode: String,
        val playbackMaxMinutes: Int,
        val shuffle: Boolean,
        val strictNoRepeat: Boolean,
        val quality: String,
    )

    private val owner = UUID.randomUUID().toString()
    private val importLock = Mutex()
    private var importedIdentity: String? = null
    private var lastCatalogRef: ApprovedCatalog? = null
    private var lastCatalogIdentity: String? = null

    fun historyChanges() = merge(dao.observeExecutions().map { Unit }, dao.observeWatched().map { Unit })

    private data class PreloadedStream(
        val page: String,
        val quality: String,
        val expiresAt: Long,
        val streams: com.neilturner.aerialviews.providers.youtube.YouTubePlaybackUrls,
    )

    private data class InFlightPreload(
        val page: String,
        val quality: String,
        val deferred: CompletableDeferred<com.neilturner.aerialviews.providers.youtube.YouTubePlaybackUrls>,
    )

    @Volatile
    private var preloadedStream: PreloadedStream? = null

    @Volatile
    private var inFlightPreload: InFlightPreload? = null

    @Suppress("UNCHECKED_CAST")
    private suspend fun <T> runInTransaction(block: suspend () -> T): T = transactionRunner { block() } as T

    private suspend fun blockers(nowMs: Long = clockMs()): List<FootageReservation> =
        CuratedQueuePlanner.allBlockers(dao.ledger(), dao.watched(), dao.executions(), nowMs)

    private data class BlockerIndex(
        val bySource: Map<String, List<FootageReservation>>,
        val byFootage: Map<String, List<FootageReservation>>,
    )

    private fun indexBlockers(history: List<FootageReservation>): BlockerIndex {
        if (history.isEmpty()) {
            return BlockerIndex(emptyMap(), emptyMap())
        }
        val bySource = HashMap<String, MutableList<FootageReservation>>()
        val byFootage = HashMap<String, MutableList<FootageReservation>>()
        for (item in history) {
            bySource.getOrPut(item.sourceId) { mutableListOf() } += item
            byFootage.getOrPut(item.footageId) { mutableListOf() } += item
        }
        return BlockerIndex(bySource, byFootage)
    }

    private fun selectedIndexed(
        segment: ApprovedSegment,
        index: BlockerIndex,
        prefs: PrefsSnapshot,
        random: kotlin.random.Random? = null,
    ): FootageInterval? {
        val (minimum, maximum) = durationBounds(segment, prefs)
        val sourceBlockers = index.bySource[segment.sourceId].orEmpty()
        val footageBlockers = index.byFootage[segment.footageId].orEmpty()
        return IntervalPlanner.select(
            IntervalPlanner.availableForSegment(segment, sourceBlockers, footageBlockers),
            maximum,
            minimum,
            random,
        )
    }

    private fun selected(
        segment: ApprovedSegment,
        history: List<FootageReservation>,
        prefs: PrefsSnapshot,
        random: kotlin.random.Random? = null,
    ): FootageInterval? {
        val (minimum, maximum) = durationBounds(segment, prefs)
        return IntervalPlanner.select(IntervalPlanner.available(segment, history), maximum, minimum, random)
    }

    private fun durationBounds(
        segment: ApprovedSegment,
        prefs: PrefsSnapshot,
    ): Pair<Long, Long> {
        val minimum = if (segment.legacyShort && !prefs.approvedOnly) 1L else FootagePolicy.MIN_MS
        val maximum =
            if (prefs.playbackLengthMode == "full") {
                segment.endMs - segment.startMs
            } else {
                maxOf(minimum, prefs.playbackMaxMinutes.toLong() * 60_000)
            }
        return minimum to maximum
    }

    private fun eligible(
        segment: ApprovedSegment,
        prefs: PrefsSnapshot,
    ): Boolean =
        FootagePolicy.eligible(segment, prefs.approvedOnly) &&
            FootagePolicy.matchesThemes(segment, prefs.approvedThemes)

    suspend fun statistics(): CatalogStatistics =
        withContext(Dispatchers.IO) {
            importCatalog()
            val prefs = prefsProvider()
            val now = clockMs()
            val segments = dao.active()
            val blockerIndex = indexBlockers(blockers(now))
            val base = CatalogStatistics.calculate(segments, prefs.approvedThemes, prefs.enabled)
            val enabled =
                segments.filter {
                    prefs.enabled &&
                        FootagePolicy.matchesThemes(it, prefs.approvedThemes) &&
                        FootagePolicy.eligible(it, prefs.approvedOnly)
                }
            base.copy(
                enabledMs = enabled.sumOf { it.endMs - it.startMs },
                enabledSegments = enabled.size,
                verifiedMs = segments.filter { FootagePolicy.eligible(it, true) }.sumOf { it.endMs - it.startMs },
                unseenMs =
                    segments.filter { prefs.enabled && eligible(it, prefs) }.sumOf { segment ->
                        val minWindow = if (segment.legacyShort && !prefs.approvedOnly) 1L else FootagePolicy.MIN_MS
                        val sourceBlockers = blockerIndex.bySource[segment.sourceId].orEmpty()
                        val footageBlockers = blockerIndex.byFootage[segment.footageId].orEmpty()
                        IntervalPlanner
                            .availableForSegment(segment, sourceBlockers, footageBlockers)
                            .filter { it.durationMs >= minWindow }
                            .sumOf { it.durationMs }
                    },
            )
        }

    suspend fun playlist(): List<AerialMedia> =
        withContext(Dispatchers.IO) {
            importCatalog()
            val prefs = prefsProvider()
            val now = clockMs()
            val eligibleSegments = dao.active().filter { eligible(it, prefs) }
            if (eligibleSegments.isEmpty()) return@withContext emptyList()

            val ledger = dao.ledger()
            val watched = dao.watched()
            val executions = dao.executions()
            val selectionRandom = if (prefs.shuffle) kotlin.random.Random.Default else null
            var history = CuratedQueuePlanner.allBlockers(ledger, watched, executions, now)
            var blockerIndex = indexBlockers(history)
            var candidates =
                eligibleSegments.mapNotNull { segment ->
                    selectedIndexed(segment, blockerIndex, prefs, selectionRandom)?.let { segment to it }
                }

            if (candidates.isEmpty() && !prefs.strictNoRepeat) {
                runInTransaction {
                    val freshNow = clockMs()
                    val freshLedger = dao.ledger()
                    val freshWatched = dao.watched()
                    val freshExecutions = dao.executions()
                    wrapCycle(eligibleSegments, freshLedger, freshWatched, freshExecutions, freshNow)
                }
                history = CuratedQueuePlanner.activeInFlightBlockers(dao.executions(), clockMs())
                blockerIndex = indexBlockers(history)
                candidates =
                    eligibleSegments.mapNotNull { segment ->
                        selectedIndexed(segment, blockerIndex, prefs, selectionRandom)?.let { segment to it }
                    }
            }
            if (candidates.isEmpty()) return@withContext emptyList()

            val sourcesById = dao.allSources().associateBy { it.sourceId }
            val segmentsById = eligibleSegments.associateBy { it.segmentId }
            val allHistory = dao.allPlayHistory()
            val historyBySegmentId = allHistory.associateBy { it.segmentId }
            val allHistoryBySourceId =
                allHistory
                    .groupBy { it.sourceId }
                    .mapValues { (_, rows) -> rows.maxOf { it.lastPlayedAt } }
            val creatorBySourceId = sourcesById.mapValues { (_, src) -> src.creatorName }
            val recentSeeds =
                allHistory
                    .asSequence()
                    .filter { it.lastPlayedAt > 0L }
                    .sortedBy { it.lastPlayedAt }
                    .toList()
                    .takeLast(8)
                    .mapNotNull { row ->
                        val segment = segmentsById[row.segmentId] ?: dao.segment(row.segmentId)
                        val primary = segment?.themes?.let { CuratedQueuePlanner.primaryThemeOf(it) }.orEmpty()
                        val themes = segment?.themes?.let { CuratedQueuePlanner.parsedThemes(it) }.orEmpty()
                        val creator =
                            (sourcesById[row.sourceId] ?: dao.source(row.sourceId))
                                ?.creatorName
                                ?.let { CuratedQueuePlanner.normalizeCreatorKey(it) }
                                .orEmpty()
                        if (primary.isEmpty() && creator.isEmpty()) {
                            null
                        } else {
                            CuratedQueuePlanner.RecentPlaybackSeed(
                                primaryTheme = primary,
                                themes = themes,
                                creatorKey = creator,
                            )
                        }
                    }
            val ordered =
                CuratedQueuePlanner.orderWithSourceDiversity(
                    candidates = candidates,
                    historyBySegmentId = historyBySegmentId,
                    allHistoryBySourceId = allHistoryBySourceId,
                    shuffle = prefs.shuffle,
                    creatorBySourceId = creatorBySourceId,
                    recentSeeds = recentSeeds,
                )

            ordered.map { (segment, interval, _, _) ->
                val source = requireNotNull(sourcesById[segment.sourceId] ?: dao.source(segment.sourceId))
                AerialMedia(
                    uri = uriParser(source.url),
                    source = if (isYouTube(source.url)) AerialMediaSource.YOUTUBE else AerialMediaSource.CUSTOM,
                    metadata =
                        AerialMediaMetadata(
                            shortDescription = source.title,
                            title = source.title,
                            albumName = source.creatorName,
                            approvedSegmentId = segment.segmentId,
                            approvedStartMs = interval.startMs,
                            approvedEndMs = interval.endMs,
                            approvedThemes = segment.themes,
                            approvedEvidenceIdentity = segment.evidenceIdentity,
                            startTimeSeconds = (interval.startMs / 1000).toInt(),
                            endTimeSeconds = (interval.endMs / 1000).toInt(),
                            exif =
                                com.neilturner.aerialviews.models.videos.AerialExifMetadata(
                                    description = source.externalId,
                                    durationSeconds = (source.durationMs / 1000).toInt(),
                                ),
                        ),
                )
            }
        }

    suspend fun unavailableMessage(): String =
        withContext(Dispatchers.IO) {
            importCatalog()
            val prefs = prefsProvider()
            val now = clockMs()
            val rows = dao.active()
            val activeExecutions = dao.executions().filter { CuratedQueuePlanner.isBlockingExecution(it, now) }
            val currentBlockers = blockers(now)
            when {
                prefs.approvedOnly && rows.none { FootagePolicy.eligible(it, true) } -> {
                    "No verified segments installed. The legacy library is awaiting review."
                }

                rows.none { eligible(it, prefs) } -> {
                    "No catalog footage matches the enabled themes and categories."
                }

                rows.filter { eligible(it, prefs) }.any { selected(it, currentBlockers, prefs) != null } -> {
                    "Catalog footage is available, but playback could not be prepared. Check the network and stream extraction."
                }

                activeExecutions.isNotEmpty() -> {
                    "Catalog footage is currently reserved or in use."
                }

                prefs.strictNoRepeat -> {
                    "No eligible unseen footage remains in strict no-repeat mode."
                }

                else -> {
                    "Catalog footage is temporarily unavailable. Try Refresh Now."
                }
            }
        }

    private suspend fun wrapCycle(
        eligibleSegments: List<ApprovedSegment>,
        ledger: List<FootageReservation>,
        watched: List<WatchedSpan>,
        executions: List<PlaybackExecution>,
        nowMs: Long,
    ) {
        val watchedIds =
            watched
                .filter { span ->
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

        val ledgerIds =
            ledger
                .filter { row ->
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

        executions
            .filter { row ->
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
        importLock.withLock {
            val catalog = catalogLoader()
            val identity =
                if (catalog === lastCatalogRef && lastCatalogIdentity != null) {
                    lastCatalogIdentity!!
                } else {
                    val computed =
                        cachedProductionCatalog
                            ?.takeIf { it.catalog === catalog }
                            ?.identity
                            ?: ApprovedCatalog.sha256(catalog.toString().toByteArray())
                    lastCatalogRef = catalog
                    lastCatalogIdentity = computed
                    computed
                }
            val knownImportedIdentity = importedIdentity ?: readPersistedImportedIdentity()
            if (identity != knownImportedIdentity ||
                (catalog.sources.isNotEmpty() && dao.source(catalog.sources.first().sourceId) == null)
            ) {
                withContext(NonCancellable) {
                    importRows(catalog)
                    importedIdentity = identity
                    writePersistedImportedIdentity(identity)
                }
            } else {
                importedIdentity = identity
            }
        }
    }

    private fun readPersistedImportedIdentity(): String? =
        context
            ?.getSharedPreferences(PREFS_CATALOG_STATE, Context.MODE_PRIVATE)
            ?.getString(KEY_IMPORTED_IDENTITY, null)

    private fun writePersistedImportedIdentity(identity: String) {
        context
            ?.getSharedPreferences(PREFS_CATALOG_STATE, Context.MODE_PRIVATE)
            ?.edit()
            ?.putString(KEY_IMPORTED_IDENTITY, identity)
            ?.apply()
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

    suspend fun reserve(media: AerialMedia): String =
        withContext(Dispatchers.IO) {
            importCatalog()
            val prefs = prefsProvider()
            runInTransaction {
                val now = clockMs()
                val segment =
                    dao.segment(media.metadata.approvedSegmentId)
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
                val (minimum, maximum) = durationBounds(segment, prefs)
                val requested =
                    if (media.metadata.approvedEndMs > media.metadata.approvedStartMs &&
                        media.metadata.approvedStartMs >= segment.startMs &&
                        media.metadata.approvedEndMs <= segment.endMs
                    ) {
                        FootageInterval(media.metadata.approvedStartMs, media.metadata.approvedEndMs)
                    } else {
                        throw FootageUnavailable(FootageFailure.STALE_CATALOG)
                    }

                var available = IntervalPlanner.available(segment, history)
                var fitsRequested =
                    requested.durationMs in minimum..maximum &&
                        available.any { it.startMs <= requested.startMs && requested.endMs <= it.endMs }

                if (!fitsRequested && !prefs.strictNoRepeat) {
                    val eligibleSegments = dao.active().filter { eligible(it, prefs) }
                    if (eligibleSegments.none { selected(it, history, prefs) != null }) {
                        wrapCycle(eligibleSegments, ledger, watched, executions, now)
                        val activeHistory = CuratedQueuePlanner.activeInFlightBlockers(dao.executions(), now)
                        available = IntervalPlanner.available(segment, activeHistory)
                        fitsRequested = requested.durationMs in minimum..maximum &&
                            available.any { it.startMs <= requested.startMs && requested.endMs <= it.endMs }
                    }
                }

                if (!fitsRequested) {
                    throw FootageUnavailable(
                        if (prefs.strictNoRepeat) FootageFailure.EXHAUSTED else FootageFailure.RESERVED,
                    )
                }
                val chosen = requested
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
    suspend fun executionValid(id: String): Boolean =
        withContext(Dispatchers.IO) {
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

    suspend fun arm(id: String) =
        withContext(Dispatchers.IO) {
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

    private suspend fun recordSpan(
        row: PlaybackExecution,
        start: Long,
        end: Long,
    ) {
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

    private suspend fun recordPlayHistory(
        row: PlaybackExecution,
        nowMs: Long,
    ) {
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
        skipped: Boolean = false,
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
            if (rendered && close && skipped && duration > 0L) {
                // Consume the entire reserved segment portion on explicit user skip so pressing Next
                // does not immediately re-offer the leftover tail of the same segment.
                recordSpan(row, 0L, duration)
            } else if (rendered && row.cursorMs >= 0 && position >= row.cursorMs) {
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
            val nextStatus =
                when {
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

    suspend fun abandon(id: String) =
        withContext(Dispatchers.IO) {
            runInTransaction {
                val row = dao.execution(id) ?: return@runInTransaction
                if (row.owner == owner && row.status != "CLOSED") {
                    val nextStatus = if (row.status == "RESERVED" || row.status == "ARMED") "CLOSED" else "UNCERTAIN"
                    dao.execution(row.copy(status = nextStatus, updatedAt = clockMs()))
                }
            }
        }

    /** Records segment play history for external hosts (e.g. Projectivy) without consuming WatchedSpan. */
    suspend fun recordExternalPlay(segmentId: String) =
        withContext(Dispatchers.IO) {
            if (segmentId.isBlank()) return@withContext
            importCatalog()
            runInTransaction {
                val segment = dao.segment(segmentId) ?: return@runInTransaction
                val existing = dao.playHistory(segment.segmentId)
                dao.upsertPlayHistory(
                    SegmentPlayHistory(
                        segmentId = segment.segmentId,
                        sourceId = segment.sourceId,
                        lastPlayedAt = clockMs(),
                        playCount = (existing?.playCount ?: 0) + 1,
                    ),
                )
            }
        }

    private suspend fun extractStreams(
        page: String,
        quality: String,
        extractor: com.neilturner.aerialviews.providers.youtube.StreamExtractor,
    ): com.neilturner.aerialviews.providers.youtube.YouTubePlaybackUrls =
        extractor.extractPlaybackStreams(
            videoPageUrl = page,
            preferredQuality = quality,
            preferVideoOnly = true,
            allowAdaptiveManifests = true,
            preferAdaptiveManifests = false,
            preferManifests = true,
        )

    suspend fun resolvePlayback(
        media: AerialMedia,
        extractor: com.neilturner.aerialviews.providers.youtube.StreamExtractor =
            testStreamExtractorOverride
                ?: com.neilturner.aerialviews.providers.youtube
                    .NewPipeStreamExtractor(requireNotNull(context)),
        forceFresh: Boolean = false,
    ): AerialMedia =
        withContext(Dispatchers.IO) {
            if (media.source != AerialMediaSource.YOUTUBE || !isYouTube(media.uri.toString())) return@withContext media
            val page = media.uri.toString()
            val quality = prefsProvider().quality
            // Match the established screensaver path: adaptive manifests first, then high-bitrate
            // video-only renditions with separately merged audio. The player enforces the quality cap.
            val cached =
                if (forceFresh) {
                    null
                } else {
                    preloadedStream
                        ?.takeIf {
                            it.page == page && it.quality == quality &&
                                clockMs() < it.expiresAt
                        }?.streams
                }
            val streams =
                cached
                    ?: (
                        if (forceFresh) {
                            null
                        } else {
                            inFlightPreload
                                ?.takeIf { it.page == page && it.quality == quality }
                                ?.let { pending -> runCatching { pending.deferred.await() }.getOrNull() }
                        }
                    )
                    ?: extractStreams(page, quality, extractor)
            media.copy(uri = uriParser(streams.videoUrl), streamUrl = streams.videoUrl, audioStreamUrl = streams.audioUrl)
        }

    suspend fun preloadPlayback(
        media: AerialMedia,
        extractor: com.neilturner.aerialviews.providers.youtube.StreamExtractor =
            testStreamExtractorOverride
                ?: com.neilturner.aerialviews.providers.youtube
                    .NewPipeStreamExtractor(requireNotNull(context)),
    ) {
        if (media.source != AerialMediaSource.YOUTUBE || !isYouTube(media.uri.toString())) return
        val page = media.uri.toString()
        val quality = prefsProvider().quality
        if (preloadedStream?.let {
                it.page == page && it.quality == quality &&
                    clockMs() < it.expiresAt
            } == true
        ) {
            return
        }
        val deferred = CompletableDeferred<com.neilturner.aerialviews.providers.youtube.YouTubePlaybackUrls>()
        val flight = InFlightPreload(page, quality, deferred)
        inFlightPreload = flight
        try {
            val urls = extractStreams(page, quality, extractor)
            deferred.complete(urls)
            if (prefsProvider().quality != quality) return
            // YouTube stream URLs stay valid for ~5-6 hours; retain across an 8+ minute segment
            // so pressing Next minutes later does not trigger a cold extraction.
            preloadedStream =
                PreloadedStream(
                    page = page,
                    quality = quality,
                    expiresAt = clockMs() + PRELOADED_STREAM_TTL_MS,
                    streams = urls,
                )
        } catch (cancelled: CancellationException) {
            deferred.cancel(cancelled)
            throw cancelled
        } catch (error: Exception) {
            deferred.completeExceptionally(error)
            throw error
        } finally {
            if (inFlightPreload === flight) {
                inFlightPreload = null
            }
        }
    }

    fun hasPreloadedStream(media: AerialMedia): Boolean {
        val current = preloadedStream ?: return false
        val page = media.uri.toString()
        val quality = prefsProvider().quality
        if (current.quality != quality) return false
        val videoKey =
            com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
                .normalizeVideoKey(
                    media.metadata.exif.description
                        .orEmpty(),
                )
                ?: com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
                    .normalizeVideoKey(page)
        val preloadKey =
            com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
                .normalizeVideoKey(current.page)
        return current.page == page ||
            current.streams.videoUrl == page ||
            (videoKey != null && videoKey == preloadKey)
    }

    fun invalidatePlayback(media: AerialMedia) {
        val current = preloadedStream ?: return
        val page = media.uri.toString()
        val videoKey =
            com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
                .normalizeVideoKey(
                    media.metadata.exif.description
                        .orEmpty(),
                )
                ?: com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
                    .normalizeVideoKey(page)
        val preloadKey =
            com.neilturner.aerialviews.providers.youtube.YouTubeThrottling
                .normalizeVideoKey(current.page)
        if (current.page == page ||
            current.streams.videoUrl == page ||
            (videoKey != null && videoKey == preloadKey)
        ) {
            preloadedStream = null
        }
    }

    private fun isYouTube(url: String): Boolean {
        val host = runCatching { URI(url).host?.lowercase().orEmpty() }.getOrDefault("")
        return listOf("youtube.com", "youtu.be").any { host == it || host.endsWith(".$it") }
    }

    suspend fun rendered(
        reservationId: String,
        media: AerialMedia,
        localPositionMs: Long,
    ) {
        val row = dao.execution(reservationId) ?: return
        require(
            row.segmentId == media.metadata.approvedSegmentId &&
                row.sourceStartMs == media.metadata.approvedStartMs &&
                row.sourceEndMs == media.metadata.approvedEndMs,
        )
        progress(reservationId, localPositionMs)
    }

    companion object {
        private const val PRELOADED_STREAM_TTL_MS = 3 * 60 * 60_000L
        private const val PREFS_CATALOG_STATE = "curated_catalog_state"
        private const val KEY_IMPORTED_IDENTITY = "imported_identity"

        private class CachedProductionCatalog(
            val manifestBytes: ByteArray,
            val catalog: ApprovedCatalog,
            val identity: String,
        )

        @Volatile
        private var cachedProductionCatalog: CachedProductionCatalog? = null

        @Volatile
        private var instance: CuratedRepository? = null

        @Volatile
        internal var testStreamExtractorOverride: com.neilturner.aerialviews.providers.youtube.StreamExtractor? = null

        internal fun resetTestState() {
            cachedProductionCatalog = null
            testStreamExtractorOverride = null
            instance?.preloadedStream = null
            instance?.inFlightPreload = null
            instance = null
        }

        fun get(context: Context): CuratedRepository =
            instance ?: synchronized(this) {
                instance ?: createProduction(context.applicationContext).also { instance = it }
            }

        private fun createProduction(appContext: Context): CuratedRepository {
            val database = CuratedDatabase.get(appContext)
            return CuratedRepository(
                context = appContext,
                dao = database.dao(),
                transactionRunner = { block -> database.withWriteTransaction { block() } },
                catalogLoader = { loadCatalogFromContext(appContext) },
                legacySeenLoader = { loadLegacySeenFromContext(appContext) },
                prefsProvider = {
                    PrefsSnapshot(
                        enabled = YouTubeVideoPrefs.enabled,
                        approvedOnly = YouTubeVideoPrefs.approvedOnly,
                        approvedThemes = YouTubeVideoPrefs.approvedThemes.toSet(),
                        playbackLengthMode = YouTubeVideoPrefs.playbackLengthMode,
                        playbackMaxMinutes = YouTubeVideoPrefs.playbackMaxMinutes,
                        shuffle = GeneralPrefs.shuffleVideos,
                        strictNoRepeat = YouTubeVideoPrefs.strictNoRepeat,
                        quality = YouTubeVideoPrefs.quality,
                    )
                },
            )
        }

        private fun loadCatalogFromContext(context: Context): ApprovedCatalog =
            synchronized(RemoteCatalogUpdater.CATALOG_FILE_LOCK) {
                val local = File(context.filesDir, "youtube_catalog")
                RemoteCatalogUpdater.recoverInterruptedBackup(context.filesDir)
                val installedManifest = File(local, "current.json")
                if (installedManifest.exists()) {
                    RemoteCatalogUpdater.reconcileBundledCatalogUpgrade(context)
                }
                val read: (String) -> ByteArray =
                    if (installedManifest.exists()) {
                        { path -> File(local, path).readBytes() }
                    } else {
                        { path -> context.assets.open("youtube_catalog/$path").use { it.readBytes() } }
                    }
                val manifestBytes = read("current.json")
                val existing = cachedProductionCatalog
                if (existing != null && existing.manifestBytes.contentEquals(manifestBytes)) {
                    return existing.catalog
                }
                val parsed = YouTubeCatalog.readGeneration(manifestBytes, read)
                val identity = ApprovedCatalog.sha256(manifestBytes)
                cachedProductionCatalog = CachedProductionCatalog(manifestBytes, parsed, identity)
                parsed
            }

        private suspend fun loadLegacySeenFromContext(context: Context): List<String> =
            if (context.getDatabasePath("youtube_cache.db").exists()) {
                val old =
                    com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase
                        .getInstance(context)
                old.youtubeWatchHistoryDao().allRetainedVideoIds() +
                    old
                        .youtubeCacheDao()
                        .getAll()
                        .filter { it.lastPlayedAt > 0 || it.consumedSegmentsMask != 0L }
                        .map { it.videoId }
            } else {
                emptyList()
            }
    }
}
