package com.neilturner.aerialviews.providers.curated

import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

/** Only disposable emulator fixtures; no account, streaming request, or production approval. */
@RunWith(AndroidJUnit4::class)
class PlaybackExecutionTest {
    private fun fixture(test: suspend (CuratedRepository, CuratedDao) -> Unit) =
        runBlocking<Unit> {
            val context = InstrumentationRegistry.getInstrumentation().targetContext
            val db = CuratedDatabase.get(context)
            val prefs = androidx.preference.PreferenceManager.getDefaultSharedPreferences(context)
            val saved = prefs.all.toMap()
            CuratedRepository.resetTestState()
            db.clearAllTables()
            prefs.edit().clear().commit()
            YouTubeVideoPrefs.enabled = true
            YouTubeVideoPrefs.approvedOnly = false
            YouTubeVideoPrefs.shuffle = false
            com.neilturner.aerialviews.models.prefs.GeneralPrefs.shuffleVideos = false
            YouTubeVideoPrefs.setApprovedThemes(FootagePolicy.themes)
            YouTubeVideoPrefs.playbackLengthMode = "segment"
            YouTubeVideoPrefs.playbackMaxMinutes = 8
            StreamingCatalogFixtures.install(context, listOf(StreamingCatalogFixtures.row(start = 3_700_000, end = 39_700_000)))
            try {
                test(CuratedRepository.get(context), db.dao())
            } finally {
                CuratedRepository.resetTestState()
                StreamingCatalogFixtures.remove(context)
                db.clearAllTables()
                val edit = prefs.edit().clear()
                for ((key, value) in saved) {
                    when (value) {
                        is String -> edit.putString(key, value)
                        is Boolean -> edit.putBoolean(key, value)
                        is Int -> edit.putInt(key, value)
                        is Long -> edit.putLong(key, value)
                        is Float -> edit.putFloat(key, value)
                    }
                }
                edit.commit()
            }
        }

    @Test fun skipReleasesUnusedHoursButRenderedTimestampSpanNeverReturns() =
        fixture { repo, dao ->
            val media = repo.playlist().single()
            assertEquals(480000L, media.metadata.approvedEndMs - media.metadata.approvedStartMs)
            val id = repo.reserve(media)
            assertEquals(480000L, dao.executions().single().sourceEndMs - dao.executions().single().sourceStartMs)
            repo.arm(id)
            repo.rendered(id, media, 0)
            repo.rendered(id, media, 42000)
            repo.progress(id, 42000, close = true)
            assertEquals("CLOSED", dao.execution(id)!!.status)
            assertTrue(dao.ledger().isEmpty()) // No new whole-island reservation.
            assertEquals(
                3_743_000L,
                repo
                    .playlist()
                    .single()
                    .metadata.approvedStartMs,
            )
            assertEquals(35_957_000L, repo.statistics().unseenMs)
        }

    @Test fun forwardSeekStoresTwoDisjointSpansAndPreservesTheSkippedGap() =
        fixture { repo, dao ->
            val media = repo.playlist().single()
            val id = repo.reserve(media)
            repo.arm(id)
            repo.rendered(id, media, 0)
            repo.progress(id, 10000, discontinuity = true)
            repo.rendered(id, media, 240000)
            repo.progress(id, 250000, close = true)
            val spans = dao.watched()
            assertTrue(spans.none { it.sourceStartMs < 3_800_000 && it.sourceEndMs > 3_800_000 })
            assertEquals(
                3_711_000L,
                repo
                    .playlist()
                    .single()
                    .metadata.approvedStartMs,
            )
            assertEquals(
                3_940_000L,
                repo
                    .playlist()
                    .single()
                    .metadata.approvedEndMs,
            )
        }

    @Test fun interruptionQuarantinesOnlyArmedPortionAndUnarmedReservationIsRecoverable() =
        fixture { repo, dao ->
            val first = repo.playlist().single()
            val armed = repo.reserve(first)
            repo.arm(armed)
            repo.rendered(armed, first, 0)
            val next = repo.playlist().single()
            val unarmed = repo.reserve(next)
            dao.recover("NEW_PROCESS")
            assertEquals("UNCERTAIN", dao.execution(armed)!!.status)
            assertEquals("CLOSED", dao.execution(unarmed)!!.status)
            assertEquals(
                first.metadata.approvedEndMs,
                repo
                    .playlist()
                    .single()
                    .metadata.approvedStartMs,
            )
        }

    @Test fun legacyReviewModeIsExplicitAndVerifiedModeNeverPromotesIt() =
        fixture { repo, _ ->
            assertEquals(0L, repo.statistics().verifiedMs)
            assertTrue(repo.playlist().isNotEmpty())
            YouTubeVideoPrefs.approvedOnly = true
            assertTrue(repo.playlist().isEmpty())
            assertTrue(repo.unavailableMessage().contains("awaiting review"))
        }

    @Test fun writerDrainsCapturedFinalizationAfterRendererScopeEnds() =
        fixture { repo, dao ->
            val media = repo.playlist().single()
            val id = repo.reserve(media)
            repo.arm(id)
            val writer = PlaybackHistoryQueue(repo)
            writer.record(id, 0)
            writer.record(id, 1000)
            val complete = writer.record(id, 42000, close = true)
            writer.finish()
            complete.await()
            assertEquals("CLOSED", dao.execution(id)!!.status)
            assertEquals(1, dao.watched().size) // Continuous checkpoints compact; seeks never do.
            assertEquals(3_743_000L, dao.watched().single().sourceEndMs)
            repo.progress(id, 400000) // A delayed callback cannot mutate a closed execution.
            assertEquals(3_743_000L, dao.watched().single().sourceEndMs)
        }

    @Test fun rendererErrorWithLostPositionCannotReleaseAnArmedPortionOrBanItsWholeSource() =
        fixture { repo, dao ->
            val media = repo.playlist().single()
            val id = repo.reserve(media)
            repo.arm(id)
            val writer = PlaybackHistoryQueue(repo)
            writer.record(id, 0)
            writer.record(id, 42000)
            writer.record(id, 0, uncertain = true).await() // Renderer error reset its clock.
            writer.record(id, 0, close = true).await() // A later stop callback must not release it.
            writer.finish()
            assertEquals("UNCERTAIN", dao.execution(id)!!.status)
            assertEquals(
                media.metadata.approvedEndMs,
                repo
                    .playlist()
                    .single()
                    .metadata.approvedStartMs,
            )
        }

    @Test fun atomicReservationPreventsConcurrentOverlappingSelections() =
        fixture { repo, dao ->
            val selected = repo.playlist().single()
            val outcomes =
                kotlinx.coroutines.coroutineScope {
                    listOf(
                        async { runCatching { repo.reserve(selected) } },
                        async { runCatching { repo.reserve(selected) } },
                    ).map { it.await() }
                }
            assertEquals(1, outcomes.count { it.isSuccess })
            assertEquals(1, dao.executions().size)
        }
}
