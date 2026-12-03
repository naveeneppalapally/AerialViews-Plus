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
        planned.forEach { item ->
            if (item.primaryTheme.isNotEmpty()) {
                remainingPrimaryThemeCounts[item.primaryTheme] =
                    (remainingPrimaryThemeCounts[item.primaryTheme] ?: 0) + 1
            }
        }

        val result = ArrayList<PlannedSegment>(planned.size)
        var totalRemaining = planned.size
        var prevPrimaryTheme = ""
        var prev2PrimaryTheme = ""
        var prevThemes: Set<String> = emptySet()

        while (totalRemaining > 0 && activeQueues.isNotEmpty()) {
            var chosenIndex = 0
            var chosen = activeQueues[0]
            var chosenHead = chosen.items.first()
            var chosenRecency = recencyKey(chosenHead.lastPlayedAt, shuffle)
            var chosenHard = hardClashPenalty(chosenHead.primaryTheme, prevPrimaryTheme)
            var chosenMajority = majorityGuardPenalty(chosenHead.primaryTheme, remainingPrimaryThemeCounts, totalRemaining)
            var chosenSoft = softClashPenaltyPrecomputed(chosenHead.primaryTheme, chosenHead.themesSet, prev2PrimaryTheme, prevThemes)

            for (i in 1 until activeQueues.size) {
                val candidate = activeQueues[i]
                val candidateHead = candidate.items.first()
                if (candidateHead.playCount != chosenHead.playCount) {
                    if (candidateHead.playCount < chosenHead.playCount) {
                        chosenIndex = i
                        chosen = candidate
                        chosenHead = candidateHead
                        chosenRecency = recencyKey(candidateHead.lastPlayedAt, shuffle)
                        chosenHard = hardClashPenalty(candidateHead.primaryTheme, prevPrimaryTheme)
                        chosenMajority = majorityGuardPenalty(candidateHead.primaryTheme, remainingPrimaryThemeCounts, totalRemaining)
                        chosenSoft =
                            softClashPenaltyPrecomputed(
                                candidateHead.primaryTheme,
                                candidateHead.themesSet,
                                prev2PrimaryTheme,
                                prevThemes,
                            )
                    }
                    continue
                }
                if (candidate.round != chosen.round) {
                    if (candidate.round < chosen.round) {
                        chosenIndex = i
                        chosen = candidate
                        chosenHead = candidateHead
                        chosenRecency = recencyKey(candidateHead.lastPlayedAt, shuffle)
                        chosenHard = hardClashPenalty(candidateHead.primaryTheme, prevPrimaryTheme)
                        chosenMajority = majorityGuardPenalty(candidateHead.primaryTheme, remainingPrimaryThemeCounts, totalRemaining)
                        chosenSoft =
                            softClashPenaltyPrecomputed(
                                candidateHead.primaryTheme,
                                candidateHead.themesSet,
                                prev2PrimaryTheme,
                                prevThemes,
                            )
                    }
                    continue
                }
                val candidateRecency = recencyKey(candidateHead.lastPlayedAt, shuffle)
                if (candidateRecency != chosenRecency) {
                    if (candidateRecency < chosenRecency) {
                        chosenIndex = i
                        chosen = candidate
                        chosenHead = candidateHead
                        chosenRecency = candidateRecency
                        chosenHard = hardClashPenalty(candidateHead.primaryTheme, prevPrimaryTheme)
                        chosenMajority = majorityGuardPenalty(candidateHead.primaryTheme, remainingPrimaryThemeCounts, totalRemaining)
                        chosenSoft =
                            softClashPenaltyPrecomputed(
                                candidateHead.primaryTheme,
                                candidateHead.themesSet,
                                prev2PrimaryTheme,
                                prevThemes,
                            )
                    }
                    continue
                }
                val candidateHard = hardClashPenalty(candidateHead.primaryTheme, prevPrimaryTheme)
                if (candidateHard != chosenHard) {
                    if (candidateHard < chosenHard) {
                        chosenIndex = i
                        chosen = candidate
                        chosenHead = candidateHead
                        chosenRecency = candidateRecency
                        chosenHard = candidateHard
                        chosenMajority = majorityGuardPenalty(candidateHead.primaryTheme, remainingPrimaryThemeCounts, totalRemaining)
                        chosenSoft =
                            softClashPenaltyPrecomputed(
                                candidateHead.primaryTheme,
                                candidateHead.themesSet,
                                prev2PrimaryTheme,
                                prevThemes,
                            )
                    }
                    continue
                }
                val candidateMajority = majorityGuardPenalty(candidateHead.primaryTheme, remainingPrimaryThemeCounts, totalRemaining)
                if (candidateMajority != chosenMajority) {
                    if (candidateMajority < chosenMajority) {
                        chosenIndex = i
                        chosen = candidate
                        chosenHead = candidateHead
                        chosenRecency = candidateRecency
                        chosenHard = candidateHard
                        chosenMajority = candidateMajority
                        chosenSoft =
                            softClashPenaltyPrecomputed(
                                candidateHead.primaryTheme,
                                candidateHead.themesSet,
                                prev2PrimaryTheme,
                                prevThemes,
                            )
                    }
                    continue
                }
                val candidateSoft =
                    softClashPenaltyPrecomputed(
                        candidateHead.primaryTheme,
                        candidateHead.themesSet,
                        prev2PrimaryTheme,
                        prevThemes,
                    )
                if (candidateSoft != chosenSoft || candidate.orderIndex < chosen.orderIndex) {
                    if (candidateSoft < chosenSoft || (candidateSoft == chosenSoft && candidate.orderIndex < chosen.orderIndex)) {
                        chosenIndex = i
                        chosen = candidate
                        chosenHead = candidateHead
                        chosenRecency = candidateRecency
                        chosenHard = candidateHard
                        chosenMajority = candidateMajority
                        chosenSoft = candidateSoft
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
            prev2PrimaryTheme = prevPrimaryTheme
            prevPrimaryTheme = pickedPrimary
            prevThemes = picked.themesSet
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

    private class PlannedEntry(
        val segment: ApprovedSegment,
        val interval: FootageInterval,
        val playCount: Int,
        val lastPlayedAt: Long,
        val primaryTheme: String,
        val themesSet: Set<String>,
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

    private const val RECENCY_BUCKET_MS = 6L * 60L * 60L * 1000L
    private val IN_FLIGHT_STATUSES = setOf("RESERVED", "ARMED", "PLAYING")
}
