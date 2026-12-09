package com.neilturner.aerialviews.services.projectivy

import java.net.URI
import java.net.URLDecoder
import java.nio.charset.StandardCharsets
import java.util.ArrayDeque
import kotlin.random.Random

/**
 * Pure planning, history-keying, diversity ranking, and URI-fragment helpers
 * for [WallpaperProviderService] so selection behavior is unit-testable on JVM.
 */
internal object ProjectivyWallpaperPlanner {
    const val MIN_PROJECTIVY_INTRO_SKIP_SECONDS = 30L
    const val INTRO_SKIP_MIN_DURATION_SECONDS = 60L
    const val INTRO_SKIP_END_GUARD_SECONDS = 20L
    const val CURATED_INTRO_SKIP_MIN_REMAINING_SECONDS = 60L
    const val MIN_YOUTUBE_ROTATION_DELAY_MS = 5 * 60_000L
    const val DEFAULT_MAX_YOUTUBE_ROTATION_MINUTES = 8
    const val DEFAULT_BATCH_SIZE = 8
    const val DEFAULT_BATCH_LOOKAHEAD = 16

    /**
     * Collects a contiguous prefix of up to [maxExtraCount] already-ready unique candidates without
     * jumping past unready items (which would distort configured 1:1 / 4:1 / 8:1 source mix ratios),
     * returning the collected items and the number of leading candidates consumed/skipped.
     */
    suspend fun <T> collectAdditionalReadyBatch(
        remainingCandidates: List<T>,
        primaryKey: String,
        historyKeySelector: (T) -> String,
        maxExtraCount: Int = DEFAULT_BATCH_SIZE - 1,
        maxLookahead: Int = DEFAULT_BATCH_LOOKAHEAD,
        shouldSkip: (T) -> Boolean = { false },
        tryResolveReady: suspend (T) -> T?,
    ): Pair<List<T>, Int> {
        if (maxExtraCount <= 0 || maxLookahead <= 0 || remainingCandidates.isEmpty()) {
            return emptyList<T>() to 0
        }
        val seenKeys = mutableSetOf<String>()
        if (primaryKey.isNotBlank()) {
            seenKeys += primaryKey
        }
        val collected = mutableListOf<T>()
        var scanned = 0
        for (candidate in remainingCandidates.take(maxLookahead)) {
            val key = historyKeySelector(candidate)
            if ((key.isNotBlank() && key in seenKeys) || shouldSkip(candidate)) {
                scanned += 1
                continue
            }
            // Stop at the first unready slot so uncached YouTube items keep their turn in
            // 1:1, 4:1, or 8:1 order instead of pulling later non-YouTube items forward.
            val resolved = tryResolveReady(candidate) ?: break
            scanned += 1
            if (key.isNotBlank()) {
                seenKeys += key
            }
            collected += resolved
            if (collected.size >= maxExtraCount) {
                break
            }
        }
        return collected to scanned
    }

    data class PlaybackWindow(
        val startSeconds: Long = 0L,
        val endSeconds: Long? = null,
    )

    fun historyKeyForMedia(
        rawUri: String,
        approvedSegmentId: String,
        youtubeVideoId: String?,
    ): String {
        val segmentId = approvedSegmentId.trim()
        if (segmentId.isNotBlank()) {
            return "seg:$segmentId"
        }
        val normalizedVideoId = youtubeVideoId?.trim().orEmpty()
        if (normalizedVideoId.isNotBlank()) {
            return "yt:$normalizedVideoId"
        }
        return historyKeyForUri(rawUri)
    }

    fun historyKeyForUri(uri: String): String {
        extractFragmentOrQueryParameter(uri, "seg")
            ?.let { return "seg:$it" }
        extractYouTubeVideoId(uri)
            ?.let { return "yt:$it" }
        val parsed = runCatching { URI(uri) }.getOrNull()
        val host = parsed?.host.orEmpty().lowercase()
        if (host.contains("googlevideo.com")) {
            extractQueryParameter(uri, "id")
                ?.substringBefore('.')
                ?.takeIf(String::isNotBlank)
                ?.let { return "yt:$it" }
        }
        return uri.substringBefore('#').substringBefore('?').ifBlank { uri }
    }

    fun extractYouTubeVideoId(uri: String): String? {
        extractFragmentOrQueryParameter(uri, "yt")?.let { return it }
        extractFragmentOrQueryParameter(uri, "videoId")?.let { return it }

        val parsed = runCatching { URI(uri) }.getOrNull() ?: return null
        val host = parsed.host.orEmpty().lowercase()
        if (host.contains("youtube.com")) {
            extractQueryParameter(uri, "v")?.let { return it }
        }
        if (host.contains("youtu.be")) {
            val pathSegment =
                parsed.path
                    .orEmpty()
                    .trim('/')
                    .substringAfterLast('/')
            if (pathSegment.isNotBlank()) {
                return pathSegment
            }
        }
        return null
    }

    fun <T> prioritizeCandidates(
        candidates: List<T>,
        historyKeySelector: (T) -> String,
        videoIdSelector: (T) -> String?,
        recentHistoryOrder: Map<String, Int>,
        recentVideoOrder: Map<String, Int>,
        rotationCursor: Int = 0,
    ): Pair<List<T>, Int> {
        if (candidates.size <= 1) {
            return candidates to rotationCursor
        }
        if (recentHistoryOrder.isEmpty() && recentVideoOrder.isEmpty()) {
            val safeStart = ((System.currentTimeMillis() / 1000L) % candidates.size.toLong()).toInt()
            val index = if (rotationCursor > 0) rotationCursor % candidates.size else safeStart
            val nextCursor = (index + 1) % candidates.size
            return (candidates.drop(index) + candidates.take(index)) to nextCursor
        }

        val unseenBoth = mutableListOf<T>()
        val unseenSegmentOnly = mutableListOf<T>()
        val seenSegments = mutableListOf<T>()

        candidates.forEach { candidate ->
            val key = historyKeySelector(candidate)
            val videoId = videoIdSelector(candidate)
            if (key in recentHistoryOrder) {
                seenSegments += candidate
            } else if (!videoId.isNullOrBlank() && videoId in recentVideoOrder) {
                unseenSegmentOnly += candidate
            } else {
                unseenBoth += candidate
            }
        }

        val sortedUnseenSegmentOnly =
            unseenSegmentOnly.sortedBy { candidate ->
                recentVideoOrder[videoIdSelector(candidate)] ?: Int.MAX_VALUE
            }
        val sortedSeen =
            seenSegments.sortedBy { candidate ->
                recentHistoryOrder[historyKeySelector(candidate)] ?: Int.MAX_VALUE
            }

        val combined = unseenBoth + sortedUnseenSegmentOnly + sortedSeen
        if (unseenBoth.isNotEmpty() || sortedUnseenSegmentOnly.isNotEmpty()) {
            return combined to rotationCursor
        }

        val index = ((rotationCursor % combined.size) + combined.size) % combined.size
        val nextCursor = (index + 1) % combined.size
        return (combined.drop(index) + combined.take(index)) to nextCursor
    }

    private fun adjustedCuratedStartSeconds(
        approvedStartMs: Long,
        approvedEndMs: Long,
    ): Pair<Long, Long?> {
        var startSeconds = (approvedStartMs / 1000L).coerceAtLeast(0L)
        val endSeconds = (approvedEndMs / 1000L).takeIf { it > startSeconds }
        if (startSeconds < MIN_PROJECTIVY_INTRO_SKIP_SECONDS &&
            endSeconds != null &&
            endSeconds - MIN_PROJECTIVY_INTRO_SKIP_SECONDS >= CURATED_INTRO_SKIP_MIN_REMAINING_SECONDS
        ) {
            startSeconds = MIN_PROJECTIVY_INTRO_SKIP_SECONDS
        }
        return startSeconds to endSeconds
    }

    fun resolveStartOffsetSeconds(
        approvedSegmentId: String,
        approvedStartMs: Long,
        approvedEndMs: Long,
        knownDurationSeconds: Long,
        playbackLengthMode: String,
        playbackMaxMinutes: Int,
    ): Long =
        resolveAdjustedWindow(
            approvedSegmentId = approvedSegmentId,
            approvedStartMs = approvedStartMs,
            approvedEndMs = approvedEndMs,
            knownDurationSeconds = knownDurationSeconds,
            playbackLengthMode = playbackLengthMode,
            playbackMaxMinutes = playbackMaxMinutes,
        ).startSeconds

    fun buildTimeFragment(
        approvedSegmentId: String,
        approvedStartMs: Long,
        approvedEndMs: Long,
        knownDurationSeconds: Long,
        playbackLengthMode: String,
        playbackMaxMinutes: Int,
    ): String? {
        val adjusted =
            resolveAdjustedWindow(
                approvedSegmentId = approvedSegmentId,
                approvedStartMs = approvedStartMs,
                approvedEndMs = approvedEndMs,
                knownDurationSeconds = knownDurationSeconds,
                playbackLengthMode = playbackLengthMode,
                playbackMaxMinutes = playbackMaxMinutes,
            )
        return when {
            adjusted.endSeconds != null -> "t=${adjusted.startSeconds},${adjusted.endSeconds}"
            adjusted.startSeconds > 0L -> "t=${adjusted.startSeconds}"
            else -> null
        }
    }

    private fun resolveAdjustedWindow(
        approvedSegmentId: String,
        approvedStartMs: Long,
        approvedEndMs: Long,
        knownDurationSeconds: Long,
        playbackLengthMode: String,
        playbackMaxMinutes: Int,
    ): PlaybackWindow {
        if (approvedSegmentId.isNotBlank()) {
            val (startSeconds, endSeconds) = adjustedCuratedStartSeconds(approvedStartMs, approvedEndMs)
            return PlaybackWindow(startSeconds = startSeconds, endSeconds = endSeconds)
        }

        val window =
            resolvePlaybackWindow(
                knownDurationSeconds = knownDurationSeconds,
                playbackLengthMode = playbackLengthMode,
                playbackMaxMinutes = playbackMaxMinutes,
                stableSeedKey = "",
            )
        val adjustedStart =
            adjustStartForIntroSkip(
                startSeconds = window.startSeconds,
                endSeconds = window.endSeconds,
                knownDurationSeconds = knownDurationSeconds,
            )
        val adjustedEnd = window.endSeconds?.takeIf { it > adjustedStart }
        return PlaybackWindow(startSeconds = adjustedStart, endSeconds = adjustedEnd)
    }

    fun resolvePlaybackWindow(
        knownDurationSeconds: Long,
        playbackLengthMode: String,
        playbackMaxMinutes: Int,
        stableSeedKey: String,
    ): PlaybackWindow {
        val normalizedMode = playbackLengthMode.trim().lowercase()
        val maxSeconds = playbackMaxMinutes.toLong() * 60L
        return when (normalizedMode) {
            "full" -> {
                PlaybackWindow()
            }

            "segment" -> {
                if (knownDurationSeconds > maxSeconds && maxSeconds > 0L) {
                    val maxStart = (knownDurationSeconds - maxSeconds).coerceAtLeast(0L)
                    val startSeconds =
                        if (maxStart <= 0L) {
                            0L
                        } else {
                            val positiveHash = stableSeedKey.hashCode().toLong() and 0x7fffffffL
                            positiveHash % (maxStart + 1L)
                        }
                    PlaybackWindow(startSeconds = startSeconds, endSeconds = startSeconds + maxSeconds)
                } else {
                    PlaybackWindow()
                }
            }

            else -> {
                if (maxSeconds <= 0L) {
                    PlaybackWindow()
                } else if (knownDurationSeconds <= 0L || knownDurationSeconds > maxSeconds) {
                    PlaybackWindow(endSeconds = maxSeconds)
                } else {
                    PlaybackWindow()
                }
            }
        }
    }

    fun adjustStartForIntroSkip(
        startSeconds: Long,
        endSeconds: Long?,
        knownDurationSeconds: Long,
    ): Long {
        if (MIN_PROJECTIVY_INTRO_SKIP_SECONDS <= 0L) {
            return startSeconds
        }
        val effectiveEnd = endSeconds ?: knownDurationSeconds.takeIf { it > 0L } ?: return MIN_PROJECTIVY_INTRO_SKIP_SECONDS
        val playableDuration = (effectiveEnd - startSeconds).coerceAtLeast(0L)
        if (playableDuration < INTRO_SKIP_MIN_DURATION_SECONDS) {
            return startSeconds
        }
        val maxAllowedStart = (effectiveEnd - INTRO_SKIP_END_GUARD_SECONDS).coerceAtLeast(startSeconds)
        return (startSeconds + MIN_PROJECTIVY_INTRO_SKIP_SECONDS).coerceAtMost(maxAllowedStart)
    }

    fun buildWallpaperUri(
        rawUri: String,
        isYouTubeVideo: Boolean,
        timeFragment: String?,
        youtubeVideoId: String?,
        approvedSegmentId: String,
    ): String {
        if (!isYouTubeVideo) {
            return rawUri
        }
        val cleanVideoId = youtubeVideoId?.trim()?.takeIf(String::isNotBlank)
        val cleanSegmentId = approvedSegmentId.trim().takeIf(String::isNotBlank)
        // Put t= first so fragment parsers matching prefixes like "#t=" see it immediately.
        val fragments =
            listOfNotNull(
                timeFragment?.takeIf(String::isNotBlank),
                cleanVideoId?.let { "yt=$it" },
                cleanSegmentId?.let { "seg=$it" },
            ).joinToString("&").takeIf(String::isNotBlank) ?: return rawUri

        val parsed = runCatching { URI(rawUri) }.getOrNull()
        val host = parsed?.host.orEmpty().lowercase()
        if (host.contains("youtube.com") || host.contains("youtu.be")) {
            val separator = if (rawUri.contains('?')) "&" else "?"
            return "$rawUri$separator$fragments"
        }
        return if (rawUri.contains('#')) "$rawUri&$fragments" else "$rawUri#$fragments"
    }

    /**
     * Resolves the auto-rotation delay for a YouTube wallpaper in Projectivy, clamped to
     * [5 minutes .. maxOf(5 minutes, playbackMaxMinutes)] so YouTube segments rotate every
     * 5–8 minutes even when Projectivy's global "Ignore timer" is enabled.
     */
    fun resolveYouTubeRotationDelayMs(
        approvedSegmentId: String,
        approvedStartMs: Long,
        approvedEndMs: Long,
        playbackMaxMinutes: Int,
    ): Long {
        val maxDelayMs =
            maxOf(
                MIN_YOUTUBE_ROTATION_DELAY_MS,
                playbackMaxMinutes.coerceAtLeast(1).toLong() * 60_000L,
            )
        if (approvedSegmentId.isBlank() || approvedEndMs <= approvedStartMs) {
            return maxDelayMs
        }
        val (startSeconds, endSeconds) = adjustedCuratedStartSeconds(approvedStartMs, approvedEndMs)
        val clipDurationMs =
            if (endSeconds != null) {
                (endSeconds - startSeconds) * 1000L
            } else {
                approvedEndMs - approvedStartMs
            }
        return clipDurationMs.coerceIn(MIN_YOUTUBE_ROTATION_DELAY_MS, maxDelayMs)
    }

    /**
     * Re-interleaves candidates across providers while keeping curated YouTube's unseen-first,
     * source-diverse ordering intact so multi-segment compilations do not crowd out 1-segment videos.
     */
    fun <T, K> interleavePreservingCuratedYouTube(
        candidates: List<T>,
        sourceSelector: (T) -> K,
        isCuratedYouTube: (T) -> Boolean,
        shuffle: Boolean,
        random: Random = Random.Default,
    ): List<T> {
        if (candidates.size <= 1) {
            return candidates
        }
        val buckets = linkedMapOf<K, ArrayDeque<T>>()
        candidates.groupBy(sourceSelector).forEach { (source, items) ->
            val ordered =
                if (shuffle && !items.any(isCuratedYouTube)) {
                    items.shuffled(random)
                } else {
                    items
                }
            buckets[source] = ArrayDeque(ordered)
        }
        val providerOrder =
            if (shuffle && buckets.size > 1) {
                buckets.keys.shuffled(random).toMutableList()
            } else {
                buckets.keys.toMutableList()
            }
        val result = ArrayList<T>(candidates.size)
        while (providerOrder.isNotEmpty()) {
            val iterator = providerOrder.iterator()
            while (iterator.hasNext()) {
                val bucket = buckets[iterator.next()]
                if (bucket == null || bucket.isEmpty()) {
                    iterator.remove()
                } else {
                    result += bucket.removeFirst()
                }
            }
        }
        return result
    }

    fun isYouTubeHistoryKey(key: String): Boolean = key.startsWith("seg:") || key.startsWith("yt:")

    fun remainingYouTubeBeforeNonYouTube(
        recentHistoryKeysInOrder: List<String>,
        youtubeWeight: Int,
    ): Int {
        val youtubePerCycle =
            com.neilturner.aerialviews.providers.youtube
                .youTubeCycleCountForLevel(youtubeWeight)
        var trailingYouTube = 0
        for (i in recentHistoryKeysInOrder.lastIndex downTo 0) {
            if (!isYouTubeHistoryKey(recentHistoryKeysInOrder[i])) {
                break
            }
            trailingYouTube += 1
            if (trailingYouTube >= youtubePerCycle) {
                return 0
            }
        }
        return (youtubePerCycle - trailingYouTube).coerceAtLeast(0)
    }

    /**
     * Groups all non-YouTube AerialViews providers into one round-robin stream and interleaves
     * them with YouTube at 1:1 (level 1), 4:1 (level 2), or 8:1 (level 3).
     */
    fun <T, K> mixWithYouTubeWeight(
        candidates: List<T>,
        sourceSelector: (T) -> K,
        isYouTube: (T) -> Boolean,
        isCuratedYouTube: (T) -> Boolean,
        youtubeWeight: Int,
        shuffle: Boolean,
        random: Random = Random.Default,
        leadingYouTubeCount: Int? = null,
    ): List<T> {
        if (candidates.size <= 1) {
            return candidates
        }
        val youtubeItems = candidates.filter(isYouTube)
        val nonYouTubeItems = candidates.filterNot(isYouTube)
        val orderedYouTube =
            if (shuffle && youtubeItems.size > 1 && !youtubeItems.any(isCuratedYouTube)) {
                youtubeItems.shuffled(random)
            } else {
                youtubeItems
            }
        val orderedNonYouTube =
            interleavePreservingCuratedYouTube(
                candidates = nonYouTubeItems,
                sourceSelector = sourceSelector,
                isCuratedYouTube = isCuratedYouTube,
                shuffle = shuffle,
                random = random,
            )
        if (orderedYouTube.isEmpty()) return orderedNonYouTube
        if (orderedNonYouTube.isEmpty()) return orderedYouTube

        val youtubePerCycle =
            com.neilturner.aerialviews.providers.youtube
                .youTubeCycleCountForLevel(youtubeWeight)
        val ytQueue = ArrayDeque(orderedYouTube)
        val nonYtQueue = ArrayDeque(orderedNonYouTube)
        val mixed = ArrayList<T>(candidates.size)

        if (leadingYouTubeCount != null) {
            repeat(leadingYouTubeCount.coerceAtLeast(0)) {
                ytQueue.pollFirst()?.let { mixed += it }
            }
            if (nonYtQueue.isNotEmpty()) {
                nonYtQueue.pollFirst()?.let { mixed += it }
            }
        }

        while (ytQueue.isNotEmpty() && nonYtQueue.isNotEmpty()) {
            repeat(youtubePerCycle) {
                ytQueue.pollFirst()?.let { mixed += it }
            }
            nonYtQueue.pollFirst()?.let { mixed += it }
        }
        while (ytQueue.isNotEmpty()) mixed += ytQueue.removeFirst()
        while (nonYtQueue.isNotEmpty()) mixed += nonYtQueue.removeFirst()
        return mixed
    }

    private const val MAX_DIVERSITY_REORDER_ITEMS = 120
    private const val MAX_CREATOR_COOLDOWN_WINDOW = 28
    private const val MAX_THEME_COOLDOWN_WINDOW = 5

    /**
     * Reorders leading candidates so consecutive Projectivy serves avoid repeating
     * the same video ID, recent channels/creators, high-frequency mega-channels, or
     * clumping the same primary theme late in a pool cycle.
     */
    fun <T> applyRecentDiversity(
        candidates: List<T>,
        isSeen: (T) -> Boolean,
        videoIdSelector: (T) -> String?,
        creatorSelector: (T) -> String,
        primaryThemeSelector: (T) -> String,
        lastServedVideoId: String?,
        recentCreators: List<String>,
        recentPrimaryThemes: List<String>,
    ): List<T> {
        if (candidates.size <= 1) {
            return candidates
        }
        val tier = candidates.toMutableList()
        val tail = emptyList<T>()

        var prevVideoId = lastServedVideoId?.trim()?.takeIf(String::isNotBlank)
        val recentVideos = ArrayDeque<String>(MAX_CREATOR_COOLDOWN_WINDOW)
        if (prevVideoId != null) {
            recentVideos.addLast(prevVideoId)
        }
        var prevCreator =
            recentCreators
                .lastOrNull()
                ?.trim()
                ?.lowercase()
                .orEmpty()
        val creatorWindow = ArrayDeque<String>(MAX_CREATOR_COOLDOWN_WINDOW)
        recentCreators
            .asSequence()
            .map { it.trim().lowercase() }
            .filter(String::isNotEmpty)
            .toList()
            .takeLast(MAX_CREATOR_COOLDOWN_WINDOW)
            .forEach(creatorWindow::addLast)
        val themeWindow = ArrayDeque<String>(MAX_THEME_COOLDOWN_WINDOW)
        recentPrimaryThemes
            .asSequence()
            .map { it.trim().uppercase() }
            .filter(String::isNotEmpty)
            .toList()
            .takeLast(MAX_THEME_COOLDOWN_WINDOW)
            .forEach(themeWindow::addLast)
        var prevTheme = themeWindow.lastOrNull().orEmpty()
        var prev2Theme =
            recentPrimaryThemes
                .getOrNull(recentPrimaryThemes.lastIndex - 1)
                ?.trim()
                ?.uppercase()
                .orEmpty()
        val creatorCounts = HashMap<String, Int>()
        val themeCounts = HashMap<String, Int>()

        val pickCount = minOf(tier.size, MAX_DIVERSITY_REORDER_ITEMS)
        val reordered = ArrayList<T>(candidates.size)
        repeat(pickCount) {
            var bestIdx = 0
            var bestPenalty = Int.MAX_VALUE
            val scanLimit = minOf(tier.size, 300)
            for (i in 0 until scanLimit) {
                val item = tier[i]
                val vid = videoIdSelector(item)?.trim()?.takeIf(String::isNotBlank)
                val creator = creatorSelector(item).trim().lowercase()
                val theme = primaryThemeSelector(item).trim().uppercase()
                var penalty = 0
                if (isSeen(item)) penalty += 10_000
                if (vid != null && prevVideoId != null && vid == prevVideoId) penalty += 100_000
                if (creator.isNotEmpty() && prevCreator.isNotEmpty() && creator == prevCreator) penalty += 20_000
                if (vid != null && recentVideos.contains(vid)) penalty += 5_000
                if (theme.isNotEmpty() && prevTheme.isNotEmpty() && theme == prevTheme) penalty += 3_000
                if (creator.isNotEmpty()) {
                    val creatorRecency = lastPositionInDeque(creatorWindow, creator)
                    if (creatorRecency >= 0) {
                        val distanceFromEnd = creatorWindow.size - 1 - creatorRecency
                        // Treat distance 0..1 cleanly so non-YouTube entries (e.g. Apple between two YT clips) never mask prevCreator.
                        if (distanceFromEnd == 0 && creator != prevCreator) {
                            penalty += 20_000
                        } else if (distanceFromEnd == 1) {
                            penalty += 15_000
                        } else {
                            penalty += 400 + (creatorRecency + 1) * 40
                        }
                    }
                    penalty += (creatorCounts[creator] ?: 0) * 250
                }
                if (theme.isNotEmpty()) {
                    if (prev2Theme.isNotEmpty() && theme == prev2Theme) penalty += 300
                    val themeRecency = lastPositionInDeque(themeWindow, theme)
                    if (themeRecency >= 0) {
                        penalty += 80 + (themeRecency + 1) * 30
                    }
                    penalty += (themeCounts[theme] ?: 0) * 15
                }
                if (penalty < bestPenalty) {
                    bestPenalty = penalty
                    bestIdx = i
                    if (bestPenalty == 0) {
                        break
                    }
                }
            }
            val chosen = tier.removeAt(bestIdx)
            reordered += chosen
            val chosenVid = videoIdSelector(chosen)?.trim()?.takeIf(String::isNotBlank)
            if (chosenVid != null) {
                prevVideoId = chosenVid
                recentVideos.remove(chosenVid)
                recentVideos.addLast(chosenVid)
                while (recentVideos.size > MAX_CREATOR_COOLDOWN_WINDOW) {
                    recentVideos.removeFirst()
                }
            }
            val chosenCreator = creatorSelector(chosen).trim().lowercase()
            if (chosenCreator.isNotEmpty()) {
                prevCreator = chosenCreator
                creatorCounts[chosenCreator] = (creatorCounts[chosenCreator] ?: 0) + 1
                creatorWindow.remove(chosenCreator)
                creatorWindow.addLast(chosenCreator)
                while (creatorWindow.size > MAX_CREATOR_COOLDOWN_WINDOW) {
                    creatorWindow.removeFirst()
                }
            }
            val chosenTheme = primaryThemeSelector(chosen).trim().uppercase()
            if (chosenTheme.isNotEmpty()) {
                prev2Theme = prevTheme
                prevTheme = chosenTheme
                themeCounts[chosenTheme] = (themeCounts[chosenTheme] ?: 0) + 1
                themeWindow.addLast(chosenTheme)
                while (themeWindow.size > MAX_THEME_COOLDOWN_WINDOW) {
                    themeWindow.removeFirst()
                }
            }
        }
        reordered.addAll(tier)
        reordered.addAll(tail)
        return reordered
    }

    private fun lastPositionInDeque(
        deque: ArrayDeque<String>,
        target: String,
    ): Int {
        var idx = 0
        var lastMatch = -1
        for (item in deque) {
            if (item == target) {
                lastMatch = idx
            }
            idx += 1
        }
        return lastMatch
    }

    private fun extractFragmentOrQueryParameter(
        uri: String,
        key: String,
    ): String? {
        extractQueryParameter(uri, key)?.let { return it }
        val fragment = uri.substringAfter('#', "")
        if (fragment.isBlank()) return null
        return findParamInPairs(fragment, key)
    }

    private fun extractQueryParameter(
        uri: String,
        key: String,
    ): String? {
        val withoutFragment = uri.substringBefore('#')
        val query = withoutFragment.substringAfter('?', "")
        if (query.isBlank()) return null
        return findParamInPairs(query, key)
    }

    private fun findParamInPairs(
        encodedPairs: String,
        key: String,
    ): String? =
        encodedPairs
            .split('&')
            .asSequence()
            .mapNotNull { part ->
                val pieces = part.split('=', limit = 2)
                if (pieces.size != 2) return@mapNotNull null
                val paramKey = pieces[0].trim()
                if (!paramKey.equals(key, ignoreCase = true)) return@mapNotNull null
                val decoded =
                    runCatching {
                        URLDecoder.decode(pieces[1].trim(), StandardCharsets.UTF_8.name())
                    }.getOrDefault(pieces[1].trim())
                decoded.takeIf(String::isNotBlank)
            }.firstOrNull()
}
