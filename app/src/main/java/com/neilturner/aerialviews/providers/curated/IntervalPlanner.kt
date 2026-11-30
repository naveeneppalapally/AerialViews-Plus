package com.neilturner.aerialviews.providers.curated

/** Half-open intervals. Neither subtraction nor selection joins disconnected islands. */
data class FootageInterval(val startMs: Long, val endMs: Long) {
    init { require(startMs >= 0 && endMs > startMs) }
    val durationMs: Long get() = endMs - startMs
}

object IntervalPlanner {
    fun subtract(island: FootageInterval, blocked: List<FootageInterval>): List<FootageInterval> {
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

    fun available(segment: ApprovedSegment, blockers: List<FootageReservation>): List<FootageInterval> {
        val blocked = blockers.flatMap { h -> buildList {
            if (h.sourceId == segment.sourceId) add(FootageInterval(h.sourceStartMs, h.sourceEndMs))
            if (h.footageId == segment.footageId) {
                // Translate only the intersection; avoid negative offsets and overflow from unrelated ranges.
                val start = maxOf(h.startMs, segment.footageStartMs)
                val end = minOf(h.endMs, segment.footageEndMs)
                if (end > start) add(FootageInterval(segment.startMs + start - segment.footageStartMs,
                    segment.startMs + end - segment.footageStartMs))
            }
        } }
        return subtract(FootageInterval(segment.startMs, segment.endMs), blocked)
    }

    fun select(available: List<FootageInterval>, maximumMs: Long, minimumMs: Long = FootagePolicy.MIN_MS): FootageInterval? {
        require(maximumMs >= minimumMs && minimumMs > 0)
        val span = available.firstOrNull { it.durationMs >= minimumMs } ?: return null
        var length = minOf(span.durationMs, maximumMs)
        val tail = span.durationMs - length
        // Avoid a stranded short tail when both parts can satisfy the same acceptance policy.
        if (tail in 1 until minimumMs && span.durationMs >= 2 * minimumMs) {
            val shorter = span.durationMs - minimumMs
            if (shorter in minimumMs..maximumMs) length = shorter
        }
        return FootageInterval(span.startMs, span.startMs + length)
    }
}
