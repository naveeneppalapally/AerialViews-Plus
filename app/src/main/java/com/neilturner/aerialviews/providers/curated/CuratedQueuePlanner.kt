package com.neilturner.aerialviews.providers.curated

import kotlin.random.Random

/**
 * Pure queue-planning and reservation-TTL policy for curated YouTube segments.
 *
 * Keeps unseen segments ahead of replayed ones, interleaves across source videos so
 * multi-hour uploads do not play back-to-back, and expires unrendered/stalled reservations.
 */
object CuratedQueuePlanner {
    const val ARMED_RESERVATION_TTL_MS = 5 * 60_000L
    const val PLAYING_RESERVATION_TTL_MS = 2 * 60 * 60_000L
    const val UNCERTAIN_QUARANTINE_TTL_MS = 15 * 60_000L

    data class PlannedSegment(
        val segment: ApprovedSegment,
        val interval: FootageInterval,
        val playCount: Int,
        val lastPlayedAt: Long,
    )

    data class RecentPlaybackSeed(
        val primaryTheme: String,
        val themes: Set<String>,
        val creatorKey: String,
    )

    internal fun normalizeCreatorKey(creatorName: String): String {
        val trimmed = creatorName.trim()
        if (trimmed.isEmpty() || trimmed.equals("youtube", ignoreCase = true)) {
            return ""
        }
        return trimmed.lowercase()
    }

    fun isBlockingExecution(
        row: PlaybackExecution,
        nowMs: Long,
    ): Boolean {
        val ageMs = (nowMs - row.updatedAt).coerceAtLeast(0L)
        return when (row.status) {
            "RESERVED", "ARMED" -> ageMs < ARMED_RESERVATION_TTL_MS
            "PLAYING" -> ageMs < PLAYING_RESERVATION_TTL_MS
            "UNCERTAIN" -> ageMs < UNCERTAIN_QUARANTINE_TTL_MS
            else -> false
        }
    }

    fun isInFlightExecution(
        row: PlaybackExecution,
        nowMs: Long,
    ): Boolean = row.status in IN_FLIGHT_STATUSES && isBlockingExecution(row, nowMs)

    fun allBlockers(
        ledger: List<FootageReservation>,
        watched: List<WatchedSpan>,
        executions: List<PlaybackExecution>,
        nowMs: Long,
    ): List<FootageReservation> =
        ledger +
            watched.map { it.blocker() } +
            executions.filter { isBlockingExecution(it, nowMs) }.map { it.blocker() }

    fun activeInFlightBlockers(
        executions: List<PlaybackExecution>,
        nowMs: Long,
    ): List<FootageReservation> = executions.filter { isInFlightExecution(it, nowMs) }.map { it.blocker() }

    fun overlapsAny(
        sourceId: String,
        sourceStartMs: Long,
        sourceEndMs: Long,
        footageId: String,
        footageStartMs: Long,
        footageEndMs: Long,
        segments: List<ApprovedSegment>,
    ): Boolean =
        segments.any { segment ->
            (sourceId == segment.sourceId && sourceStartMs < segment.endMs && segment.startMs < sourceEndMs) ||
                (footageId == segment.footageId && footageStartMs < segment.footageEndMs && segment.footageStartMs < footageEndMs)
        }

    fun orderWithSourceDiversity(
        candidates: List<Pair<ApprovedSegment, FootageInterval>>,
        historyBySegmentId: Map<String, SegmentPlayHistory>,
        allHistoryBySourceId: Map<String, Long> = emptyMap(),
        shuffle: Boolean = false,
        random: Random = Random.Default,
        creatorBySourceId: Map<String, String> = emptyMap(),
        recentSeeds: List<RecentPlaybackSeed> = emptyList(),
    ): List<PlannedSegment> {
        if (candidates.isEmpty()) return emptyList()

        val planned =
            candidates.map { (segment, interval) ->
                val history = historyBySegmentId[segment.segmentId]
                val tags = parsedTagList(segment.themes)
                PlannedEntry(
                    segment = segment,
                    interval = interval,
                    playCount = history?.playCount ?: 0,
                    lastPlayedAt = history?.lastPlayedAt ?: 0L,
                    primaryTheme = tags.firstOrNull { it != "OTHER" } ?: tags.firstOrNull().orEmpty(),
                    themesSet = tags.toSet(),
                    creatorKey = normalizeCreatorKey(creatorBySourceId[segment.sourceId].orEmpty()),
                )
            }

        val grouped =
            planned.groupBy { it.segment.sourceId }.map { (sourceId, items) ->
                val orderedItems =
                    if (shuffle) {
                        items.shuffled(random).sortedWith(compareBy<PlannedEntry> { it.playCount }.thenBy { it.lastPlayedAt })
                    } else {
                        items.sortedWith(
                            compareBy<PlannedEntry> { it.playCount }
                                .thenBy { it.lastPlayedAt }
                                .thenBy { it.segment.startMs },
                        )
                    }
                val minPlayCount = orderedItems.minOf { it.playCount }
                val minLastPlayed = orderedItems.minOf { it.lastPlayedAt }
                val sourceMaxLastPlayed =
                    maxOf(
                        allHistoryBySourceId[sourceId] ?: 0L,
                        orderedItems.maxOf { it.lastPlayedAt },
                    )
                SourceGroup(
                    sourceId = sourceId,
                    minPlayCount = minPlayCount,
                    minLastPlayedAt = minLastPlayed,
                    sourceLastPlayedAt = sourceMaxLastPlayed,
                    items = orderedItems,
                )
            }

        val orderedGroups =
            if (shuffle) {
                grouped.shuffled(random).sortedWith(
                    compareBy<SourceGroup> { it.minPlayCount }
                        .thenBy { it.minLastPlayedAt }
                        .thenBy { it.sourceLastPlayedAt },
                )
            } else {
                grouped.sortedWith(
                    compareBy<SourceGroup> { it.minPlayCount }
                        .thenBy { it.minLastPlayedAt }
                        .thenBy { it.sourceLastPlayedAt }
                        .thenBy { it.sourceId },
                )
            }

        val activeQueues =
            orderedGroups
                .mapIndexedNotNull { index, group ->
                    if (group.items.isEmpty()) {
                        null
                    } else {
                        MutableSourceGroup(
                            orderIndex = index,
                            items = ArrayDeque(group.items),
                        )
                    }
                }.toMutableList()
        val remainingPrimaryThemeCounts = HashMap<String, Int>(planned.size.coerceAtLeast(16))
        val remainingCreatorCounts = HashMap<String, Int>(planned.size.coerceAtLeast(16))
        planned.forEach { item ->
            if (item.primaryTheme.isNotEmpty()) {
                remainingPrimaryThemeCounts[item.primaryTheme] =
                    (remainingPrimaryThemeCounts[item.primaryTheme] ?: 0) + 1
            }
            if (item.creatorKey.isNotEmpty()) {
                remainingCreatorCounts[item.creatorKey] =
                    (remainingCreatorCounts[item.creatorKey] ?: 0) + 1
            }
        }

        val result = ArrayList<PlannedSegment>(planned.size)
        var totalRemaining = planned.size
        val lastSeed = recentSeeds.lastOrNull()
        val secondLastSeed = recentSeeds.getOrNull(recentSeeds.lastIndex - 1)
        var prevPrimaryTheme = lastSeed?.primaryTheme.orEmpty()
        var prev2PrimaryTheme = secondLastSeed?.primaryTheme.orEmpty()
        var prevThemes: Set<String> = lastSeed?.themes.orEmpty()
        var prevCreatorKey = lastSeed?.creatorKey.orEmpty()
        val recentCreators = ArrayDeque<String>(CREATOR_COOLDOWN_WINDOW)
        recentSeeds
            .asSequence()
            .map { normalizeCreatorKey(it.creatorKey) }
            .filter { it.isNotEmpty() }
            .toList()
            .takeLast(CREATOR_COOLDOWN_WINDOW)
            .forEach { recentCreators.addLast(it) }

        while (totalRemaining > 0 && activeQueues.isNotEmpty()) {
            var chosenIndex = 0
            var chosen = activeQueues[0]
            var chosenHead = chosen.items.first()
            var chosenRecency = recencyKey(chosenHead.lastPlayedAt, shuffle)
            var chosenCreatorHard = creatorHardPenalty(chosenHead.creatorKey, prevCreatorKey)
            var chosenHard = hardClashPenalty(chosenHead.primaryTheme, prevPrimaryTheme)
            var chosenCreatorMajority = majorityGuardPenalty(chosenHead.creatorKey, remainingCreatorCounts, totalRemaining)
            var chosenMajority = majorityGuardPenalty(chosenHead.primaryTheme, remainingPrimaryThemeCounts, totalRemaining)
            var chosenCreatorCooldown = creatorCooldownPenalty(chosenHead.creatorKey, recentCreators)
            var chosenSoft = softClashPenaltyPrecomputed(chosenHead.primaryTheme, chosenHead.themesSet, prev2PrimaryTheme, prevThemes)

            for (i in 1 until activeQueues.size) {
                val candidate = activeQueues[i]
                val candidateHead = candidate.items.first()
                var candidateRecency = -1L
                var candidateCreatorHard = -1
                var candidateHard = -1
                var candidateCreatorMajority = -1
                var candidateMajority = -1
                var candidateCreatorCooldown = -1
                var candidateSoft = -1

                val better =
                    when {
                        candidateHead.playCount != chosenHead.playCount -> {
                            candidateHead.playCount < chosenHead.playCount
                        }

                        candidate.round != chosen.round -> {
                            candidate.round < chosen.round
                        }

                        else -> {
                            candidateRecency = recencyKey(candidateHead.lastPlayedAt, shuffle)
                            if (candidateRecency != chosenRecency) {
                                candidateRecency < chosenRecency
                            } else {
                                candidateCreatorHard = creatorHardPenalty(candidateHead.creatorKey, prevCreatorKey)
                                if (candidateCreatorHard != chosenCreatorHard) {
                                    candidateCreatorHard < chosenCreatorHard
                                } else {
                                    candidateHard = hardClashPenalty(candidateHead.primaryTheme, prevPrimaryTheme)
                                    if (candidateHard != chosenHard) {
                                        candidateHard < chosenHard
                                    } else {
                                        candidateCreatorMajority =
                                            majorityGuardPenalty(candidateHead.creatorKey, remainingCreatorCounts, totalRemaining)
                                        if (candidateCreatorMajority != chosenCreatorMajority) {
                                            candidateCreatorMajority < chosenCreatorMajority
                                        } else {
                                            candidateMajority =
                                                majorityGuardPenalty(
                                                    candidateHead.primaryTheme,
                                                    remainingPrimaryThemeCounts,
                                                    totalRemaining,
                                                )
                                            if (candidateMajority != chosenMajority) {
                                                candidateMajority < chosenMajority
                                            } else {
                                                candidateCreatorCooldown = creatorCooldownPenalty(candidateHead.creatorKey, recentCreators)
                                                if (candidateCreatorCooldown != chosenCreatorCooldown) {
                                                    candidateCreatorCooldown < chosenCreatorCooldown
                                                } else {
                                                    candidateSoft =
                                                        softClashPenaltyPrecomputed(
                                                            candidateHead.primaryTheme,
                                                            candidateHead.themesSet,
                                                            prev2PrimaryTheme,
                                                            prevThemes,
                                                        )
                                                    if (candidateSoft != chosenSoft) {
                                                        candidateSoft < chosenSoft
                                                    } else {
                                                        candidate.orderIndex < chosen.orderIndex
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }

                if (better) {
                    chosenIndex = i
                    chosen = candidate
                    chosenHead = candidateHead
                    chosenRecency = if (candidateRecency >= 0L) candidateRecency else recencyKey(candidateHead.lastPlayedAt, shuffle)
                    chosenCreatorHard =
                        if (candidateCreatorHard >= 0) {
                            candidateCreatorHard
                        } else {
                            creatorHardPenalty(candidateHead.creatorKey, prevCreatorKey)
                        }
                    chosenHard =
                        if (candidateHard >= 0) {
                            candidateHard
                        } else {
                            hardClashPenalty(candidateHead.primaryTheme, prevPrimaryTheme)
                        }
                    chosenCreatorMajority =
                        if (candidateCreatorMajority >= 0) {
                            candidateCreatorMajority
                        } else {
                            majorityGuardPenalty(candidateHead.creatorKey, remainingCreatorCounts, totalRemaining)
                        }
                    chosenMajority =
                        if (candidateMajority >= 0) {
                            candidateMajority
                        } else {
                            majorityGuardPenalty(candidateHead.primaryTheme, remainingPrimaryThemeCounts, totalRemaining)
                        }
                    chosenCreatorCooldown =
                        if (candidateCreatorCooldown >= 0) {
                            candidateCreatorCooldown
                        } else {
                            creatorCooldownPenalty(candidateHead.creatorKey, recentCreators)
                        }
                    chosenSoft =
                        if (candidateSoft >= 0) {
                            candidateSoft
                        } else {
                            softClashPenaltyPrecomputed(
                                candidateHead.primaryTheme,
                                candidateHead.themesSet,
                                prev2PrimaryTheme,
                                prevThemes,
                            )
                        }
                }
            }

            val picked = chosen.items.removeFirst()
            if (chosen.items.isEmpty()) {
                activeQueues.removeAt(chosenIndex)
            } else {
                chosen.round += 1
            }
            totalRemaining -= 1

            val pickedPrimary = picked.primaryTheme
            if (pickedPrimary.isNotEmpty()) {
                val updated = (remainingPrimaryThemeCounts[pickedPrimary] ?: 0) - 1
                if (updated > 0) {
                    remainingPrimaryThemeCounts[pickedPrimary] = updated
                } else {
                    remainingPrimaryThemeCounts.remove(pickedPrimary)
                }
            }
            if (picked.creatorKey.isNotEmpty()) {
                val updatedCreator = (remainingCreatorCounts[picked.creatorKey] ?: 0) - 1
                if (updatedCreator > 0) {
                    remainingCreatorCounts[picked.creatorKey] = updatedCreator
                } else {
                    remainingCreatorCounts.remove(picked.creatorKey)
                }
            }
            prev2PrimaryTheme = prevPrimaryTheme
            prevPrimaryTheme = pickedPrimary
            prevThemes = picked.themesSet
            prevCreatorKey = picked.creatorKey
            if (picked.creatorKey.isNotEmpty()) {
                recentCreators.remove(picked.creatorKey)
                recentCreators.addLast(picked.creatorKey)
                while (recentCreators.size > CREATOR_COOLDOWN_WINDOW) {
                    recentCreators.removeFirst()
                }
            }
            result +=
                PlannedSegment(
                    segment = picked.segment,
                    interval = picked.interval,
                    playCount = picked.playCount,
                    lastPlayedAt = picked.lastPlayedAt,
                )
        }
        return result
    }

    internal fun parsedThemes(themesString: String): Set<String> = parsedTagList(themesString).toSet()

    internal fun primaryThemeOf(themesString: String): String {
        val tags = parsedTagList(themesString)
        return tags.firstOrNull { it != "OTHER" } ?: tags.firstOrNull().orEmpty()
    }

    private fun parsedTagList(themesString: String): List<String> =
        themesString
            .split(',')
            .map { it.trim().uppercase() }
            .filter { it.isNotEmpty() }

    private fun recencyKey(
        lastPlayedAt: Long,
        shuffle: Boolean,
    ): Long = if (shuffle) lastPlayedAt / RECENCY_BUCKET_MS else lastPlayedAt

    private fun majorityGuardPenalty(
        primary: String,
        remainingCounts: Map<String, Int>,
        totalRemaining: Int,
    ): Int {
        if (primary.isEmpty()) return 1
        val count = remainingCounts[primary] ?: 0
        return if (count * 2 >= totalRemaining - 1) 0 else 1
    }

    private fun hardClashPenalty(
        primary: String,
        prevPrimaryTheme: String,
    ): Int = if (primary.isNotEmpty() && primary == prevPrimaryTheme) 1 else 0

    private fun softClashPenaltyPrecomputed(
        primary: String,
        candidateThemes: Set<String>,
        prev2PrimaryTheme: String,
        prevThemes: Set<String>,
    ): Int {
        val matchesPrev2 = primary.isNotEmpty() && primary == prev2PrimaryTheme
        val overlapsPrevSecondary = prevThemes.isNotEmpty() && candidateThemes.any { it in prevThemes }
        return if (matchesPrev2 || overlapsPrevSecondary) 1 else 0
    }

    private fun creatorHardPenalty(
        creatorKey: String,
        prevCreatorKey: String,
    ): Int = if (creatorKey.isNotEmpty() && creatorKey == prevCreatorKey) 1 else 0

    private fun creatorCooldownPenalty(
        creatorKey: String,
        recentCreators: ArrayDeque<String>,
    ): Int = if (creatorKey.isNotEmpty() && creatorKey in recentCreators) 1 else 0

    private class PlannedEntry(
        val segment: ApprovedSegment,
        val interval: FootageInterval,
        val playCount: Int,
        val lastPlayedAt: Long,
        val primaryTheme: String,
        val themesSet: Set<String>,
        val creatorKey: String,
    )

    private class MutableSourceGroup(
        val orderIndex: Int,
        val items: ArrayDeque<PlannedEntry>,
        var round: Int = 0,
    )

    private data class SourceGroup(
        val sourceId: String,
        val minPlayCount: Int,
        val minLastPlayedAt: Long,
        val sourceLastPlayedAt: Long,
        val items: List<PlannedEntry>,
    )

    private const val CREATOR_COOLDOWN_WINDOW = 6
    private const val RECENCY_BUCKET_MS = 6L * 60L * 60L * 1000L
    private val IN_FLIGHT_STATUSES = setOf("RESERVED", "ARMED", "PLAYING")
}
