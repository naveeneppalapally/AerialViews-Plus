package com.neilturner.aerialviews.providers.youtube

import android.net.Uri
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.AerialMediaType
import com.neilturner.aerialviews.models.videos.AerialExifMetadata
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.models.videos.AerialMediaMetadata
import io.mockk.mockk
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.DisplayName
import org.junit.jupiter.api.Test

@DisplayName("YouTube Curated Precision Tests")
class YouTubeCuratedPrecisionTest {

    @Test
    @DisplayName("Curated media metadata carries AI trims and OLED burn-in tags")
    fun testCuratedMediaMetadataFields() {
        val media = AerialMedia(
            uri = mockk<Uri>(),
            type = AerialMediaType.VIDEO,
            source = AerialMediaSource.YOUTUBE,
            metadata = AerialMediaMetadata(
                shortDescription = "Iceland Lava Eruption",
                startTimeSeconds = 77,
                endTimeSeconds = 482,
                consumedSegmentsMask = 0x5L,
                oledBurnInSafe = true,
                exif = AerialExifMetadata(durationSeconds = 483),
            ),
        )

        assertEquals(77, media.metadata.startTimeSeconds)
        assertEquals(482, media.metadata.endTimeSeconds)
        assertEquals(0x5L, media.metadata.consumedSegmentsMask)
        assertTrue(media.metadata.oledBurnInSafe)
    }

    @Test
    @DisplayName("YouTubeCacheEntity instantiates with default curated fields for backward compatibility")
    fun testYouTubeCacheEntityDefaults() {
        val entity = YouTubeCacheEntity(
            videoId = "testVideo",
            videoPageUrl = "https://www.youtube.com/watch?v=testVideo",
            streamUrl = "",
            title = "Test Video",
            streamUrlExpiresAt = 0L,
            searchCachedAt = 0L,
        )

        assertEquals(0, entity.startTime)
        assertEquals(0, entity.endTime)
        assertEquals("", entity.biome)
        assertEquals("SAFE", entity.oledBurnInSafety)
    }

    @Test
    @DisplayName("YouTubeCacheDao updates curated trim and biome metadata cleanly")
    fun testUpdateCuratedMetadata() {
        val initial = YouTubeCacheEntity(
            videoId = "JHKiJ5rxnmE",
            videoPageUrl = "https://www.youtube.com/watch?v=JHKiJ5rxnmE",
            streamUrl = "",
            title = "Iceland Volcano",
            streamUrlExpiresAt = 0L,
            searchCachedAt = 0L,
        )
        val dao = FakeYouTubeCacheDao(mutableListOf(initial))

        kotlinx.coroutines.test.runTest {
            val updatedCount = dao.updateCuratedMetadata(
                videoId = "JHKiJ5rxnmE",
                startTime = 77,
                endTime = 482,
                biome = "DESERT",
                oledBurnInSafety = "SAFE",
            )

            assertEquals(1, updatedCount)
            val updated = dao.getAll().first { it.videoId == "JHKiJ5rxnmE" }
            assertEquals(77, updated.startTime)
            assertEquals(482, updated.endTime)
            assertEquals("DESERT", updated.biome)
            assertEquals("SAFE", updated.oledBurnInSafety)
        }
    }
}
