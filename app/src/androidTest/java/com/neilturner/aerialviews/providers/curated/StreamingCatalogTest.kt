package com.neilturner.aerialviews.providers.curated

import androidx.preference.PreferenceManager
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase
import com.neilturner.aerialviews.testing.YouTubeInstrumentationFixtures
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class StreamingCatalogTest {
    @Test fun playbackFixturesRejectMalformedIdsBeforeInstallation() {
        for (id in listOf("soaktv0001", "playable0001", "soaktv!0001")) {
            assertThrows(IllegalArgumentException::class.java) { StreamingCatalogFixtures.row(videoId = id) }
        }
        assertEquals("soaktv_0001", StreamingCatalogFixtures.row(videoId = "soaktv_0001").getString("videoId"))
    }

    @Test fun bundledManifestContainsReviewedSegments() {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val manifestBytes = context.assets.open("youtube_catalog/current.json").use { it.readBytes() }
        val manifestEntries = JSONObject(manifestBytes.toString(Charsets.UTF_8)).getInt("entries")
        val catalog =
            YouTubeCatalog.readGeneration(manifestBytes) {
                context.assets.open("youtube_catalog/$it").use { input -> input.readBytes() }
            }
        assertTrue(catalog.segments.isNotEmpty())
        assertEquals(manifestEntries, catalog.segments.size)
        assertTrue(catalog.sources.isNotEmpty())
        assertTrue(catalog.segments.none { it.sourceId == "youtube:1TWTnQJ32W4" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:rI9x6DvOaao" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:C9hk5IRZuMk" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:MnGxrw1Offo" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:UuG1xQtw_yA" })
        assertTrue(catalog.segments.none { it.sourceId == "youtube:taejLFZUNnc" })
        assertTrue(catalog.segments.all { it.auditStatus == "REVIEWED_SEGMENT" })
        assertTrue(catalog.segments.all { it.endMs - it.startMs >= 180_000L })
    }

    @Test fun checksumAndGzipEqualityRejectCorruptOrMixedGenerations() {
        val files = StreamingCatalogFixtures.generation(listOf(StreamingCatalogFixtures.row()))
        assertEquals(1, YouTubeCatalog.readGeneration(files.getValue("current.json"), files::getValue).segments.size)
        val badGeneration =
            JSONObject(
                files.getValue("current.json").toString(Charsets.UTF_8),
            ).put("generation", "a".repeat(64)).toString().toByteArray()
        assertThrows(Exception::class.java) {
            YouTubeCatalog.readGeneration(badGeneration) {
                files.getValue(
                    it.replace("a".repeat(64), JSONObject(files.getValue("current.json").toString(Charsets.UTF_8)).getString("generation")),
                )
            }
        }
        val zipName = files.keys.single { it.endsWith("catalog.gzip") }
        val mixed =
            files.toMutableMap().also {
                it[zipName] =
                    StreamingCatalogFixtures.generation(emptyList()).values.first { value -> value.size > 1 && value[0] == 31.toByte() }
            }
        // Matching compressed hash alone must not allow a different decompressed payload.
        val manifest =
            JSONObject(
                files.getValue("current.json").toString(Charsets.UTF_8),
            ).put("gzip_sha256", ApprovedCatalog.sha256(mixed.getValue(zipName)))
        assertThrows(
            IllegalArgumentException::class.java,
        ) { YouTubeCatalog.readGeneration(manifest.toString().toByteArray(), mixed::getValue) }
    }

    @Test fun parserRequiresExactFieldsIntegerBoundsAndThreeMinuteNewWindows() {
        for (row in listOf(
            StreamingCatalogFixtures.row(end = 180000),
            StreamingCatalogFixtures.row().put("startMs", 1000.5),
            StreamingCatalogFixtures.row().apply { remove("title") },
            StreamingCatalogFixtures.row().put("theme", "INVALID"),
        )) {
            assertThrows(Exception::class.java) { YouTubeCatalog.parse(JSONArray(listOf(row)).toString().toByteArray()) }
        }
        val rows =
            listOf(
                StreamingCatalogFixtures.row(start = 3700000, end = 4000000),
                StreamingCatalogFixtures.row(start = 4300000, end = 4600000, theme = "OCEAN_BEACH"),
            )
        val catalog = YouTubeCatalog.parse(JSONArray(rows).toString().toByteArray())
        assertEquals(1, catalog.sources.size)
        assertEquals(2, catalog.segments.size)
        assertNotEquals(catalog.segments[0].segmentId, catalog.segments[1].segmentId)
    }

    @Test fun youtubeIdentityAndSiblingIntervalRemainPlayableDespiteLegacySeenId() =
        runBlocking<Unit> {
            val context = InstrumentationRegistry.getInstrumentation().targetContext
            val db = CuratedDatabase.get(context)
            val old = YouTubeCacheDatabase.getInstance(context)
            val prefs = PreferenceManager.getDefaultSharedPreferences(context)
            YouTubeInstrumentationFixtures.resetAppState(context, old, prefs)
            db.clearAllTables()
            try {
                YouTubeInstrumentationFixtures.configureYouTubeOnlyPlayback(context, prefs)
                YouTubeVideoPrefs.setApprovedThemes(FootagePolicy.themes)
                val rows = listOf(StreamingCatalogFixtures.row(), StreamingCatalogFixtures.row(start = 601000, end = 901000))
                StreamingCatalogFixtures.install(context, rows)
                db.dao().legacySeen(listOf(LegacySeenSource("ABCDEFGHIJK")))
                val repo = CuratedRepository.get(context)
                YouTubeVideoPrefs.playbackMaxMinutes = 8
                val playlist = repo.playlist().sortedBy { it.metadata.approvedStartMs }
                assertEquals(2, playlist.size)
                assertTrue(playlist.all { it.source == AerialMediaSource.YOUTUBE && it.metadata.exif.description == "ABCDEFGHIJK" })
                YouTubeVideoPrefs.playbackMaxMinutes = 8
                val reservation = repo.reserve(playlist.first())
                repo.arm(reservation)
                repo.rendered(reservation, playlist.first(), 2500)
                assertEquals(
                    3500L,
                    db
                        .dao()
                        .watched()
                        .single()
                        .sourceStartMs,
                )
                // Re-theme/re-title and reload the catalog without resetting the same footage history.
                StreamingCatalogFixtures.install(
                    context,
                    rows.map {
                        JSONObject(it.toString()).put("theme", "OCEAN_BEACH").put("title", "SYNTHETIC RETHEME")
                    },
                )
                YouTubeVideoPrefs.setApprovedThemes(setOf("OCEAN_BEACH"))
                val remaining = repo.playlist()
                assertEquals(1, remaining.size)
                assertEquals(601000L, remaining.single().metadata.approvedStartMs)
                assertThrows(FootageUnavailable::class.java) { runBlocking { repo.reserve(playlist.first()) } }
                repo.reserve(remaining.single())
                assertTrue(repo.playlist().isEmpty())
            } finally {
                StreamingCatalogFixtures.remove(context)
                db.clearAllTables()
                YouTubeInstrumentationFixtures.resetAppState(context, old, prefs)
            }
        }
}
