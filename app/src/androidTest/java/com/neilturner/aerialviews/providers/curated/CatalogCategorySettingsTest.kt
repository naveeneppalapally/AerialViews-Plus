package com.neilturner.aerialviews.providers.curated

import androidx.preference.Preference
import androidx.preference.PreferenceManager
import androidx.preference.SwitchPreference
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.R
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase
import com.neilturner.aerialviews.testing.YouTubeInstrumentationFixtures
import com.neilturner.aerialviews.ui.MainActivity
import com.neilturner.aerialviews.ui.sources.YouTubeSettingsFragment
import java.io.File
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class CatalogCategorySettingsTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext
    private val preferences = PreferenceManager.getDefaultSharedPreferences(context)

    private fun reset() {
        StreamingCatalogFixtures.remove(context)
        CuratedDatabase.get(context).clearAllTables()
        YouTubeInstrumentationFixtures.resetAppState(context, YouTubeCacheDatabase.getInstance(context), preferences)
        YouTubeInstrumentationFixtures.configureYouTubeOnlyPlayback(context, preferences, 0)
        YouTubeVideoPrefs.approvedTheme = "ALL"
    }

    // Tests only: stage checksum-valid fixtures, then promote manifest last like the cloud publisher.
    private fun promote(rows: List<JSONObject>, replaceDirectory: Boolean = false) {
        val target = File(context.filesDir, "youtube_catalog")
        val root = if (replaceDirectory) File(context.filesDir, "youtube_catalog.staged") else target
        if (replaceDirectory) root.deleteRecursively()
        val files = StreamingCatalogFixtures.generation(rows)
        files.filterKeys { it != "current.json" }.forEach { (path, data) ->
            File(root, path).also { it.parentFile?.mkdirs() }.writeBytes(data)
        }
        val temporary = File(root, "current.tmp")
        temporary.writeBytes(files.getValue("current.json"))
        assertTrue(temporary.renameTo(File(root, "current.json")))
        if (replaceDirectory) {
            val backup = File(context.filesDir, "youtube_catalog.backup")
            backup.deleteRecursively()
            assertTrue(target.renameTo(backup))
            assertTrue(root.renameTo(target))
            backup.deleteRecursively()
        }
    }

    private fun fragment(scenario: ActivityScenario<MainActivity>, action: (YouTubeSettingsFragment) -> Unit) {
        scenario.onActivity { activity ->
            action(activity.supportFragmentManager.findFragmentByTag("catalog-settings") as YouTubeSettingsFragment)
        }
    }

    private fun awaitSummary(scenario: ActivityScenario<MainActivity>, hours: Double, count: Int, enabled: Double) {
        val expected = context.getString(R.string.youtube_catalog_hours_summary, hours, count, enabled)
        awaitText(scenario, expected)
    }

    private fun awaitText(scenario: ActivityScenario<MainActivity>, expected: String) {
        var actual: String? = null
        val deadline = System.nanoTime() + 8_000_000_000L
        while (System.nanoTime() < deadline) {
            fragment(scenario) { actual = it.findPreference<Preference>("yt_cache_count")?.summary?.toString() }
            if (actual == expected) return
            Thread.sleep(50)
        }
        assertEquals(expected, actual)
    }

    @Test fun settingsShowsEightSwitchesAndUpdatesOnToggleManifestPromotionAndRecreation() {
        reset()
        try {
            ActivityScenario.launch(MainActivity::class.java).use { scenario ->
                scenario.onActivity { activity ->
                    activity.supportFragmentManager.beginTransaction()
                        .replace(R.id.container, YouTubeSettingsFragment(), "catalog-settings").commitNow()
                }
                awaitSummary(scenario, 655_265_000 / 3_600_000.0, 48, 655_265_000 / 3_600_000.0)
                val titles = listOf("Nature and Landscapes", "Wildlife and Animals", "Drone and Aerial",
                    "Ocean and Underwater", "Space and Earth", "Cities and Urban", "Weather and Storms", "Winter and Arctic")
                val descriptions = listOf("Forests, mountains, rivers, countryside", "Wildlife documentaries, animal footage",
                    "Aerial footage, drone videos, flyovers", "Ocean waves, underwater, coral reefs",
                    "Earth from space, aurora, night sky", "City skylines, architecture, streets",
                    "Storms, clouds, rain, lightning", "Snow, ice, frozen landscapes")
                fragment(scenario) { settings ->
                    CatalogCategory.entries.forEachIndexed { index, category ->
                        val preference = requireNotNull(settings.findPreference<SwitchPreference>(category.preferenceKey))
                        assertEquals(titles[index], preference.title.toString())
                        assertEquals(descriptions[index], preference.summary.toString())
                        assertTrue(preference.isChecked)
                        assertTrue(preference.isEnabled)
                    }
                }
                val rows = listOf(StreamingCatalogFixtures.row("CITY1234567", 0, 3_600_000, "CITIES"),
                    StreamingCatalogFixtures.row("OCEAN123456", 0, 7_200_000, "OCEAN_BEACH"),
                    StreamingCatalogFixtures.row("TREES123456", 0, 1_800_000, "FOREST"))
                promote(rows) // First install into a previously absent directory while Settings stays open.
                awaitSummary(scenario, 3.5, 3, 3.5)
                fragment(scenario) { it.findPreference<SwitchPreference>("yt_category_cities")!!.isChecked = false }
                awaitSummary(scenario, 3.5, 3, 2.5)
                assertFalse(runBlocking { CuratedRepository.get(context).playlist() }.any { it.metadata.exif.description == "CITY1234567" })
                val oceanOnly = listOf(rows[1])
                promote(oceanOnly) // Atomic current.json replacement under the same directory.
                awaitSummary(scenario, 2.0, 1, 2.0)
                val manifest = File(context.filesDir, "youtube_catalog/current.json")
                val broken = JSONObject(manifest.readText()).put("gzip_sha256", "0".repeat(64))
                manifest.writeText(broken.toString())
                awaitText(scenario, context.getString(R.string.youtube_catalog_count_unavailable))
                promote(oceanOnly)
                awaitSummary(scenario, 2.0, 1, 2.0) // A failed verification does not terminate observation.
                promote(rows, replaceDirectory = true) // Whole generation root replacement also reattaches watchers.
                awaitSummary(scenario, 3.5, 3, 2.5)
                scenario.recreate()
                awaitSummary(scenario, 3.5, 3, 2.5)
                fragment(scenario) { assertFalse(it.findPreference<SwitchPreference>("yt_category_cities")!!.isChecked) }
                fragment(scenario) { settings -> CatalogCategory.entries.forEach { settings.findPreference<SwitchPreference>(it.preferenceKey)!!.isChecked = false } }
                awaitSummary(scenario, 3.5, 3, 0.0)
                assertTrue(runBlocking { CuratedRepository.get(context).playlist() }.isEmpty())
            }
        } finally { reset() }
    }

    @Test fun catalogStatisticsIgnoreWatchedHistoryButPlaylistAndReservationsEnforceCategories() = runBlocking<Unit> {
        reset()
        try {
            val rows = CatalogCategory.entries.mapIndexed { index, category ->
                StreamingCatalogFixtures.row("TEST123456$index", 0, 300_000, category.tags.first())
            }
            promote(rows)
            val repo = CuratedRepository.get(context)
            val initial = repo.statistics()
            assertEquals(8, initial.totalSegments)
            assertEquals(8, initial.enabledSegments)
            val city = repo.playlist().single { it.metadata.exif.description == "TEST1234565" }
            YouTubeVideoPrefs.categoryCities = false
            assertThrows(FootageUnavailable::class.java) { runBlocking { repo.reserve(city) } }
            assertEquals(7, repo.statistics().enabledSegments)
            YouTubeVideoPrefs.categoryCities = true
            repo.reserve(city)
            assertEquals(7, repo.playlist().size)
            assertEquals(initial.totalMs, repo.statistics().totalMs)
            YouTubeVideoPrefs.approvedTheme = "NATURE"
            assertEquals(1, repo.playlist().size)
            assertEquals(initial.totalMs, repo.statistics().totalMs)
        } finally { reset() }
    }
}
