package com.neilturner.aerialviews.providers.youtube

import androidx.room3.Dao
import androidx.room3.Insert
import androidx.room3.OnConflictStrategy
import androidx.room3.Query

@Dao
interface YouTubeCacheDao {
    @Query("SELECT * FROM youtube_cache ORDER BY title COLLATE NOCASE ASC")
    suspend fun getAll(): List<YouTubeCacheEntity>

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun insertAll(entries: List<YouTubeCacheEntity>)

    @Insert(onConflict = OnConflictStrategy.IGNORE)
    suspend fun insertIgnore(entries: List<YouTubeCacheEntity>): List<Long>

    @Query(
        "UPDATE youtube_cache SET streamUrl = :newUrl, audioStreamUrl = :newAudioUrl, streamUrlExpiresAt = :newExpiresAt, isBad = 0 " +
            "WHERE videoId = :videoId",
    )
    suspend fun updateStreamUrl(
        videoId: String,
        newUrl: String,
        newAudioUrl: String,
        newExpiresAt: Long,
    )

    @Query(
        "UPDATE youtube_cache SET streamUrl = :newUrl, audioStreamUrl = :newAudioUrl, " +
            "dashMetadataJson = :newDashMetadataJson, streamUrlExpiresAt = :newExpiresAt, isBad = 0 " +
            "WHERE videoId = :videoId",
    )
    suspend fun updateStreamUrlWithDash(
        videoId: String,
        newUrl: String,
        newAudioUrl: String,
        newDashMetadataJson: String,
        newExpiresAt: Long,
    )

    @Query("UPDATE youtube_cache SET streamUrl = '', audioStreamUrl = '', dashMetadataJson = '', streamUrlExpiresAt = 0 WHERE isBad = 0")
    suspend fun invalidateAllStreamUrls(): Int

    @Query("SELECT * FROM youtube_cache WHERE videoPageUrl = :videoPageUrl LIMIT 1")
    suspend fun getByVideoPageUrl(videoPageUrl: String): YouTubeCacheEntity?

    @Query("UPDATE youtube_cache SET isBad = 1 WHERE videoId = :videoId AND isBad = 0")
    suspend fun markAsBad(videoId: String): Int

    @Query("UPDATE youtube_cache SET lastPlayedAt = :timestamp WHERE videoId = :videoId")
    suspend fun markAsPlayed(
        videoId: String,
        timestamp: Long,
    )
}
