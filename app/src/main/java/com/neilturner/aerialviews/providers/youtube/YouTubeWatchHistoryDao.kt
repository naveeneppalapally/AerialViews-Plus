package com.neilturner.aerialviews.providers.youtube

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query

@Dao
interface YouTubeWatchHistoryDao {
    @Query("SELECT DISTINCT videoId FROM youtube_watch_history")
    suspend fun allRetainedVideoIds(): List<String>

    @Insert(onConflict = OnConflictStrategy.IGNORE)
    suspend fun insert(entry: YouTubeWatchHistoryEntity)

    @Query(
        "SELECT * FROM youtube_watch_history " +
            "ORDER BY playedAt DESC, historyId DESC LIMIT :limit",
    )
    suspend fun recentHistory(limit: Int): List<YouTubeWatchHistoryEntity>

    @Query(
        "DELETE FROM youtube_watch_history " +
            "WHERE historyId NOT IN (" +
            "SELECT historyId FROM youtube_watch_history ORDER BY playedAt DESC, historyId DESC LIMIT :limit" +
            ")",
    )
    suspend fun trimToLimit(limit: Int)

    @Query("DELETE FROM youtube_watch_history WHERE playedAt < :cutoff")
    suspend fun deleteOlderThan(cutoff: Long)
}
