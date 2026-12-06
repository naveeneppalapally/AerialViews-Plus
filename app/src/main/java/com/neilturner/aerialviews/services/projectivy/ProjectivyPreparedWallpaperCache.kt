package com.neilturner.aerialviews.services.projectivy

internal enum class CandidatePoolFreshness {
    EMPTY,
    STALE_USABLE,
    FRESH,
}

internal data class PreparedWallpaperEntry<M, W>(
    val media: M,
    val wallpaper: W,
    val upcomingCandidates: List<M>,
    val nextRotationCursor: Int?,
    val configSignature: String,
    val preparedAtMs: Long,
    val maxAgeMs: Long,
    val additionalItems: List<Pair<M, W>> = emptyList(),
) {
    fun allItems(): List<Pair<M, W>> = listOf(media to wallpaper) + additionalItems

    fun isValid(
        expectedSignature: String,
        nowMs: Long,
    ): Boolean =
        configSignature == expectedSignature &&
            nowMs >= preparedAtMs &&
            nowMs - preparedAtMs < maxAgeMs
}

internal object ProjectivyPreparedWallpaperCache {
    const val PREPARED_YOUTUBE_MAX_AGE_MS = 120L * 60_000L
    const val PREPARED_STATIC_MAX_AGE_MS = 24L * 60L * 60_000L

    fun maxAgeMsFor(isYouTubeVideo: Boolean): Long =
        if (isYouTubeVideo) {
            PREPARED_YOUTUBE_MAX_AGE_MS
        } else {
            PREPARED_STATIC_MAX_AGE_MS
        }

    fun <M> assessCandidatePool(
        candidates: List<M>,
        cachedAtMs: Long,
        nowMs: Long,
        ttlMs: Long,
        hasUnseenInPool: Boolean,
    ): CandidatePoolFreshness {
        if (candidates.isEmpty()) {
            return CandidatePoolFreshness.EMPTY
        }
        val withinTtl = nowMs >= cachedAtMs && nowMs - cachedAtMs < ttlMs
        return if (withinTtl && (hasUnseenInPool || candidates.size <= 1)) {
            CandidatePoolFreshness.FRESH
        } else {
            CandidatePoolFreshness.STALE_USABLE
        }
    }
}
