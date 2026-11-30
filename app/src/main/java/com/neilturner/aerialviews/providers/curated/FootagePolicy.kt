package com.neilturner.aerialviews.providers.curated

object FootagePolicy {
    const val POLICY = "sustained-exceptional-180-v1"
    const val MIN_MS = 180_000L
    val themes = setOf("OCEAN_BEACH", "SNOW_MOUNTAINS", "FOREST", "NATURE", "CITIES", "SPACE", "ANIMALS", "DRONE", "WEATHER", "OTHER")
    val verifiedStatuses = setOf("AUTOMATED_AUDIT_APPROVED", "REVIEWED_SEGMENT")

    fun validate(segment: ApprovedSegment, source: ApprovedSource) {
        require(segment.segmentId.isNotBlank() && segment.sourceId == source.sourceId && segment.sourceRevision == source.revision)
        require(segment.startMs >= 0 && segment.endMs <= source.durationMs && segment.endMs > segment.startMs)
        require(segment.legacyShort || segment.endMs - segment.startMs >= MIN_MS)
        require(segment.footageId.isNotBlank() && segment.footageStartMs >= 0)
        require(segment.footageEndMs - segment.footageStartMs == segment.endMs - segment.startMs)
        val tags = segment.themes.split(',')
        require(tags.isNotEmpty() && tags.size == tags.toSet().size && tags.all { it in themes })
        require("OTHER" !in tags || tags.size == 1)
    }

    fun overlaps(segment: ApprovedSegment, reservation: FootageReservation): Boolean =
        (segment.footageId == reservation.footageId && segment.footageStartMs < reservation.endMs && reservation.startMs < segment.footageEndMs) ||
            (segment.sourceId == reservation.sourceId && segment.startMs < reservation.sourceEndMs && reservation.sourceStartMs < segment.endMs)

    fun eligible(segment: ApprovedSegment, approvedOnly: Boolean): Boolean = !approvedOnly ||
        (segment.auditStatus in verifiedStatuses && segment.evidenceIdentity.isNotBlank() && !segment.legacyShort)

    fun matchesTheme(segment: ApprovedSegment, theme: String): Boolean = theme == "ALL" || theme in segment.themes.split(',')

    fun matchesCategories(segment: ApprovedSegment): Boolean =
        matchesCategories(segment, com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs.enabledCategories())

    fun matchesCategories(segment: ApprovedSegment, enabled: Set<CatalogCategory>): Boolean {
        // All means the complete catalog, including OTHER. Partial selection requires an explicit tag.
        if (enabled.size == CatalogCategory.entries.size) return true
        val tags = segment.themes.split(',').toSet()
        return enabled.any { category -> category.tags.any { it in tags } }
    }

    fun clippedPosition(segment: ApprovedSegment, positionMs: Long): Long = positionMs.coerceIn(0, segment.endMs - segment.startMs - 1)
}

enum class FootageFailure { STALE_CATALOG, FILTERED, RESERVED, EXHAUSTED }
class FootageUnavailable(val reason: FootageFailure = FootageFailure.EXHAUSTED) :
    IllegalStateException("Footage unavailable: $reason")
