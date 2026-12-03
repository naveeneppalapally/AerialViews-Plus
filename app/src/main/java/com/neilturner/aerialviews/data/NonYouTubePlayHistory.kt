package com.neilturner.aerialviews.data

import android.content.Context
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.SceneType
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.services.MediaServiceHelper
import timber.log.Timber
import kotlin.random.Random

/**
 * Lightweight persistent playback ledger for non-YouTube media sources (Apple, Amazon, Comm1/2, local/NAS).
 *
 * Ensures that even when [PlaylistCacheRepository] is bypassed (for example in combined YouTube mode),
 * AerialViews clips rotate through unseen videos across app restarts rather than reshuffling the full
 * catalog from scratch on every launch.
 */
object NonYouTubePlayHistory {
    private const val PREFS_NAME = "non_youtube_play_history"
    private const val RECENCY_BUCKET_MS = 6L * 60L * 60L * 1000L
    private const val VARIETY_LOOKAHEAD = 8
    private val lock = Any()

    data class MediaPlayRecord(
        val playCount: Int,
        val lastPlayedAt: Long,
    )

    internal fun historyKeyFor(media: AerialMedia): String {
        if (media.source == AerialMediaSource.YOUTUBE || media.metadata.approvedSegmentId.isNotBlank()) {
            return ""
        }
        return media.uri.toString().trim()
    }

    internal fun parseRecord(raw: Any?): MediaPlayRecord? {
        val text = raw as? String ?: return null
        val parts = text.split(':')
        if (parts.size != 2) return null
        val count = parts[0].toIntOrNull()?.takeIf { it > 0 } ?: return null
        val lastPlayedAt = parts[1].toLongOrNull()?.takeIf { it >= 0L } ?: return null
        return MediaPlayRecord(playCount = count, lastPlayedAt = lastPlayedAt)
    }

    internal fun encodeRecord(record: MediaPlayRecord): String = "${record.playCount}:${record.lastPlayedAt}"

    fun loadHistory(context: Context?): Map<String, MediaPlayRecord> {
        val appContext = context?.applicationContext ?: context ?: return emptyMap()
        val entries =
            runCatching {
                appContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)?.all
            }.onFailure { error ->
                Timber.w(error, "NonYouTubePlayHistory: Failed to read history")
            }.getOrNull() ?: return emptyMap()

        if (entries.isEmpty()) return emptyMap()
        val result = HashMap<String, MediaPlayRecord>(entries.size)
        for ((key, value) in entries) {
            val record = parseRecord(value) ?: continue
            result[key] = record
        }
        return result
    }

    fun recordPlayed(
        context: Context?,
        media: AerialMedia,
        nowMs: Long = System.currentTimeMillis(),
    ) {
        val key = historyKeyFor(media)
        if (key.isEmpty()) return
        val appContext = context?.applicationContext ?: context ?: return
        runCatching {
            val prefs = appContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE) ?: return
            synchronized(lock) {
                val previous = parseRecord(prefs.getString(key, null))
                val updated =
                    MediaPlayRecord(
                        playCount = (previous?.playCount ?: 0) + 1,
                        lastPlayedAt = nowMs,
                    )
                prefs.edit().putString(key, encodeRecord(updated)).apply()
            }
        }.onFailure { error ->
            Timber.w(error, "NonYouTubePlayHistory: Failed to record play for %s", key)
        }
    }

    fun orderByPlayHistory(
        context: Context?,
        media: List<AerialMedia>,
        shuffle: Boolean,
        random: Random = Random.Default,
    ): List<AerialMedia> {
        if (media.size < 2) return media
        val history = loadHistory(context)
        return orderMediaWithHistory(media, history, shuffle, random)
    }

    /**
     * Pure ordering policy:
     * 1. Partition strictly by `playCount` ascending so unseen items always lead across restarts.
     * 2. Within seen items (`playCount > 0`), group by coarse recency window so older plays return first.
     * 3. Within each window, interleave across sources and avoid adjacent identical scene/source runs.
     */
    internal fun orderMediaWithHistory(
        media: List<AerialMedia>,
        history: Map<String, MediaPlayRecord>,
        shuffle: Boolean,
        random: Random = Random.Default,
    ): List<AerialMedia> {
        if (media.size < 2 || (!shuffle && history.isEmpty())) return media

        val byPlayCount =
            media.groupBy { item ->
                val key = historyKeyFor(item)
                history[key]?.playCount ?: 0
            }

        val ordered = ArrayList<AerialMedia>(media.size)
        for (playCount in byPlayCount.keys.sorted()) {
            val tierItems = byPlayCount[playCount].orEmpty()
            if (!shuffle) {
                ordered +=
                    tierItems.sortedBy { item ->
                        history[historyKeyFor(item)]?.lastPlayedAt ?: 0L
                    }
                continue
            }

            if (playCount == 0) {
                val interleaved = MediaServiceHelper.weightedInterleavedShuffle(tierItems, random)
                ordered += spreadAdjacentVariety(interleaved)
            } else {
                val byRecencyBucket =
                    tierItems.groupBy { item ->
                        val lastPlayed = history[historyKeyFor(item)]?.lastPlayedAt ?: 0L
                        lastPlayed / RECENCY_BUCKET_MS
                    }
                for (bucket in byRecencyBucket.keys.sorted()) {
                    val bucketItems = byRecencyBucket[bucket].orEmpty()
                    val interleaved = MediaServiceHelper.weightedInterleavedShuffle(bucketItems, random)
                    ordered += spreadAdjacentVariety(interleaved)
                }
            }
        }
        return ordered
    }

    private fun spreadAdjacentVariety(items: List<AerialMedia>): List<AerialMedia> {
        if (items.size < 3) return items
        val remaining = items.toMutableList()
        val result = ArrayList<AerialMedia>(items.size)
        while (remaining.isNotEmpty()) {
            val prev = result.lastOrNull()
            val prevScene = prev?.metadata?.scene?.takeIf { it != SceneType.UNKNOWN }
            val limit = minOf(VARIETY_LOOKAHEAD, remaining.size)
            var pickIndex = 0
            if (prev != null) {
                var sceneOnlyFallback = -1
                for (idx in 0 until limit) {
                    val candidate = remaining[idx]
                    val differentSource = candidate.source != prev.source
                    val differentScene =
                        prevScene == null ||
                            candidate.metadata.scene == SceneType.UNKNOWN ||
                            candidate.metadata.scene != prevScene
                    if (differentSource && differentScene) {
                        pickIndex = idx
                        break
                    }
                    if (sceneOnlyFallback == -1 && differentScene) {
                        sceneOnlyFallback = idx
                    }
                }
                if (pickIndex == 0 && sceneOnlyFallback > 0) {
                    val first = remaining[0]
                    val firstSameScene = prevScene != null && first.metadata.scene == prevScene
                    if (firstSameScene) {
                        pickIndex = sceneOnlyFallback
                    }
                }
            }
            result += remaining.removeAt(pickIndex)
        }
        return result
    }
}
