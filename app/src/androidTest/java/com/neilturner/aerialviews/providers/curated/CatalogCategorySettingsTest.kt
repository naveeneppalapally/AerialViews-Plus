package com.neilturner.aerialviews.providers.curated

import androidx.preference.MultiSelectListPreference
import androidx.preference.Preference
import androidx.preference.PreferenceManager
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.neilturner.aerialviews.R
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase
import com.neilturner.aerialviews.testing.YouTubeInstrumentationFixtures
import com.neilturner.aerialviews.ui.MainActivity
import com.neilturner.aerialviews.ui.sources.YouTubeSettingsFragment
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File

@RunWith(AndroidJUnit4::class)
class CatalogCategorySettingsTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext
    private val preferences = PreferenceManager.getDefaultSharedPreferences(context)

    private fun reset() {
        StreamingCatalogFixtures.remove(context)
        runBlocking { CuratedDatabase.get(context).clearAllTables() }
        YouTubeInstrumentationFixtures.resetAppState(context, YouTubeCacheDatabase.getInstance(context), preferences)
        YouTubeInstrumentationFixtures.configureYouTubeOnlyPlayback(context, preferences)
        YouTubeVideoPrefs.setApprovedThemes(FootagePolicy.themes)
    }

    // Tests only: stage checksum-valid fixtures, then promote manifest last like the cloud publisher.
    private fun promote(
        rows: List<JSONObject>,
        replaceDirectory: Boolean = false,
    ) {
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

    private fun fragment(
        scenario: ActivityScenario<MainActivity>,
        action: (YouTubeSettingsFragment) -> Unit,
    ) {
        scenario.onActivity { activity ->
            action(activity.supportFragmentManager.findFragmentByTag("catalog-settings") as YouTubeSettingsFragment)
        }
    }

    private fun awaitSummary(
        scenario: ActivityScenario<MainActivity>,
        hours: Double,
        count: Int,
        enabled: Double,
    ) {
        val expected = context.getString(R.string.youtube_catalog_hours_summary, hours, count, enabled)
        awaitText(scenario, expected)
    }

    private fun awaitText(
        scenario: ActivityScenario<MainActivity>,
        expected: String,
    ) {
        var actual: String? = null
        val deadline = System.nanoTime() + 8_000_000_000L
        while (System.nanoTime() < deadline) {
            fragment(scenario) { actual = it.findPreference<Preference>("yt_cache_count")?.summary?.toString() }
            if (actual == expected) return
            Thread.sleep(50)
        }
        assertEquals(expected, actual)
    }

    @Test fun settingsShowsMultiSelectThemesAndUpdatesOnChangeManifestPromotionAndRecreation() {
        reset()
        val bundledCatalog =
            YouTubeCatalog.readGeneration(context.assets.open("youtube_catalog/current.json").use { it.readBytes() }) {
                context.assets.open("youtube_catalog/$it").use { input -> input.readBytes() }
            }
        val expectedBundledHours = bundledCatalog.segments.sumOf { it.endMs - it.startMs } / 3_600_000.0
        val expectedBundledCount = bundledCatalog.segments.size
        try {
            ActivityScenario.launch(MainActivity::class.java).use { scenario ->
                scenario.onActivity { activity ->
                    activity.supportFragmentManager
                        .beginTransaction()
                        .replace(R.id.container, YouTubeSettingsFragment(), "catalog-settings")
                        .commitNow()
                }
                awaitSummary(scenario, expectedBundledHours, expectedBundledCount, expectedBundledHours)
                val expectedValues =
                    listOf(
                        "NATURE",
                        "FOREST",
                        "OCEAN_BEACH",
                        "CITIES",
                        "SPACE",
                        "ANIMALS",
                        "DRONE",
                        "SNOW_MOUNTAINS",
                        "WEATHER",
                        "OTHER",
                    )
                fragment(scenario) { settings ->
                    val preference = requireNotNull(settings.findPreference<MultiSelectListPreference>("approved_themes"))
                    assertEquals(expectedValues, preference.entryValues.map { it.toString() })
                    assertEquals(expectedValues.toSet(), preference.values)
                    assertEquals(context.getString(R.string.all_selected), preference.summary.toString())
                    assertTrue(preference.isEnabled)
                }
                val rows =
                    listOf(
                        StreamingCatalogFixtures.row("CITY1234567", 0, 3_600_000, "CITIES"),
                        StreamingCatalogFixtures.row("OCEAN123456", 0, 7_200_000, "OCEAN_BEACH"),
                        StreamingCatalogFixtures.row("TREES123456", 0, 1_800_000, "FOREST"),
                    )
                promote(rows) // First install into a previously absent directory while Settings stays open.
                awaitSummary(scenario, 3.5, 3, 3.5)
                fragment(scenario) { settings ->
                    val pref = requireNotNull(settings.findPreference<MultiSelectListPreference>("approved_themes"))
                    val withoutCities = FootagePolicy.themes - "CITIES"
                    if (pref.callChangeListener(withoutCities)) pref.values = withoutCities
                }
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
                fragment(scenario) { settings ->
                    val pref = requireNotNull(settings.findPreference<MultiSelectListPreference>("approved_themes"))
                    assertFalse("CITIES" in pref.values)
                    val previousValues = pref.values.toSet()
                    assertFalse(pref.callChangeListener(emptySet<String>()))
                    assertEquals(previousValues, pref.values)
                }
                awaitSummary(scenario, 3.5, 3, 2.5)
                assertTrue(runBlocking { CuratedRepository.get(context).playlist() }.isNotEmpty())
            }
        } finally {
            reset()
        }
    }

    @Test fun catalogStatisticsIgnoreWatchedHistoryButPlaylistAndReservationsEnforceThemes() =
        runBlocking<Unit> {
            reset()
            try {
                val themes = FootagePolicy.themes.toList()
                val rows =
                    themes.mapIndexed { index, theme ->
                        StreamingCatalogFixtures.row("TEST12345${index.toString().padStart(2, '0')}", 0, 300_000, theme)
                    }
                promote(rows)
                val repo = CuratedRepository.get(context)
                val initial = repo.statistics()
                assertEquals(themes.size, initial.totalSegments)
                assertEquals(themes.size, initial.enabledSegments)
                val cityIndex = themes.indexOf("CITIES").toString().padStart(2, '0')
                val city = repo.playlist().single { it.metadata.exif.description == "TEST12345$cityIndex" }
                YouTubeVideoPrefs.setApprovedThemes(FootagePolicy.themes - "CITIES")
                assertThrows(FootageUnavailable::class.java) { runBlocking { repo.reserve(city) } }
                assertEquals(themes.size - 1, repo.statistics().enabledSegments)
                YouTubeVideoPrefs.setApprovedThemes(FootagePolicy.themes)
                repo.reserve(city)
                assertEquals(themes.size - 1, repo.playlist().size)
                assertEquals(initial.totalMs, repo.statistics().totalMs)
                YouTubeVideoPrefs.setApprovedThemes(setOf("NATURE"))
                assertEquals(1, repo.playlist().size)
                assertEquals(initial.totalMs, repo.statistics().totalMs)
            } finally {
                reset()
            }
        }
}
