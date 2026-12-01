package com.neilturner.aerialviews.providers.youtube

import androidx.room3.Entity
import androidx.room3.Index
import androidx.room3.PrimaryKey

@Entity(
    tableName = "youtube_watch_history",
    indices = [
        Index(value = ["playedAt"]),
        Index(value = ["videoId"]),
    ],
)
data class YouTubeWatchHistoryEntity(
    @PrimaryKey(autoGenerate = true)
    val historyId: Long = 0L,
    val videoId: String,
    val playedAt: Long,
)
