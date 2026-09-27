package com.neilturner.aerialviews.providers.youtube

import java.util.ArrayDeque
import kotlin.random.Random

/**
 * Pure playback-ordering logic: repeat windows, exclusions, weighted picks,
 * first-launch sequencing and theme detection. No DAO, no prefs, no network —
 * every input arrives as a parameter, which is what makes this unit-testable
 * without fakes. The repository supplies state and owns the DB fallbacks.
 */
object PlaylistOrderer {
    data class PlaybackExclusions(
        val strictVideoIds: Set<String>,
        val relaxedVideoIds: Set<String>,
        val recentThemes: Set<String>,
        val lastChannel: String,
        val recentCategories: Set<String> = emptySet(),
    ) {
        constructor(
            playbackHistory: List<String>,
            recentThemes: List<String>,
            lastChannel: String,
            recentCategories: List<String> = emptyList(),
        ) : this(
            strictVideoIds = playbackHistory.takeLast(LAST_VIDEO_EXCLUSION_COUNT).toSet(),
            relaxedVideoIds = playbackHistory.takeLast(RELAXED_LAST_VIDEO_EXCLUSION_COUNT).toSet(),
            recentThemes = recentThemes.takeLast(LAST_THEME_EXCLUSION_COUNT).toSet(),
            lastChannel = lastChannel.trim(),
            recentCategories = recentCategories.takeLast(LAST_CATEGORY_EXCLUSION_COUNT).filter { it.isNotBlank() }.toSet(),
        )
    }

    data class PlaylistSimulation(
        val history: ArrayDeque<String>,
        val themeHistory: ArrayDeque<String>,
        var lastChannel: String,
        var firstLaunchActive: Boolean,
        var firstLaunchIndex: Int,
        val random: Random,
        val categoryHistory: ArrayDeque<String> = ArrayDeque(),
    ) {
        fun record(
            entry: YouTubeCacheEntity,
            theme: String,
        ) {
            history.addLast(entry.videoId)
            trimHistory(history, MAX_PLAY_HISTORY)
            themeHistory.addLast(theme)
            trimHistory(themeHistory, MAX_THEME_HISTORY)
            if (entry.categoryKey.isNotBlank()) {
                categoryHistory.addLast(entry.categoryKey)
                trimHistory(categoryHistory, MAX_CATEGORY_HISTORY)
            }
            lastChannel = entry.uploaderName
            if (firstLaunchActive) {
                firstLaunchIndex += 1
                if (firstLaunchIndex >= FIRST_LAUNCH_SEQUENCE.size) {
                    firstLaunchActive = false
                }
            }
        }
    }

    fun trimHistory(
        values: ArrayDeque<String>,
        maxSize: Int,
    ) {
        while (values.size > maxSize) {
            values.removeFirst()
        }
    }

    fun detectTheme(title: String): String {
        val lower = title.lowercase()
        return LOCATION_THEMES.entries
            .firstOrNull { (_, keywords) ->
                keywords.any { keyword -> lower.contains(keyword) }
            }?.key ?: "other"
    }

    fun applyRepeatWindow(
        entries: List<YouTubeCacheEntity>,
        recentPlaybackCutoff: Long,
    ): List<YouTubeCacheEntity> {
        val unwatchedEntries =
            entries.filter { entry ->
                entry.lastPlayedAt == 0L || entry.lastPlayedAt < recentPlaybackCutoff
            }

        return when {
            unwatchedEntries.isNotEmpty() -> unwatchedEntries
            entries.isNotEmpty() -> entries.sortedBy { entry -> entry.lastPlayedAt }
            else -> emptyList()
        }
    }

    fun applyPlaybackExclusions(
        entries: List<YouTubeCacheEntity>,
        excludedVideoIds: Set<String>,
        excludedThemes: Set<String>,
        excludedChannel: String,
        excludedCategories: Set<String> = emptySet(),
    ): List<YouTubeCacheEntity> =
        entries.filter { entry ->
            entry.videoId !in excludedVideoIds &&
                (excludedCategories.isEmpty() || entry.categoryKey.isBlank() || entry.categoryKey !in excludedCategories) &&
                (excludedThemes.isEmpty() || detectTheme(entry.title) !in excludedThemes) &&
                (excludedChannel.isBlank() || !entry.uploaderName.equals(excludedChannel, ignoreCase = true))
        }

    fun resolvePlaybackCandidates(
        entries: List<YouTubeCacheEntity>,
        exclusions: PlaybackExclusions,
    ): List<YouTubeCacheEntity> {
        val strictCandidates =
            applyPlaybackExclusions(
                entries = entries,
                excludedVideoIds = exclusions.strictVideoIds,
                excludedThemes = exclusions.recentThemes,
                excludedChannel = exclusions.lastChannel,
                excludedCategories = exclusions.recentCategories,
            )
        if (strictCandidates.size >= MIN_STRICT_PLAYBACK_CANDIDATES) {
            return strictCandidates
        }

        val categoryRelaxedCandidates =
            applyPlaybackExclusions(
                entries = entries,
                excludedVideoIds = exclusions.strictVideoIds,
                excludedThemes = exclusions.recentThemes,
                excludedChannel = exclusions.lastChannel,
                excludedCategories = emptySet(),
            )
        if (categoryRelaxedCandidates.size >= MIN_STRICT_PLAYBACK_CANDIDATES) {
            return categoryRelaxedCandidates
        }

        val themeRelaxedCandidates =
            applyPlaybackExclusions(
                entries = entries,
                excludedVideoIds = exclusions.strictVideoIds,
                excludedThemes = emptySet(),
                excludedChannel = exclusions.lastChannel,
                excludedCategories = emptySet(),
            )
        if (themeRelaxedCandidates.size >= MIN_STRICT_PLAYBACK_CANDIDATES) {
            return themeRelaxedCandidates
        }

        val channelRelaxedCandidates =
            applyPlaybackExclusions(
                entries = entries,
                excludedVideoIds = exclusions.strictVideoIds,
                excludedThemes = emptySet(),
                excludedChannel = "",
                excludedCategories = emptySet(),
            )

        return when {
            channelRelaxedCandidates.isNotEmpty() -> channelRelaxedCandidates
            exclusions.relaxedVideoIds.isNotEmpty() -> entries.filterNot { it.videoId in exclusions.relaxedVideoIds }.ifEmpty { entries }
            else -> entries
        }
    }

    /**
     * Continuous astronomical solar elevation calculation in degrees [-90.0, +90.0].
     * Computes the exact sun position above/below the horizon based on observer location,
     * day of year, and UTC time.
     */
    fun calculateSolarElevation(
        latitude: Double,
        longitude: Double,
        dayOfYear: Int,
        utcHourFloat: Double,
    ): Double {
        val latRad = Math.toRadians(latitude)
        val declination = Math.toRadians(-23.44 * kotlin.math.cos(Math.toRadians((360.0 / 365.0) * (dayOfYear + 10))))
        val solarTime = (utcHourFloat + (longitude / 15.0) + 24.0) % 24.0
        val hourAngle = Math.toRadians((solarTime - 12.0) * 15.0)

        val sinElevation =
            kotlin.math.sin(latRad) * kotlin.math.sin(declination) +
                kotlin.math.cos(latRad) * kotlin.math.cos(declination) * kotlin.math.cos(hourAngle)
        return Math.toDegrees(kotlin.math.asin(sinElevation.coerceIn(-1.0, 1.0)))
    }

    /**
     * Circadian weight multiplier based on continuous solar elevation.
     */
    fun getCircadianSolarMultiplier(
        categoryKey: String,
        theme: String,
        elevation: Double,
        isOled: Boolean = false,
    ): Double {
        val cat = categoryKey.lowercase()
        val thm = theme.lowercase()

        return when {
            elevation in -6.0..12.0 -> {
                // Dawn / Dusk civil twilight (-6° to +12°): Golden hour, sunrise/sunset, misty peaks
                if (cat in listOf("nature", "drone") || thm in listOf("forest", "mountain", "japan")) 3.0
                else if (cat == "space") 0.3
                else 1.0
            }
            elevation > 12.0 -> {
                // Midday high sun (> 12°): Sun-drenched oceans, beaches, active wildlife
                if (cat in listOf("ocean", "animals", "nature") || thm in listOf("ocean", "desert")) 3.0
                else if (cat == "space") 0.1
                else 1.0
            }
            else -> {
                // Night / Astronomical darkness (< -6°): Deep space, aurora, city skylines at night
                val oledBoost = if (isOled) 1.5 else 1.0
                if (cat == "space" || thm == "space") 4.0 * oledBoost
                else if (cat == "weather" || thm == "weather") 2.5
                else if (cat == "cities" || thm == "city") 2.0
                else 0.5
            }
        }
    }

    /**
     * Dynamic weather coupling multiplier based on OpenWeather condition codes (200..804).
     */
    fun getWeatherWeightMultiplier(
        categoryKey: String,
        theme: String,
        weatherConditionCode: Int,
    ): Double {
        if (weatherConditionCode <= 0) return 1.0
        val cat = categoryKey.lowercase()
        val thm = theme.lowercase()

        return when (weatherConditionCode) {
            in 200..599 -> {
                // Thunderstorm (2xx), Drizzle (3xx), Rain (5xx)
                if (cat == "weather" || thm in listOf("weather", "ocean", "forest")) 2.5
                else 0.8
            }
            in 600..699 -> {
                // Snow (6xx)
                if (cat == "winter" || thm in listOf("mountain", "iceland", "norway")) 3.0
                else 0.7
            }
            in 700..799 -> {
                // Atmosphere: Fog, Mist, Haze (7xx)
                if (thm in listOf("forest", "mountain", "japan")) 2.5
                else 1.0
            }
            800 -> {
                // Clear sky
                if (cat in listOf("ocean", "space", "nature")) 1.5
                else 1.0
            }
            in 801..804 -> {
                // Clouds
                if (cat in listOf("nature", "drone")) 1.2
                else 1.0
            }
            else -> 1.0
        }
    }

    fun getCircadianWeightMultiplier(
        categoryKey: String,
        theme: String,
        hourOfDay: Int,
    ): Int {
        if (hourOfDay !in 0..23) return 1
        val cat = categoryKey.lowercase()
        val thm = theme.lowercase()
        return when (hourOfDay) {
            in 6..11 -> {
                // Morning (06:00 - 11:59): Awakening, dawn, mist, forests, sunrise aerials
                if (cat in listOf("nature", "drone") || thm in listOf("forest", "mountain", "japan")) 2 else 1
            }
            in 12..17 -> {
                // Afternoon (12:00 - 17:59): High sun, vibrant oceans, active wildlife
                if (cat in listOf("ocean", "animals", "nature") || thm in listOf("ocean", "forest", "desert")) 2 else 1
            }
            in 18..21 -> {
                // Evening (18:00 - 21:59): Golden hour, twilight skylines, traffic light trails
                if (cat in listOf("cities", "drone") || thm in listOf("city", "japan")) 2 else 1
            }
            else -> {
                // Night (22:00 - 05:59): Serene dark skies, Earth at night, aurora, OLED-friendly low APL
                if (cat in listOf("space", "weather") || thm in listOf("space", "weather")) 2 else 1
            }
        }
    }

    fun weightedRandomPick(
        entries: List<YouTubeCacheEntity>,
        playbackHistory: List<String>,
        random: Random,
        hourOfDay: Int = -1,
        solarElevation: Double? = null,
        weatherConditionCode: Int = 0,
        isOledDisplay: Boolean = false,
    ): YouTubeCacheEntity? {
        if (entries.isEmpty()) {
            return null
        }

        val candidates =
            entries.map { entry ->
                val playCount = playbackHistory.count { it == entry.videoId }
                val baseWeight =
                    when {
                        playCount == 0 -> UNPLAYED_WEIGHT.toDouble()
                        playCount == 1 -> SINGLE_PLAY_WEIGHT.toDouble()
                        else -> REPEAT_WEIGHT.toDouble()
                    }
                val theme = detectTheme(entry.title)
                val circadianMultiplier =
                    if (solarElevation != null) {
                        getCircadianSolarMultiplier(
                            categoryKey = entry.categoryKey,
                            theme = theme,
                            elevation = solarElevation,
                            isOled = isOledDisplay,
                        )
                    } else {
                        getCircadianWeightMultiplier(
                            categoryKey = entry.categoryKey,
                            theme = theme,
                            hourOfDay = hourOfDay,
                        ).toDouble()
                    }
                val weatherMultiplier =
                    getWeatherWeightMultiplier(
                        categoryKey = entry.categoryKey,
                        theme = theme,
                        weatherConditionCode = weatherConditionCode,
                    )
                val finalWeight = (baseWeight * circadianMultiplier * weatherMultiplier).coerceAtLeast(0.1)
                entry to finalWeight
            }

        val totalWeight = candidates.sumOf { (_, weight) -> weight }
        if (totalWeight <= 0.0) return candidates.firstOrNull()?.first
        var remainingWeight = random.nextDouble(totalWeight)
        for ((entry, weight) in candidates) {
            remainingWeight -= weight
            if (remainingWeight <= 0.0) {
                return entry
            }
        }

        return candidates.lastOrNull()?.first
    }

    fun getFirstLaunchVideo(
        entries: List<YouTubeCacheEntity>,
        sequenceIndex: Int,
        excludedVideoIds: Set<String>,
        random: Random,
    ): YouTubeCacheEntity? {
        if (entries.isEmpty()) {
            return null
        }

        val sequence = FIRST_LAUNCH_SEQUENCE.drop(sequenceIndex.coerceAtLeast(0))
        sequence.forEach { targetTheme ->
            val candidates =
                entries.filter { entry ->
                    entry.videoId !in excludedVideoIds &&
                        detectTheme(entry.title) == targetTheme
                }
            if (candidates.isNotEmpty()) {
                return candidates.random(random)
            }
        }

        val unseenCandidates = entries.filterNot { it.videoId in excludedVideoIds }
        return if (unseenCandidates.isNotEmpty()) {
            unseenCandidates.random(random)
        } else {
            entries.random(random)
        }
    }

    /**
     * Pure candidate pick. Returns null when nothing matches so the caller
     * (repository) can apply its DB fallbacks.
     */
    fun pickCandidate(
        entries: List<YouTubeCacheEntity>,
        playbackHistory: List<String>,
        recentThemes: List<String>,
        lastChannel: String,
        firstLaunchActive: Boolean,
        firstLaunchSequenceIndex: Int,
        recentPlaybackCutoff: Long,
        random: Random,
        recentCategories: List<String> = emptyList(),
        hourOfDay: Int = -1,
        solarElevation: Double? = null,
        weatherConditionCode: Int = 0,
        isOledDisplay: Boolean = false,
    ): YouTubeCacheEntity? {
        val goodEntries = entries.filterNot { it.isBad }
        if (goodEntries.isEmpty()) {
            return null
        }

        val repeatWindowCandidates = applyRepeatWindow(goodEntries, recentPlaybackCutoff)
        val baseEntries = repeatWindowCandidates.ifEmpty { goodEntries }

        val exclusions = PlaybackExclusions(playbackHistory, recentThemes, lastChannel, recentCategories)

        if (firstLaunchActive && baseEntries.size >= MIN_FIRST_LAUNCH_CANDIDATES) {
            getFirstLaunchVideo(baseEntries, firstLaunchSequenceIndex, exclusions.strictVideoIds, random)?.let { return it }
        }

        val finalCandidates = resolvePlaybackCandidates(baseEntries, exclusions)
        val immediateRepeatSafeCandidates =
            playbackHistory.lastOrNull()?.let { lastPlayedVideoId ->
                finalCandidates.filterNot { it.videoId == lastPlayedVideoId }.ifEmpty { finalCandidates }
            } ?: finalCandidates

        return weightedRandomPick(
            entries = immediateRepeatSafeCandidates,
            playbackHistory = playbackHistory,
            random = random,
            hourOfDay = hourOfDay,
            solarElevation = solarElevation,
            weatherConditionCode = weatherConditionCode,
            isOledDisplay = isOledDisplay,
        )
    }

    const val MAX_PLAY_HISTORY = 320
    const val MAX_THEME_HISTORY = 12
    const val MAX_CATEGORY_HISTORY = 10
    const val MIN_FIRST_LAUNCH_CANDIDATES = 12
    const val LAST_VIDEO_EXCLUSION_COUNT = 50
    const val RELAXED_LAST_VIDEO_EXCLUSION_COUNT = 30
    const val LAST_THEME_EXCLUSION_COUNT = 3
    const val LAST_CATEGORY_EXCLUSION_COUNT = 1
    const val MIN_STRICT_PLAYBACK_CANDIDATES = 10
    const val UNPLAYED_WEIGHT = 3
    const val SINGLE_PLAY_WEIGHT = 2
    const val REPEAT_WEIGHT = 1

    val FIRST_LAUNCH_SEQUENCE =
        listOf(
            "space",
            "ocean",
            "forest",
            "mountain",
            "other",
        )

    val LOCATION_THEMES =
        mapOf(
            "japan" to listOf("japan", "tokyo", "kyoto", "fuji", "sakura", "japanese", "hokkaido", "osaka"),
            "iceland" to listOf("iceland", "icelandic", "reykjavik"),
            "norway" to listOf("norway", "norwegian", "fjord", "lofoten", "svalbard"),
            "ocean" to listOf("ocean", "sea", "beach", "coastal", "waves", "reef", "underwater", "coral"),
            "forest" to listOf("forest", "rainforest", "woodland", "jungle", "bamboo", "trees"),
            "mountain" to listOf("mountain", "alps", "himalaya", "peak", "summit", "glacier", "snow"),
            "space" to listOf("space", "earth from", "iss", "nasa", "galaxy", "nebula", "cosmos"),
            "desert" to listOf("desert", "sahara", "dunes", "arid", "canyon", "sandstone"),
            "city" to listOf("city", "skyline", "urban", "downtown", "rooftop", "aerial city"),
            "weather" to listOf("storm", "lightning", "aurora", "northern lights", "rain", "fog", "mist", "clouds"),
        )
}
