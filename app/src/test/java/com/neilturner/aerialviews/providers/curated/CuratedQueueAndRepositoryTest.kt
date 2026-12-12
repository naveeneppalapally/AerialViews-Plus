package com.neilturner.aerialviews.providers.curated

import android.net.Uri
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.runTest
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNotEquals
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

class CuratedQueueAndRepositoryTest {
    private fun fakeUri(url: String): Uri =
        mockk<Uri>(relaxed = true) {
            every { this@mockk.toString() } returns url
        }

    private fun makeCatalog(): ApprovedCatalog {
        val srcA =
            ApprovedSource(
                "youtube:AAAAAAAAAAA",
                "youtube:AAAAAAAAAAA",
                "https://www.youtube.com/watch?v=AAAAAAAAAAA",
                "Forest 10h",
                "YouTube",
                20_000_000L,
                "AAAAAAAAAAA",
            )
        val srcB =
            ApprovedSource(
                "youtube:BBBBBBBBBBB",
                "youtube:BBBBBBBBBBB",
                "https://www.youtube.com/watch?v=BBBBBBBBBBB",
                "Ocean 1h",
                "YouTube",
                5_000_000L,
                "BBBBBBBBBBB",
            )
        val srcC =
            ApprovedSource(
                "youtube:CCCCCCCCCCC",
                "youtube:CCCCCCCCCCC",
                "https://www.youtube.com/watch?v=CCCCCCCCCCC",
                "Space 1h",
                "YouTube",
                5_000_000L,
                "CCCCCCCCCCC",
            )
        val segments =
            listOf(
                ApprovedSegment(
                    "seg_a1",
                    srcA.sourceId,
                    srcA.revision,
                    0L,
                    300_000L,
                    srcA.sourceId,
                    0L,
                    300_000L,
                    "FOREST",
                    auditStatus = "REVIEWED_SEGMENT",
                    evidenceIdentity = "ev1",
                ),
                ApprovedSegment(
                    "seg_a2",
                    srcA.sourceId,
                    srcA.revision,
                    3_600_000L,
                    3_900_000L,
                    srcA.sourceId,
                    3_600_000L,
                    3_900_000L,
                    "FOREST",
                    auditStatus = "REVIEWED_SEGMENT",
                    evidenceIdentity = "ev1",
                ),
                ApprovedSegment(
                    "seg_a3",
                    srcA.sourceId,
                    srcA.revision,
                    7_200_000L,
                    7_500_000L,
                    srcA.sourceId,
                    7_200_000L,
                    7_500_000L,
                    "FOREST",
                    auditStatus = "REVIEWED_SEGMENT",
                    evidenceIdentity = "ev1",
                ),
                ApprovedSegment(
                    "seg_b1",
                    srcB.sourceId,
                    srcB.revision,
                    0L,
                    300_000L,
                    srcB.sourceId,
                    0L,
                    300_000L,
                    "OCEAN_BEACH",
                    auditStatus = "REVIEWED_SEGMENT",
                    evidenceIdentity = "ev1",
                ),
                ApprovedSegment(
                    "seg_c1",
                    srcC.sourceId,
                    srcC.revision,
                    0L,
                    300_000L,
                    srcC.sourceId,
                    0L,
                    300_000L,
                    "SPACE",
                    auditStatus = "REVIEWED_SEGMENT",
                    evidenceIdentity = "ev1",
                ),
            )
        return ApprovedCatalog(listOf(srcA, srcB, srcC), segments, emptySet())
    }

    private fun defaultPrefs(
        strictNoRepeat: Boolean = false,
        shuffle: Boolean = false,
    ) = CuratedRepository.PrefsSnapshot(
        enabled = true,
        approvedOnly = true,
        approvedThemes = FootagePolicy.themes,
        playbackLengthMode = "segment",
        playbackMaxMinutes = 8,
        shuffle = shuffle,
        strictNoRepeat = strictNoRepeat,
        quality = "2160p",
    )

    private fun createRepo(
        dao: FakeCuratedDao,
        catalog: ApprovedCatalog = makeCatalog(),
        clock: () -> Long,
        strictNoRepeat: () -> Boolean = { false },
        shuffle: () -> Boolean = { false },
    ): CuratedRepository =
        CuratedRepository(
            context = null,
            dao = dao,
            transactionRunner = { block -> block() },
            catalogLoader = { catalog },
            legacySeenLoader = { emptyList() },
            prefsProvider = { defaultPrefs(strictNoRepeat = strictNoRepeat(), shuffle = shuffle()) },
            clockMs = clock,
            uriParser = ::fakeUri,
        )

    @Test
    fun `source video diversity interleaves multi-segment sources instead of clustering`() =
        runTest {
            val dao = FakeCuratedDao()
            var now = 1_000L
            val repo = createRepo(dao, clock = { now })

            val playlist = repo.playlist()
            assertEquals(5, playlist.size)
            val firstThreeSources = playlist.take(3).map { it.metadata.exif.description }.toSet()
            assertEquals(setOf("AAAAAAAAAAA", "BBBBBBBBBBB", "CCCCCCCCCCC"), firstThreeSources)
            // First 3 items are one per source, so A does not play back-to-back in the first 4 items.
            assertNotEquals(playlist[0].metadata.exif.description, playlist[1].metadata.exif.description)
            assertNotEquals(playlist[1].metadata.exif.description, playlist[2].metadata.exif.description)
        }

    @Test
    fun `unseen segments play first and completed catalog cycles least-recently-played without EXHAUSTED`() =
        runTest {
            val dao = FakeCuratedDao()
            var now = 10_000L
            val repo = createRepo(dao, clock = { now })

            val initial = repo.playlist()
            assertEquals(5, initial.size)

            // Watch all 5 segments in order; verify each watch updates history and unseen shrinks.
            val watchedOrder = mutableListOf<String>()
            for (item in initial) {
                val resId = repo.reserve(item)
                repo.arm(resId)
                now += 1_000L
                // Simulate onRenderedFirstFrame (0ms), mid-playback checkpoint, and end-of-segment close.
                repo.progress(resId, 0L, rendered = true)
                repo.progress(resId, 150_000L, rendered = true)
                repo.progress(resId, 300_000L, close = true, rendered = true)
                watchedOrder += item.metadata.approvedSegmentId
                now += 1_000L
            }

            // All 5 segments were watched, yet default mode cycles cleanly instead of returning empty/EXHAUSTED!
            val cycled = repo.playlist()
            assertEquals(5, cycled.size)
            // First segment watched (earliest lastPlayedAt) must come ahead of the last segment watched.
            val cycledIds = cycled.map { it.metadata.approvedSegmentId }
            assertTrue(cycledIds.indexOf(watchedOrder.first()) < cycledIds.indexOf(watchedOrder.last()))

            // Reserving from the cycled playlist succeeds without FootageUnavailable.
            val nextRes = repo.reserve(cycled.first())
            repo.arm(nextRes)
            repo.progress(nextRes, 0L, rendered = true)
            repo.progress(nextRes, 300_000L, close = true, rendered = true)
        }

    @Test
    fun `reserve wraps cycle seamlessly when all eligible segments were watched`() =
        runTest {
            val dao = FakeCuratedDao()
            var now = 10_000L
            val repo = createRepo(dao, clock = { now })

            val initial = repo.playlist()
            for (item in initial) {
                val resId = repo.reserve(item)
                repo.arm(resId)
                now += 1_000L
                repo.progress(resId, 0L, rendered = true)
                repo.progress(resId, 300_000L, close = true, rendered = true)
            }

            // Simulates ScreenController wrapping around its existing in-memory playlist to item[0].
            val wrappedId = repo.reserve(initial.first())
            assertTrue(wrappedId.isNotBlank())
        }

    @Test
    fun `strict no-repeat mode stops with EXHAUSTED once all segments are watched`() =
        runTest {
            val dao = FakeCuratedDao()
            var now = 10_000L
            val repo = createRepo(dao, clock = { now }, strictNoRepeat = { true })

            val initial = repo.playlist()
            assertEquals(5, initial.size)
            for (item in initial) {
                val resId = repo.reserve(item)
                repo.arm(resId)
                now += 1_000L
                repo.progress(resId, 0L, rendered = true)
                repo.progress(resId, 300_000L, close = true, rendered = true)
            }

            assertTrue(repo.playlist().isEmpty())
            val error =
                assertThrows(FootageUnavailable::class.java) {
                    kotlinx.coroutines.runBlocking { repo.reserve(initial.first()) }
                }
            assertEquals(FootageFailure.EXHAUSTED, error.reason)
        }

    @Test
    fun `abandon before first rendered frame closes reservation without burning segment`() =
        runTest {
            val dao = FakeCuratedDao()
            var now = 10_000L
            val repo = createRepo(dao, clock = { now }, strictNoRepeat = { true })

            val item = repo.playlist().first()
            val resId = repo.reserve(item)
            repo.arm(resId)
            // Failed stream extraction / prepare before onRenderedFirstFrame() calls abandon().
            repo.abandon(resId)

            assertEquals("CLOSED", dao.execution(resId)?.status)
            assertTrue(dao.watched().isEmpty())
            assertTrue(repo.playlist().any { it.metadata.approvedSegmentId == item.metadata.approvedSegmentId })

            // Closing progress(rendered = false) before first frame also closes without burning.
            val resId2 = repo.reserve(item)
            repo.arm(resId2)
            repo.progress(resId2, 0L, close = true, rendered = false)
            assertEquals("CLOSED", dao.execution(resId2)?.status)
            assertTrue(repo.playlist().any { it.metadata.approvedSegmentId == item.metadata.approvedSegmentId })
        }

    @Test
    fun `crashed ARMED and UNCERTAIN reservations expire after TTL`() =
        runTest {
            val dao = FakeCuratedDao()
            var now = 100_000L
            val repo = createRepo(dao, clock = { now }, strictNoRepeat = { true })

            val playlist = repo.playlist()
            val first = playlist.first()
            val armedId = repo.reserve(first)
            repo.arm(armedId)

            // While within TTL, segment is blocked.
            assertTrue(repo.playlist().none { it.metadata.approvedSegmentId == first.metadata.approvedSegmentId })

            // Advance past ARMED_RESERVATION_TTL_MS -> crashed ARMED reservation expires!
            now += CuratedQueuePlanner.ARMED_RESERVATION_TTL_MS + 1_000L
            assertTrue(repo.playlist().any { it.metadata.approvedSegmentId == first.metadata.approvedSegmentId })

            // Verify UNCERTAIN execution also expires after UNCERTAIN_QUARANTINE_TTL_MS.
            val second = playlist[1]
            val uncertainId = repo.reserve(second)
            repo.arm(uncertainId)
            repo.progress(uncertainId, 10_000L, rendered = true) // first frame rendered -> PLAYING
            repo.abandon(uncertainId) // abnormal error mid-playback -> UNCERTAIN
            assertEquals("UNCERTAIN", dao.execution(uncertainId)?.status)

            // Still blocked within UNCERTAIN_QUARANTINE_TTL_MS (even on unseen tail if any).
            val seg2RemainingMs = 300_000L - 11_000L
            assertTrue(seg2RemainingMs >= FootagePolicy.MIN_MS)
            assertTrue(repo.playlist().none { it.metadata.approvedSegmentId == second.metadata.approvedSegmentId })

            now += CuratedQueuePlanner.UNCERTAIN_QUARANTINE_TTL_MS + 1_000L
            assertTrue(repo.playlist().any { it.metadata.approvedSegmentId == second.metadata.approvedSegmentId })
        }

    @Test
    fun `explicit skip consumes remaining tail so next playlist does not replay same segment`() =
        runTest {
            val dao = FakeCuratedDao()
            val now = 40_000_000L
            val repo = createRepo(dao, clock = { now }, strictNoRepeat = { false })

            val initial = repo.playlist()
            assertEquals(5, initial.size)
            val skippedItem = initial.first()

            val resId = repo.reserve(skippedItem)
            repo.arm(resId)
            repo.progress(resId, 0L, rendered = true)
            repo.progress(resId, 15_000L, close = true, rendered = true, skipped = true)

            val nextPlaylist = repo.playlist()
            assertEquals(4, nextPlaylist.size)
            assertTrue(nextPlaylist.none { it.metadata.approvedSegmentId == skippedItem.metadata.approvedSegmentId })
            assertNotEquals(skippedItem.metadata.approvedSegmentId, nextPlaylist.first().metadata.approvedSegmentId)
        }

    @Test
    fun `shuffled multi-hour segment picks random slice and reserve honors chosen slice`() =
        runTest {
            val src =
                ApprovedSource(
                    "youtube:LONG3HOURS1",
                    "youtube:LONG3HOURS1",
                    "https://www.youtube.com/watch?v=LONG3HOURS1",
                    "Alps 3h",
                    "YouTube",
                    12_000_000L,
                    "LONG3HOURS1",
                )
            val longSeg =
                ApprovedSegment(
                    "seg_long",
                    src.sourceId,
                    src.revision,
                    15_000L,
                    10_815_000L,
                    src.sourceId,
                    15_000L,
                    10_815_000L,
                    "SNOW_MOUNTAINS",
                    auditStatus = "REVIEWED_SEGMENT",
                    evidenceIdentity = "ev1",
                )
            val longCatalog = ApprovedCatalog(listOf(src), listOf(longSeg), emptySet())
            val dao = FakeCuratedDao()
            val now = 50_000_000L
            val repo = createRepo(dao, catalog = longCatalog, clock = { now }, shuffle = { true })

            val chosenStarts = mutableSetOf<Long>()
            val items =
                (1..8).map {
                    val item = repo.playlist().single()
                    chosenStarts += item.metadata.approvedStartMs
                    item
                }
            assertTrue(chosenStarts.size > 1)

            val picked = items.first()
            val resId = repo.reserve(picked)
            assertEquals(picked.metadata.approvedStartMs, dao.execution(resId)?.sourceStartMs)
            assertEquals(picked.metadata.approvedEndMs, dao.execution(resId)?.sourceEndMs)
        }

    @Test
    fun recordExternalPlayUpdatesHistoryWithoutConsumingWatchedSpans() =
        runTest {
            val dao = FakeCuratedDao()
            val now = 60_000_000L
            val repo = createRepo(dao, clock = { now })
            repo.playlist()

            repo.recordExternalPlay("seg_a1")
            repo.recordExternalPlay("seg_a1")

            val history = dao.playHistory("seg_a1")
            assertEquals(2, history?.playCount)
            assertEquals(now, history?.lastPlayedAt)
            assertTrue(dao.watched().isEmpty())
        }

    @Test
    fun `category spacing eliminates consecutive winter streaks even when winter dominates`() {
        val candidates =
            (1..40).map { idx ->
                val theme =
                    when {
                        idx <= 16 -> "SNOW_MOUNTAINS"
                        idx <= 24 -> "FOREST"
                        idx <= 32 -> "OCEAN_BEACH"
                        else -> "CITIES"
                    }
                val seg =
                    ApprovedSegment(
                        segmentId = "seg_$idx",
                        sourceId = "youtube:src_$idx",
                        sourceRevision = "youtube:src_$idx",
                        startMs = 0L,
                        endMs = 300_000L,
                        footageId = "youtube:src_$idx",
                        footageStartMs = 0L,
                        footageEndMs = 300_000L,
                        themes = theme,
                        auditStatus = "REVIEWED_SEGMENT",
                        evidenceIdentity = "ev_$idx",
                    )
                seg to FootageInterval(0L, 300_000L)
            }

        val firstThemes = mutableSetOf<String>()
        for (seed in 1..20) {
            val ordered =
                CuratedQueuePlanner.orderWithSourceDiversity(
                    candidates = candidates,
                    historyBySegmentId = emptyMap(),
                    shuffle = true,
                    random = kotlin.random.Random(seed),
                )
            assertEquals(candidates.size, ordered.size)
            val themes = ordered.map { CuratedQueuePlanner.primaryThemeOf(it.segment.themes) }
            firstThemes += themes.first()
            themes.zipWithNext().forEach { (prev, next) ->
                assertNotEquals(prev, next, "Seed $seed produced consecutive identical theme $prev")
            }
        }
        assertTrue(firstThemes.size > 1, "First segment theme should vary across seeds instead of locking to SNOW_MOUNTAINS")
    }

    @Test
    fun `channel spacing avoids consecutive same-channel videos and respects recent playback seeds`() {
        val candidates =
            (1..12).map { idx ->
                val seg =
                    ApprovedSegment(
                        segmentId = "seg_$idx",
                        sourceId = "youtube:src_$idx",
                        sourceRevision = "youtube:src_$idx",
                        startMs = 0L,
                        endMs = 300_000L,
                        footageId = "youtube:src_$idx",
                        footageStartMs = 0L,
                        footageEndMs = 300_000L,
                        themes = if (idx % 2 == 0) "OCEAN_BEACH" else "CITIES,DRONE",
                        auditStatus = "REVIEWED_SEGMENT",
                        evidenceIdentity = "ev_$idx",
                    )
                seg to FootageInterval(0L, 300_000L)
            }
        val creatorBySource =
            (1..12).associate { idx ->
                val creator =
                    when {
                        idx <= 4 -> "Channel Alpha"
                        idx <= 8 -> "Channel Beta"
                        else -> "Channel Gamma"
                    }
                "youtube:src_$idx" to creator
            }
        val recentSeeds =
            listOf(
                CuratedQueuePlanner.RecentPlaybackSeed(
                    primaryTheme = "OCEAN_BEACH",
                    themes = setOf("OCEAN_BEACH", "ANIMALS"),
                    creatorKey = "channel alpha",
                ),
            )

        for (seed in 1..10) {
            val ordered =
                CuratedQueuePlanner.orderWithSourceDiversity(
                    candidates = candidates,
                    historyBySegmentId = emptyMap(),
                    shuffle = true,
                    random = kotlin.random.Random(seed),
                    creatorBySourceId = creatorBySource,
                    recentSeeds = recentSeeds,
                )
            assertEquals(candidates.size, ordered.size)
            val firstTheme = CuratedQueuePlanner.primaryThemeOf(ordered.first().segment.themes)
            val firstCreator = CuratedQueuePlanner.normalizeCreatorKey(creatorBySource.getValue(ordered.first().segment.sourceId))
            assertNotEquals("OCEAN_BEACH", firstTheme, "First pick after rebuild clashed with previous theme")
            assertNotEquals("channel alpha", firstCreator, "First pick after rebuild clashed with previous channel")

            val creators = ordered.map { CuratedQueuePlanner.normalizeCreatorKey(creatorBySource.getValue(it.segment.sourceId)) }
            creators.zipWithNext().forEach { (prev, next) ->
                assertNotEquals(prev, next, "Seed $seed produced back-to-back videos from channel $prev")
            }
        }
    }

    @Test
    fun `invalidatePlayback evicts preloaded stream by CDN uri and forceFresh bypasses cache`() =
        runTest {
            val dao = FakeCuratedDao()
            val repo = createRepo(dao, clock = { 100_000L })
            var calls = 0
            val originalOverride = CuratedRepository.testStreamExtractorOverride
            CuratedRepository.testStreamExtractorOverride =
                object : com.neilturner.aerialviews.providers.youtube.StreamExtractor {
                    override suspend fun extractPlaybackStreams(
                        videoPageUrl: String,
                        preferredQuality: String,
                        preferVideoOnly: Boolean,
                        allowAdaptiveManifests: Boolean,
                        preferAdaptiveManifests: Boolean,
                        preferManifests: Boolean,
                    ): com.neilturner.aerialviews.providers.youtube.YouTubePlaybackUrls {
                        calls += 1
                        return com.neilturner.aerialviews.providers.youtube.YouTubePlaybackUrls(
                            videoUrl = "https://rr$calls---sn.googlevideo.com/videoplayback?id=seg_a1",
                        )
                    }
                }
            try {
                val item = repo.playlist().first { it.metadata.exif.description == "AAAAAAAAAAA" }
                repo.preloadPlayback(item)
                assertEquals(1, calls)
                assertTrue(repo.hasPreloadedStream(item))

                val preloadedResolved = repo.resolvePlayback(item)
                assertEquals(1, calls)
                val cdnUrl = requireNotNull(preloadedResolved.streamUrl)
                assertTrue(repo.hasPreloadedStream(preloadedResolved))

                repo.invalidatePlayback(preloadedResolved)
                assertEquals(false, repo.hasPreloadedStream(item))

                val reResolved = repo.resolvePlayback(item)
                assertEquals(2, calls)
                assertEquals("https://rr2---sn.googlevideo.com/videoplayback?id=seg_a1", reResolved.streamUrl)

                val forced = repo.resolvePlayback(item, forceFresh = true)
                assertEquals(3, calls)
                assertEquals("https://rr3---sn.googlevideo.com/videoplayback?id=seg_a1", forced.streamUrl)
                assertTrue(cdnUrl.contains("rr1---sn.googlevideo.com"))
            } finally {
                CuratedRepository.testStreamExtractorOverride = originalOverride
            }
        }

    private class FakeCuratedDao : CuratedDao {
        private val sourceMap = linkedMapOf<String, ApprovedSource>()
        private val segmentMap = linkedMapOf<String, ApprovedSegment>()
        private val revocationSet = linkedSetOf<String>()
        private val legacySeenSet = linkedSetOf<String>()
        private val executionMap = linkedMapOf<String, PlaybackExecution>()
        private val watchedMap = linkedMapOf<String, WatchedSpan>()
        private val ledgerMap = linkedMapOf<String, FootageReservation>()
        private val historyMap = linkedMapOf<String, SegmentPlayHistory>()
        private val executionsFlow = MutableStateFlow<List<PlaybackExecution>>(emptyList())
        private val watchedFlow = MutableStateFlow(0L)

        override suspend fun sources(rows: List<ApprovedSource>) {
            rows.forEach { sourceMap[it.sourceId] = it }
        }

        override suspend fun segments(rows: List<ApprovedSegment>) {
            rows.forEach { segmentMap[it.segmentId] = it }
        }

        override suspend fun revoke(rows: List<SegmentRevocation>) {
            rows.forEach { revocationSet += it.segmentId }
        }

        override suspend fun revoked(): List<String> = revocationSet.toList()

        override suspend fun legacySeen(rows: List<LegacySeenSource>) {
            rows.forEach { legacySeenSet += it.externalId }
        }

        override suspend fun legacySeenIds(): List<String> = legacySeenSet.toList()

        override suspend fun deactivate() {
            segmentMap.replaceAll { _, seg -> seg.copy(active = false) }
        }

        override suspend fun source(id: String): ApprovedSource? = sourceMap[id]

        override suspend fun allSources(): List<ApprovedSource> = sourceMap.values.toList()

        override suspend fun segment(id: String): ApprovedSegment? = segmentMap[id]?.takeIf { it.active }

        override suspend fun active(): List<ApprovedSegment> = segmentMap.values.filter { it.active }

        override suspend fun execution(row: PlaybackExecution) {
            executionMap[row.executionId] = row
            executionsFlow.value = executionMap.values.toList()
        }

        override suspend fun execution(id: String): PlaybackExecution? = executionMap[id]

        override fun observeExecutions(): Flow<List<PlaybackExecution>> = executionsFlow

        override fun observeWatched(): Flow<Long> = watchedFlow

        override suspend fun executions(): List<PlaybackExecution> = executionMap.values.toList()

        override suspend fun recover(owner: String) {
            executionMap.replaceAll { _, row ->
                if (row.owner != owner && row.status in setOf("RESERVED", "ARMED", "PLAYING")) {
                    val next = if (row.status in setOf("RESERVED", "ARMED")) "CLOSED" else "UNCERTAIN"
                    row.copy(status = next)
                } else {
                    row
                }
            }
            executionsFlow.value = executionMap.values.toList()
        }

        override suspend fun removeExecutions(ids: List<String>) {
            ids.forEach { executionMap.remove(it) }
            executionsFlow.value = executionMap.values.toList()
        }

        override suspend fun removeLedger(ids: List<String>) {
            ids.forEach { ledgerMap.remove(it) }
        }

        override suspend fun upsertPlayHistory(row: SegmentPlayHistory) {
            historyMap[row.segmentId] = row
        }

        override suspend fun playHistory(id: String): SegmentPlayHistory? = historyMap[id]

        override suspend fun allPlayHistory(): List<SegmentPlayHistory> = historyMap.values.toList()

        override suspend fun connectedSpans(
            id: String,
            start: Long,
            end: Long,
        ): List<WatchedSpan> = watchedMap.values.filter { it.executionId == id && it.sourceStartMs <= end && it.sourceEndMs >= start }

        override suspend fun removeSpans(ids: List<String>) {
            ids.forEach { watchedMap.remove(it) }
            watchedFlow.value = watchedMap.size.toLong()
        }

        override suspend fun watched(row: WatchedSpan) {
            watchedMap[row.spanId] = row
            watchedFlow.value = watchedMap.size.toLong()
        }

        override suspend fun watched(): List<WatchedSpan> = watchedMap.values.toList()

        override suspend fun ledger(): List<FootageReservation> = ledgerMap.values.toList()

        override suspend fun reservation(id: String): FootageReservation? = ledgerMap[id]

        override suspend fun reserve(row: FootageReservation) {
            ledgerMap[row.reservationId] = row
        }

        override suspend fun rendered(
            id: String,
            atMs: Long,
        ) {
            val row = ledgerMap[id] ?: return
            val first = if (row.firstRenderedMs < 0) atMs else minOf(row.firstRenderedMs, atMs)
            ledgerMap[id] = row.copy(firstRenderedMs = first, lastRenderedMs = maxOf(row.lastRenderedMs, atMs))
        }
    }
}
