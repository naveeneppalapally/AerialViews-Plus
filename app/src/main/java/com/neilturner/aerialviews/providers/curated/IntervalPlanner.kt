package com.neilturner.aerialviews.providers.curated

/** Half-open intervals. Neither subtraction nor selection joins disconnected islands. */
data class FootageInterval(
    val startMs: Long,
    val endMs: Long,
) {
    init {
        require(startMs >= 0 && endMs > startMs)
    }

    val durationMs: Long get() = endMs - startMs
}

object IntervalPlanner {
    fun subtract(
        island: FootageInterval,
        blocked: List<FootageInterval>,
    ): List<FootageInterval> {
        var cursor = island.startMs
        val result = mutableListOf<FootageInterval>()
        for (span in blocked.sortedBy { it.startMs }) {
            if (span.endMs <= cursor || span.startMs >= island.endMs) continue
            if (span.startMs > cursor) result += FootageInterval(cursor, minOf(span.startMs, island.endMs))
            cursor = maxOf(cursor, minOf(span.endMs, island.endMs))
            if (cursor == island.endMs) break
        }
        if (cursor < island.endMs) result += FootageInterval(cursor, island.endMs)
        return result
    }

    fun available(
        segment: ApprovedSegment,
        blockers: List<FootageReservation>,
    ): List<FootageInterval> {
        if (blockers.isEmpty()) {
            return listOf(FootageInterval(segment.startMs, segment.endMs))
        }
        val blocked = mutableListOf<FootageInterval>()
        for (h in blockers) {
            if (h.sourceId == segment.sourceId) {
                blocked += FootageInterval(h.sourceStartMs, h.sourceEndMs)
            }
            if (h.footageId == segment.footageId) {
                // Translate only the intersection; avoid negative offsets and overflow from unrelated ranges.
                val start = maxOf(h.startMs, segment.footageStartMs)
                val end = minOf(h.endMs, segment.footageEndMs)
                if (end > start) {
                    blocked +=
                        FootageInterval(
                            segment.startMs + start - segment.footageStartMs,
                            segment.startMs + end - segment.footageStartMs,
                        )
                }
            }
        }
        return subtract(FootageInterval(segment.startMs, segment.endMs), blocked)
    }

    fun availableForSegment(
        segment: ApprovedSegment,
        sourceBlockers: List<FootageReservation>,
        footageBlockers: List<FootageReservation>,
    ): List<FootageInterval> {
        if (sourceBlockers.isEmpty() && footageBlockers.isEmpty()) {
            return listOf(FootageInterval(segment.startMs, segment.endMs))
        }
        val blocked = ArrayList<FootageInterval>(sourceBlockers.size + footageBlockers.size)
        for (h in sourceBlockers) {
            blocked += FootageInterval(h.sourceStartMs, h.sourceEndMs)
        }
        for (h in footageBlockers) {
            val start = maxOf(h.startMs, segment.footageStartMs)
            val end = minOf(h.endMs, segment.footageEndMs)
            if (end > start) {
                blocked +=
                    FootageInterval(
                        segment.startMs + start - segment.footageStartMs,
                        segment.startMs + end - segment.footageStartMs,
                    )
            }
        }
        return subtract(FootageInterval(segment.startMs, segment.endMs), blocked)
    }

    fun select(
        available: List<FootageInterval>,
        maximumMs: Long,
        minimumMs: Long = FootagePolicy.MIN_MS,
        random: kotlin.random.Random? = null,
    ): FootageInterval? {
        require(maximumMs >= minimumMs && minimumMs > 0)
        val eligible = available.filter { it.durationMs >= minimumMs }
        if (eligible.isEmpty()) return null

        val span =
            if (random == null || eligible.size == 1) {
                eligible.first()
            } else {
                eligible[random.nextInt(eligible.size)]
            }

        var length = minOf(span.durationMs, maximumMs)
        val tail = span.durationMs - length
        // Avoid a stranded short tail when both parts can satisfy the same acceptance policy.
        if (tail in 1 until minimumMs && span.durationMs >= 2 * minimumMs) {
            val shorter = span.durationMs - minimumMs
            if (shorter in minimumMs..maximumMs) length = shorter
        }

        if (random == null) {
            return FootageInterval(span.startMs, span.startMs + length)
        }

        val maxOffset = span.durationMs - length
        if (maxOffset <= 0L) {
            return FootageInterval(span.startMs, span.startMs + length)
        }

        val stepMs = 60_000L
        val candidateOffsets =
            buildList {
                add(0L)
                if (maxOffset >= minimumMs) {
                    val middleStart = minimumMs
                    val middleEnd = maxOffset - minimumMs
                    if (middleEnd >= middleStart) {
                        var offset = ((middleStart + stepMs - 1L) / stepMs) * stepMs
                        while (offset <= middleEnd) {
                            add(offset)
                            offset += stepMs
                        }
                    }
                    if (maxOffset !in this) {
                        add(maxOffset)
                    }
                }
            }
        val chosenOffset = candidateOffsets[random.nextInt(candidateOffsets.size)]
        return FootageInterval(span.startMs + chosenOffset, span.startMs + chosenOffset + length)
    }
}
