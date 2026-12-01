package com.neilturner.aerialviews.providers.youtube

import androidx.room3.Dao
import androidx.room3.Insert
import androidx.room3.OnConflictStrategy
import androidx.room3.Query

@Dao
interface YouTubeWatchHistoryDao {
    @Query("SELECT DISTINCT videoId FROM youtube_watch_history")
    suspend fun allRetainedVideoIds(): List<String>

    @Insert(onConflict = OnConflictStrategy.IGNORE)
    suspend fun insert(entry: YouTubeWatchHistoryEntity)

    @Query(
        "DELETE FROM youtube_watch_history " +
            "WHERE historyId NOT IN (" +
            "SELECT historyId FROM youtube_watch_history ORDER BY playedAt DESC, historyId DESC LIMIT :limit" +
            ")",
    )
    suspend fun trimToLimit(limit: Int)
}
