package com.neilturner.aerialviews.providers.youtube

import android.content.SharedPreferences
import androidx.core.content.edit
import timber.log.Timber
import java.util.Locale

/**
 * Circuit breaker & suppression tracker for YouTube stream extraction.
 *
 * Handles three failure scopes:
 * 1. IP-level bot gate (`SignInConfirmNotBotException` / HTTP 429 `ReCaptchaException`):
 *    persisted exponential cooldown (45m -> 90m -> ... -> 24h) so Android TV
 *    process deaths do not hammer the blocked edge.
 * 2. Per-video temporary suppression: dead, restricted, or repeatedly failing
 *    video IDs are suppressed temporarily (15m+ for transient failures, 6h+ for
 *    permanent failures) instead of looping endlessly.
 * 3. YouTube-wide consecutive failure incident breaker: after
 *    [CONSECUTIVE_INCIDENT_THRESHOLD] consecutive failures across extractions
 *    without a success, pauses YouTube extractions temporarily so `MediaService`
 *    can fall back cleanly to other enabled sources.
 */
object YouTubeThrottling {
    private const val TAG = "YouTubeThrottle"
    private const val BASE_COOLDOWN_MS = 45L * 60L * 1000L
    private const val MAX_COOLDOWN_MS = 24L * 60L * 60L * 1000L
    private const val MAX_CONSECUTIVE = 6 // 45m * 2^5 = 24h cap

    private const val CONSECUTIVE_INCIDENT_THRESHOLD = 3
    private const val CONSECUTIVE_PLAYBACK_INCIDENT_THRESHOLD = 5
    private const val INCIDENT_BASE_COOLDOWN_MS = 15L * 60L * 1000L
    private const val MAX_INCIDENT_COOLDOWN_MS = 2L * 60L * 60L * 1000L
    private const val MAX_INCIDENT_EPISODES = 4 // 15m -> 30m -> 60m -> 120m

    private const val TRANSIENT_VIDEO_BASE_COOLDOWN_MS = 15L * 60L * 1000L
    private const val PERMANENT_VIDEO_COOLDOWN_MS = 6L * 60L * 60L * 1000L
    private const val MAX_VIDEO_COOLDOWN_MS = 24L * 60L * 60L * 1000L
    private const val MAX_SUPPRESSED_VIDEOS = 500
    private const val MAX_TRACKED_FAILURE_KEYS = 100

    private const val KEY_BLOCKED_UNTIL = "yt_bot_blocked_until"
    private const val KEY_BLOCK_COUNT = "yt_bot_block_count"
    private const val KEY_INCIDENT_BLOCKED_UNTIL = "yt_incident_blocked_until"
    private const val KEY_INCIDENT_EPISODES = "yt_incident_episodes"
    private const val KEY_INCIDENT_STAGE = "yt_incident_stage"
    private const val KEY_CONSECUTIVE_FAILURES = "yt_consecutive_failures"
    private const val KEY_CONSECUTIVE_PLAYBACK_FAILURES = "yt_consecutive_playback_failures"
    private const val KEY_EXTRACTION_FAILURE_KEYS = "yt_extraction_failure_keys"
    private const val KEY_PLAYBACK_FAILURE_KEYS = "yt_playback_failure_keys"

    private const val STAGE_EXTRACTION = "extraction"
    private const val STAGE_PLAYBACK = "playback"

    private data class VideoSuppressionState(
        val failureCount: Int,
        val suppressedUntilMs: Long,
    )

    @Volatile
    private var clock: () -> Long = System::currentTimeMillis

    @Volatile
    private var blockedUntilMs: Long = 0L

    @Volatile
    private var consecutiveBlocks: Int = 0

    @Volatile
    private var incidentBlockedUntilMs: Long = 0L

    @Volatile
    private var incidentEpisodes: Int = 0

    @Volatile
    private var activeIncidentStage: String = ""

    @Volatile
    private var consecutiveGlobalFailures: Int = 0

    @Volatile
    private var consecutivePlaybackFailures: Int = 0

    private val distinctExtractionFailureKeys = LinkedHashSet<String>()
    private val distinctPlaybackFailureKeys = LinkedHashSet<String>()
    private val suppressedVideos = LinkedHashMap<String, VideoSuppressionState>()

    @Volatile
    private var prefs: SharedPreferences? = null

    /** Must be called once per process (repository init covers all paths). */
    @Synchronized
    fun init(sharedPreferences: SharedPreferences) {
        prefs = sharedPreferences
        blockedUntilMs = sharedPreferences.getLong(KEY_BLOCKED_UNTIL, 0L)
        consecutiveBlocks = sharedPreferences.getInt(KEY_BLOCK_COUNT, 0)
        incidentBlockedUntilMs = sharedPreferences.getLong(KEY_INCIDENT_BLOCKED_UNTIL, 0L)
        incidentEpisodes = sharedPreferences.getInt(KEY_INCIDENT_EPISODES, 0)
        activeIncidentStage = sharedPreferences.getString(KEY_INCIDENT_STAGE, "") ?: ""

        distinctExtractionFailureKeys.clear()
        sharedPreferences
            .getString(KEY_EXTRACTION_FAILURE_KEYS, "")
            .orEmpty()
            .split(',')
            .mapNotNull(::normalizeVideoKey)
            .take(MAX_TRACKED_FAILURE_KEYS)
            .forEach(distinctExtractionFailureKeys::add)

        distinctPlaybackFailureKeys.clear()
        sharedPreferences
            .getString(KEY_PLAYBACK_FAILURE_KEYS, "")
            .orEmpty()
            .split(',')
            .mapNotNull(::normalizeVideoKey)
            .take(MAX_TRACKED_FAILURE_KEYS)
            .forEach(distinctPlaybackFailureKeys::add)

        consecutiveGlobalFailures = distinctExtractionFailureKeys.size
        consecutivePlaybackFailures = distinctPlaybackFailureKeys.size
    }

    /**
     * Records a bot-gate hit. Only the first hit per episode escalates:
     * further hits while already blocked are the same episode, not new ones,
     * so they must neither extend the clock nor inflate the count.
     */
    @Synchronized
    fun noteBotBlock() {
        val now = clock()
        if (now < blockedUntilMs) {
            return
        }
        consecutiveBlocks = (consecutiveBlocks + 1).coerceAtMost(MAX_CONSECUTIVE)
        blockedUntilMs = now + cooldownFor(consecutiveBlocks)
        persist()
        Timber.tag(TAG).w(
            "YouTube bot gate hit (episode %d), pausing extractions for %d minutes",
            consecutiveBlocks,
            remainingCooldownMinutes(),
        )
    }

    /**
     * Records an extraction failure for a specific YouTube video after any
     * bounded retries are exhausted (or immediately for permanent errors).
     * Suppresses that video temporarily and trips the incident cooldown after
     * [CONSECUTIVE_INCIDENT_THRESHOLD] consecutive failures across distinct videos.
     */
    @Synchronized
    fun noteVideoExtractionFailure(
        videoPageUrlOrId: String,
        permanent: Boolean = false,
    ) {
        val now = clock()
        val videoKey = suppressVideoLocked(videoPageUrlOrId, permanent, STAGE_EXTRACTION, now) ?: return

        if (now < incidentBlockedUntilMs) {
            return
        }
        if (incidentBlockedUntilMs > 0L) {
            incidentBlockedUntilMs = 0L
        }

        recordDistinctFailureLocked(distinctExtractionFailureKeys, videoKey)
        consecutiveGlobalFailures = distinctExtractionFailureKeys.size
        if (distinctExtractionFailureKeys.size >= CONSECUTIVE_INCIDENT_THRESHOLD) {
            tripIncidentCooldownLocked(STAGE_EXTRACTION, distinctExtractionFailureKeys.size, now)
            distinctExtractionFailureKeys.clear()
            consecutiveGlobalFailures = 0
        }
        persist()
    }

    /**
     * Records a stream playback failure (e.g. HTTP 403/404/timeout on resolved media)
     * so repeated playback failures cool down that video and trip the incident breaker
     * after [CONSECUTIVE_PLAYBACK_INCIDENT_THRESHOLD] consecutive failures across distinct videos.
     */
    @Synchronized
    fun noteVideoPlaybackFailure(
        videoPageUrlOrId: String,
        permanent: Boolean = false,
    ) {
        val now = clock()
        val videoKey = suppressVideoLocked(videoPageUrlOrId, permanent, STAGE_PLAYBACK, now) ?: return

        if (now < incidentBlockedUntilMs) {
            return
        }
        if (incidentBlockedUntilMs > 0L) {
            incidentBlockedUntilMs = 0L
        }

        recordDistinctFailureLocked(distinctPlaybackFailureKeys, videoKey)
        consecutivePlaybackFailures = distinctPlaybackFailureKeys.size
        if (distinctPlaybackFailureKeys.size >= CONSECUTIVE_PLAYBACK_INCIDENT_THRESHOLD) {
            tripIncidentCooldownLocked(STAGE_PLAYBACK, distinctPlaybackFailureKeys.size, now)
            distinctPlaybackFailureKeys.clear()
            consecutivePlaybackFailures = 0
        }
        persist()
    }

    /** A real playback rendered frames: reset playback failure streak (and playback incident state). */
    @Synchronized
    fun noteVideoPlaybackSuccess(videoPageUrlOrId: String? = null) {
        val videoKey = videoPageUrlOrId?.let(::normalizeVideoKey)
        val removedVideo = videoKey != null && suppressedVideos.remove(videoKey) != null
        val clearedPlaybackOutage =
            activeIncidentStage == STAGE_PLAYBACK &&
                (incidentBlockedUntilMs != 0L || incidentEpisodes != 0)
        val hadPlaybackFailures = distinctPlaybackFailureKeys.isNotEmpty() || consecutivePlaybackFailures != 0

        distinctPlaybackFailureKeys.clear()
        consecutivePlaybackFailures = 0
        if (activeIncidentStage == STAGE_PLAYBACK) {
            incidentBlockedUntilMs = 0L
            incidentEpisodes = 0
            activeIncidentStage = ""
        }
        if (removedVideo || clearedPlaybackOutage || hadPlaybackFailures) {
            persist()
        }
    }

    private fun suppressVideoLocked(
        videoPageUrlOrId: String,
        permanent: Boolean,
        stage: String,
        now: Long,
    ): String? {
        val videoKey = normalizeVideoKey(videoPageUrlOrId)
        if (videoKey != null) {
            val previous = suppressedVideos[videoKey]
            val failureCount = (previous?.failureCount ?: 0) + 1
            val cooldownMs = videoCooldownFor(failureCount, permanent)
            suppressedVideos[videoKey] = VideoSuppressionState(failureCount, now + cooldownMs)
            pruneSuppressedVideosLocked(now)
            Timber.tag(TAG).w(
                "Suppressing YouTube video %s for %d min after %s failure (failures=%d, permanent=%s)",
                videoKey,
                (cooldownMs + 59_999L) / 60_000L,
                stage,
                failureCount,
                permanent,
            )
        }
        return videoKey
    }

    private fun tripIncidentCooldownLocked(
        stage: String,
        failureCount: Int,
        now: Long,
    ) {
        incidentEpisodes = (incidentEpisodes + 1).coerceAtMost(MAX_INCIDENT_EPISODES)
        incidentBlockedUntilMs = now + incidentCooldownFor(incidentEpisodes)
        activeIncidentStage = stage
        Timber.tag(TAG).w(
            "YouTube %s failed %d consecutive times across distinct videos (episode %d); pausing YouTube for %d min",
            stage,
            failureCount,
            incidentEpisodes,
            remainingIncidentCooldownMinutes(),
        )
    }

    /** A real extraction succeeded: clear bot gate, extraction failure streak, and extraction outage state. */
    @Synchronized
    fun noteExtractionSuccess() {
        noteExtractionSuccess(null)
    }

    @Synchronized
    fun noteExtractionSuccess(videoPageUrlOrId: String?) {
        val videoKey = videoPageUrlOrId?.let(::normalizeVideoKey)
        if (videoKey != null) {
            suppressedVideos.remove(videoKey)
        }

        val clearsIncident = activeIncidentStage != STAGE_PLAYBACK
        val hadState =
            consecutiveBlocks != 0 ||
                blockedUntilMs != 0L ||
                distinctExtractionFailureKeys.isNotEmpty() ||
                consecutiveGlobalFailures != 0 ||
                (clearsIncident && (incidentBlockedUntilMs != 0L || incidentEpisodes != 0 || activeIncidentStage.isNotEmpty()))
        if (!hadState) {
            return
        }

        consecutiveBlocks = 0
        blockedUntilMs = 0L
        distinctExtractionFailureKeys.clear()
        consecutiveGlobalFailures = 0
        if (clearsIncident) {
            incidentBlockedUntilMs = 0L
            incidentEpisodes = 0
            activeIncidentStage = ""
        }
        persist()
    }

    fun isBlocked(): Boolean = clock() < blockedUntilMs

    fun remainingCooldownMs(): Long = (blockedUntilMs - clock()).coerceAtLeast(0L)

    fun remainingCooldownMinutes(): Long = (remainingCooldownMs() + 59_999L) / 60_000L

    fun isIncidentCooldownActive(): Boolean = clock() < incidentBlockedUntilMs

    fun remainingIncidentCooldownMs(): Long = (incidentBlockedUntilMs - clock()).coerceAtLeast(0L)

    fun remainingIncidentCooldownMinutes(): Long = (remainingIncidentCooldownMs() + 59_999L) / 60_000L

    fun activeCooldownRemainingMs(): Long = maxOf(remainingCooldownMs(), remainingIncidentCooldownMs())

    fun isYouTubeUnavailable(): Boolean = isBlocked() || isIncidentCooldownActive()

    fun unavailableReason(): String? =
        when {
            isBlocked() -> {
                "YouTube is temporarily rate-limiting this network; retry in ~${remainingCooldownMinutes()} min"
            }

            isIncidentCooldownActive() -> {
                "YouTube extractions failed consecutively; pausing YouTube for ~${remainingIncidentCooldownMinutes()} min"
            }

            else -> {
                null
            }
        }

    fun resolvePlaybackBlockedMessage(
        throttlingReason: String?,
        fetchSummary: String?,
        curatedUnavailableMessage: String?,
        fallbackMessage: String,
    ): String =
        listOfNotNull(
            throttlingReason?.takeIf { it.isNotBlank() },
            fetchSummary?.takeIf { it.isNotBlank() },
            curatedUnavailableMessage?.takeIf { it.isNotBlank() },
        ).firstOrNull() ?: fallbackMessage

    @Synchronized
    fun isVideoSuppressed(videoPageUrlOrId: String): Boolean {
        val videoKey = normalizeVideoKey(videoPageUrlOrId) ?: return false
        val state = suppressedVideos[videoKey] ?: return false
        if (clock() < state.suppressedUntilMs) {
            return true
        }
        suppressedVideos.remove(videoKey)
        return false
    }

    @Synchronized
    fun remainingVideoSuppressionMs(videoPageUrlOrId: String): Long {
        val videoKey = normalizeVideoKey(videoPageUrlOrId) ?: return 0L
        val state = suppressedVideos[videoKey] ?: return 0L
        val remaining = state.suppressedUntilMs - clock()
        if (remaining <= 0L) {
            suppressedVideos.remove(videoKey)
            return 0L
        }
        return remaining
    }

    internal fun consecutiveBlocksForTest(): Int = consecutiveBlocks

    internal fun consecutiveGlobalFailuresForTest(): Int = consecutiveGlobalFailures

    internal fun consecutivePlaybackFailuresForTest(): Int = consecutivePlaybackFailures

    internal fun activeIncidentStageForTest(): String = activeIncidentStage

    @Synchronized
    internal fun suppressedVideoCountForTest(): Int {
        pruneSuppressedVideosLocked(clock())
        return suppressedVideos.size
    }

    @Synchronized
    internal fun setClockForTest(testClock: () -> Long) {
        clock = testClock
    }

    /** Test-only reset so global state never leaks between tests. */
    @Synchronized
    internal fun clearForTest() {
        clock = System::currentTimeMillis
        blockedUntilMs = 0L
        consecutiveBlocks = 0
        incidentBlockedUntilMs = 0L
        incidentEpisodes = 0
        activeIncidentStage = ""
        consecutiveGlobalFailures = 0
        consecutivePlaybackFailures = 0
        distinctExtractionFailureKeys.clear()
        distinctPlaybackFailureKeys.clear()
        suppressedVideos.clear()
        prefs?.edit {
            remove(KEY_BLOCKED_UNTIL)
            remove(KEY_BLOCK_COUNT)
            remove(KEY_INCIDENT_BLOCKED_UNTIL)
            remove(KEY_INCIDENT_EPISODES)
            remove(KEY_INCIDENT_STAGE)
            remove(KEY_CONSECUTIVE_FAILURES)
            remove(KEY_CONSECUTIVE_PLAYBACK_FAILURES)
            remove(KEY_EXTRACTION_FAILURE_KEYS)
            remove(KEY_PLAYBACK_FAILURE_KEYS)
        }
    }

    private fun cooldownFor(consecutive: Int): Long {
        val step = consecutive.coerceIn(1, MAX_CONSECUTIVE)
        return (BASE_COOLDOWN_MS * (1L shl (step - 1))).coerceAtMost(MAX_COOLDOWN_MS)
    }

    private fun incidentCooldownFor(episode: Int): Long {
        val step = episode.coerceIn(1, MAX_INCIDENT_EPISODES)
        return (INCIDENT_BASE_COOLDOWN_MS * (1L shl (step - 1))).coerceAtMost(MAX_INCIDENT_COOLDOWN_MS)
    }

    private fun videoCooldownFor(
        failureCount: Int,
        permanent: Boolean,
    ): Long =
        if (permanent) {
            val shift = (failureCount - 1).coerceIn(0, 2)
            (PERMANENT_VIDEO_COOLDOWN_MS * (1L shl shift)).coerceAtMost(MAX_VIDEO_COOLDOWN_MS)
        } else {
            val shift = (failureCount - 1).coerceIn(0, 4)
            (TRANSIENT_VIDEO_BASE_COOLDOWN_MS * (1L shl shift)).coerceAtMost(PERMANENT_VIDEO_COOLDOWN_MS)
        }

    private fun pruneSuppressedVideosLocked(now: Long) {
        val iterator = suppressedVideos.entries.iterator()
        while (iterator.hasNext()) {
            if (iterator.next().value.suppressedUntilMs <= now) {
                iterator.remove()
            }
        }
        while (suppressedVideos.size > MAX_SUPPRESSED_VIDEOS) {
            val oldestKey =
                suppressedVideos.entries.minByOrNull { it.value.suppressedUntilMs }?.key
                    ?: break
            suppressedVideos.remove(oldestKey)
        }
    }

    private fun recordDistinctFailureLocked(
        bucket: LinkedHashSet<String>,
        videoKey: String,
    ) {
        bucket.remove(videoKey)
        bucket.add(videoKey)
        while (bucket.size > MAX_TRACKED_FAILURE_KEYS) {
            val eldest = bucket.firstOrNull() ?: break
            bucket.remove(eldest)
        }
    }

    private fun persist() {
        prefs?.edit {
            putLong(KEY_BLOCKED_UNTIL, blockedUntilMs)
            putInt(KEY_BLOCK_COUNT, consecutiveBlocks)
            putLong(KEY_INCIDENT_BLOCKED_UNTIL, incidentBlockedUntilMs)
            putInt(KEY_INCIDENT_EPISODES, incidentEpisodes)
            putString(KEY_INCIDENT_STAGE, activeIncidentStage)
            putInt(KEY_CONSECUTIVE_FAILURES, consecutiveGlobalFailures)
            putInt(KEY_CONSECUTIVE_PLAYBACK_FAILURES, consecutivePlaybackFailures)
            putString(KEY_EXTRACTION_FAILURE_KEYS, distinctExtractionFailureKeys.joinToString(","))
            putString(KEY_PLAYBACK_FAILURE_KEYS, distinctPlaybackFailureKeys.joinToString(","))
        }
    }

    internal fun normalizeVideoKey(videoPageUrlOrId: String): String? {
        val trimmed = videoPageUrlOrId.trim()
        if (trimmed.isBlank() || trimmed.any(Char::isWhitespace)) {
            return null
        }

        QUERY_VIDEO_ID_REGEX
            .find(trimmed)
            ?.groupValues
            ?.getOrNull(1)
            ?.takeIf(::isValidVideoToken)
            ?.let { return it }

        if (trimmed.contains("://") || trimmed.contains('/')) {
            val withoutQuery = trimmed.substringBefore('?').substringBefore('#').trimEnd('/')
            val pathPart =
                if (trimmed.contains("://")) {
                    withoutQuery.substringAfter("://").substringAfter('/', "")
                } else {
                    withoutQuery
                }
            if (pathPart.isBlank()) {
                return null
            }
            val segments = pathPart.split('/').filter { it.isNotBlank() }
            val candidate =
                when {
                    segments.isEmpty() -> return null

                    segments[0].equals("shorts", ignoreCase = true) ||
                        segments[0].equals("embed", ignoreCase = true) ||
                        segments[0].equals("live", ignoreCase = true) ||
                        segments[0].equals("v", ignoreCase = true) -> segments.getOrNull(1)

                    segments.size == 1 && !trimmed.contains("://") -> segments.first()

                    trimmed.contains("://") && segments.size == 1 -> segments.first()

                    else -> segments.lastOrNull()
                }
            return candidate?.takeIf {
                isValidVideoToken(it) && it.lowercase(Locale.US) !in NON_VIDEO_ID_PATH_SEGMENTS
            }
        }

        return trimmed.takeIf {
            isValidVideoToken(it) && it.lowercase(Locale.US) !in NON_VIDEO_ID_PATH_SEGMENTS
        }
    }

    private fun isValidVideoToken(token: String): Boolean = token.isNotBlank() && VIDEO_TOKEN_REGEX.matches(token)

    private val VIDEO_TOKEN_REGEX = Regex("[A-Za-z0-9_-]{1,64}")
    private val QUERY_VIDEO_ID_REGEX = Regex("[?&]v=([^&#]+)")
    private val NON_VIDEO_ID_PATH_SEGMENTS =
        setOf(
            "watch",
            "results",
            "playlist",
            "channel",
            "feed",
            "hashtag",
            "shorts",
            "live",
        )
}
