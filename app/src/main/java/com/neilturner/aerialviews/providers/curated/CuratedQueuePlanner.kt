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
                PlannedSegment(
                    segment = segment,
                    interval = interval,
                    playCount = history?.playCount ?: 0,
                    lastPlayedAt = history?.lastPlayedAt ?: 0L,
                )
            }

        val grouped =
            planned.groupBy { it.segment.sourceId }.map { (sourceId, items) ->
                val orderedItems =
                    if (shuffle) {
                        items.shuffled(random).sortedWith(compareBy<PlannedSegment> { it.playCount }.thenBy { it.lastPlayedAt })
                    } else {
                        items.sortedWith(
                            compareBy<PlannedSegment> { it.playCount }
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

        val queues =
            orderedGroups.mapIndexed { index, group ->
                MutableSourceGroup(
                    orderIndex = index,
                    items = ArrayDeque(group.items),
                )
            }
        val remainingPrimaryThemeCounts = mutableMapOf<String, Int>()
        planned.forEach { item ->
            val primary = primaryThemeOf(item.segment.themes)
            if (primary.isNotEmpty()) {
                remainingPrimaryThemeCounts[primary] = (remainingPrimaryThemeCounts[primary] ?: 0) + 1
            }
        }

        val result = ArrayList<PlannedSegment>(planned.size)
        var totalRemaining = planned.size
        var prevPrimaryTheme = ""
        var prev2PrimaryTheme = ""
        var prevThemes: Set<String> = emptySet()

        while (totalRemaining > 0) {
            val nonEmpty = queues.filter { it.items.isNotEmpty() }
            val minPlayCount = nonEmpty.minOf { it.items.first().playCount }
            val tierQueues = nonEmpty.filter { it.items.first().playCount == minPlayCount }
            val minRound = tierQueues.minOf { it.round }
            val roundCandidates = tierQueues.filter { it.round == minRound }

            val chosen =
                roundCandidates.minWithOrNull(
                    compareBy<MutableSourceGroup>(
                        { group ->
                            val head = group.items.first()
                            if (shuffle) {
                                head.lastPlayedAt / RECENCY_BUCKET_MS
                            } else {
                                head.lastPlayedAt
                            }
                        },
                        { group ->
                            hardClashPenalty(
                                primary =
                                    primaryThemeOf(
                                        group.items
                                            .first()
                                            .segment.themes,
                                    ),
                                prevPrimaryTheme = prevPrimaryTheme,
                            )
                        },
                        { group ->
                            val primary =
                                primaryThemeOf(
                                    group.items
                                        .first()
                                        .segment.themes,
                                )
                            val count = remainingPrimaryThemeCounts[primary] ?: 0
                            if (primary.isNotEmpty() && count * 2 >= totalRemaining - 1) 0 else 1
                        },
                        { group ->
                            val themes =
                                group.items
                                    .first()
                                    .segment.themes
                            softClashPenalty(
                                themesString = themes,
                                primary = primaryThemeOf(themes),
                                prev2PrimaryTheme = prev2PrimaryTheme,
                                prevThemes = prevThemes,
                            )
                        },
                        { it.orderIndex },
                    ),
                ) ?: break

            val picked = chosen.items.removeFirst()
            chosen.round += 1
            totalRemaining -= 1

            val pickedPrimary = primaryThemeOf(picked.segment.themes)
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
            prevThemes = parsedThemes(picked.segment.themes)
            result += picked
        }
        return result
    }

    internal fun parsedThemes(themesString: String): Set<String> =
        themesString
            .split(',')
            .map { it.trim().uppercase() }
            .filter { it.isNotEmpty() }
            .toSet()

    internal fun primaryThemeOf(themesString: String): String {
        val tags =
            themesString
                .split(',')
                .map { it.trim().uppercase() }
                .filter { it.isNotEmpty() }
        return tags.firstOrNull { it != "OTHER" } ?: tags.firstOrNull().orEmpty()
    }

    private fun hardClashPenalty(
        primary: String,
        prevPrimaryTheme: String,
    ): Int = if (primary.isNotEmpty() && primary == prevPrimaryTheme) 1 else 0

    private fun softClashPenalty(
        themesString: String,
        primary: String,
        prev2PrimaryTheme: String,
        prevThemes: Set<String>,
    ): Int {
        val candidateThemes = parsedThemes(themesString)
        val matchesPrev2 = primary.isNotEmpty() && primary == prev2PrimaryTheme
        val overlapsPrevSecondary = prevThemes.isNotEmpty() && candidateThemes.any { it in prevThemes }
        return if (matchesPrev2 || overlapsPrevSecondary) 1 else 0
    }

    private class MutableSourceGroup(
        val orderIndex: Int,
        val items: ArrayDeque<PlannedSegment>,
        var round: Int = 0,
    )

    private data class SourceGroup(
        val sourceId: String,
        val minPlayCount: Int,
        val minLastPlayedAt: Long,
        val sourceLastPlayedAt: Long,
        val items: List<PlannedSegment>,
    )

    private const val RECENCY_BUCKET_MS = 6L * 60L * 60L * 1000L
    private val IN_FLIGHT_STATUSES = setOf("RESERVED", "ARMED", "PLAYING")
}
