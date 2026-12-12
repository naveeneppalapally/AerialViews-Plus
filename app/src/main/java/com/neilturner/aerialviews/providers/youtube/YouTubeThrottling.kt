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

    private const val KEY_BLOCKED_UNTIL = "yt_bot_blocked_until"
    private const val KEY_BLOCK_COUNT = "yt_bot_block_count"
    private const val KEY_INCIDENT_BLOCKED_UNTIL = "yt_incident_blocked_until"
    private const val KEY_INCIDENT_EPISODES = "yt_incident_episodes"
    private const val KEY_CONSECUTIVE_FAILURES = "yt_consecutive_failures"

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
    private var consecutiveGlobalFailures: Int = 0

    @Volatile
    private var consecutivePlaybackFailures: Int = 0

    @Volatile
    private var lastIncidentFailureVideoKey: String? = null

    @Volatile
    private var lastPlaybackFailureVideoKey: String? = null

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
        consecutiveGlobalFailures = sharedPreferences.getInt(KEY_CONSECUTIVE_FAILURES, 0)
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
        val videoKey = suppressVideoLocked(videoPageUrlOrId, permanent, "extraction", now)

        if (now < incidentBlockedUntilMs) {
            return
        }

        val isRepeatedSameVideo = videoKey != null && videoKey == lastIncidentFailureVideoKey
        if (!isRepeatedSameVideo) {
            consecutiveGlobalFailures += 1
            lastIncidentFailureVideoKey = videoKey
        }
        if (consecutiveGlobalFailures >= CONSECUTIVE_INCIDENT_THRESHOLD) {
            tripIncidentCooldownLocked("extraction", consecutiveGlobalFailures, now)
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
        val videoKey = suppressVideoLocked(videoPageUrlOrId, permanent, "playback", now)

        if (now < incidentBlockedUntilMs) {
            return
        }

        val isRepeatedSameVideo = videoKey != null && videoKey == lastPlaybackFailureVideoKey
        if (!isRepeatedSameVideo) {
            consecutivePlaybackFailures += 1
            lastPlaybackFailureVideoKey = videoKey
        }
        if (consecutivePlaybackFailures >= CONSECUTIVE_PLAYBACK_INCIDENT_THRESHOLD) {
            tripIncidentCooldownLocked("playback", consecutivePlaybackFailures, now)
        }
        persist()
    }

    /** A real playback rendered frames: reset consecutive playback failure streak. */
    @Synchronized
    fun noteVideoPlaybackSuccess(videoPageUrlOrId: String? = null) {
        val videoKey = videoPageUrlOrId?.let(::normalizeVideoKey)
        if (videoKey != null) {
            suppressedVideos.remove(videoKey)
        }
        consecutivePlaybackFailures = 0
        lastPlaybackFailureVideoKey = null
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
        Timber.tag(TAG).w(
            "YouTube %s failed %d consecutive times (episode %d); pausing YouTube for %d min",
            stage,
            failureCount,
            incidentEpisodes,
            remainingIncidentCooldownMinutes(),
        )
    }

    /** A real extraction succeeded: clear bot gate, incident state, and per-video suppression. */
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

        val hadState =
            consecutiveBlocks != 0 ||
                blockedUntilMs != 0L ||
                incidentBlockedUntilMs != 0L ||
                incidentEpisodes != 0 ||
                consecutiveGlobalFailures != 0
        if (!hadState) {
            return
        }

        consecutiveBlocks = 0
        blockedUntilMs = 0L
        incidentBlockedUntilMs = 0L
        incidentEpisodes = 0
        consecutiveGlobalFailures = 0
        consecutivePlaybackFailures = 0
        lastIncidentFailureVideoKey = null
        lastPlaybackFailureVideoKey = null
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
        consecutiveGlobalFailures = 0
        consecutivePlaybackFailures = 0
        lastIncidentFailureVideoKey = null
        lastPlaybackFailureVideoKey = null
        suppressedVideos.clear()
        prefs?.edit {
            remove(KEY_BLOCKED_UNTIL)
            remove(KEY_BLOCK_COUNT)
            remove(KEY_INCIDENT_BLOCKED_UNTIL)
            remove(KEY_INCIDENT_EPISODES)
            remove(KEY_CONSECUTIVE_FAILURES)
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

    private fun persist() {
        prefs?.edit {
            putLong(KEY_BLOCKED_UNTIL, blockedUntilMs)
            putInt(KEY_BLOCK_COUNT, consecutiveBlocks)
            putLong(KEY_INCIDENT_BLOCKED_UNTIL, incidentBlockedUntilMs)
            putInt(KEY_INCIDENT_EPISODES, incidentEpisodes)
            putInt(KEY_CONSECUTIVE_FAILURES, consecutiveGlobalFailures)
        }
    }

    internal fun normalizeVideoKey(videoPageUrlOrId: String): String? {
        val trimmed = videoPageUrlOrId.trim()
        if (trimmed.isBlank()) {
            return null
        }

        QUERY_VIDEO_ID_REGEX
            .find(trimmed)
            ?.groupValues
            ?.getOrNull(1)
            ?.takeIf { it.isNotBlank() }
            ?.let { return it }

        if (trimmed.contains("://") || trimmed.contains('/')) {
            val candidate =
                trimmed
                    .substringAfter("://", trimmed)
                    .substringAfter('/', "")
                    .substringBefore('?')
                    .substringBefore('#')
                    .substringAfterLast('/')
            return candidate.takeIf { it.isNotBlank() && it.lowercase(Locale.US) !in NON_VIDEO_ID_PATH_SEGMENTS }
        }

        return trimmed.takeIf { it.lowercase(Locale.US) !in NON_VIDEO_ID_PATH_SEGMENTS }
    }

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
