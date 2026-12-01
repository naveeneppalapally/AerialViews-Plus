package com.neilturner.aerialviews.providers.curated

data class CatalogStatistics(
    val totalMs: Long,
    val totalSegments: Int,
    val enabledMs: Long,
    val enabledSegments: Int,
    val verifiedMs: Long = 0,
    val unseenMs: Long = 0,
) {
    val totalHours: Double get() = totalMs / 3_600_000.0
    val enabledHours: Double get() = enabledMs / 3_600_000.0

    companion object {
        // Theme-filtered capacity, independent of reservations and watch history.
        fun calculate(
            segments: List<ApprovedSegment>,
            selectedThemes: Set<String>,
            sourceEnabled: Boolean = true,
        ): CatalogStatistics {
            val enabled = segments.filter { sourceEnabled && FootagePolicy.matchesThemes(it, selectedThemes) }

            fun duration(rows: List<ApprovedSegment>): Long = rows.fold(0L) { sum, row -> Math.addExact(sum, row.endMs - row.startMs) }
            return CatalogStatistics(duration(segments), segments.size, duration(enabled), enabled.size)
        }
    }
}
