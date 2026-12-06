package com.neilturner.aerialviews.providers.youtube

import android.content.Context
import androidx.room3.Database
import androidx.room3.Room
import androidx.room3.RoomDatabase
import androidx.room3.migration.Migration
import androidx.sqlite.SQLiteConnection
import androidx.sqlite.driver.AndroidSQLiteDriver
import androidx.sqlite.execSQL

@Database(
    entities = [YouTubeCacheEntity::class, YouTubeWatchHistoryEntity::class],
    version = 11,
    exportSchema = false,
)
abstract class YouTubeCacheDatabase : RoomDatabase() {
    abstract fun youtubeCacheDao(): YouTubeCacheDao

    abstract fun youtubeWatchHistoryDao(): YouTubeWatchHistoryDao

    companion object {
        private const val DATABASE_NAME = "youtube_cache.db"
        private val MIGRATION_1_2 =
            object : Migration(1, 2) {
                override suspend fun migrate(connection: SQLiteConnection) {
                    connection.execSQL(
                        "ALTER TABLE youtube_cache ADD COLUMN searchQuery TEXT",
                    )
                }
            }
        private val MIGRATION_2_3 =
            object : Migration(2, 3) {
                override suspend fun migrate(connection: SQLiteConnection) {
                    connection.execSQL(
                        "ALTER TABLE youtube_cache ADD COLUMN uploaderName TEXT NOT NULL DEFAULT ''",
                    )
                }
            }
        private val MIGRATION_3_4 =
            object : Migration(3, 4) {
                override suspend fun migrate(connection: SQLiteConnection) {
                    connection.execSQL(
                        "ALTER TABLE youtube_cache ADD COLUMN isBad INTEGER NOT NULL DEFAULT 0",
                    )
                    connection.execSQL(
                        "ALTER TABLE youtube_cache ADD COLUMN lastPlayedAt INTEGER NOT NULL DEFAULT 0",
                    )
                }
            }
        private val MIGRATION_4_5 =
            object : Migration(4, 5) {
                override suspend fun migrate(connection: SQLiteConnection) {
                    connection.execSQL(
                        "ALTER TABLE youtube_cache ADD COLUMN durationSeconds INTEGER NOT NULL DEFAULT 0",
                    )
                    connection.execSQL(
                        "ALTER TABLE youtube_cache ADD COLUMN categoryKey TEXT NOT NULL DEFAULT ''",
                    )
                }
            }
        private val MIGRATION_5_6 =
            object : Migration(5, 6) {
                override suspend fun migrate(connection: SQLiteConnection) {
                    connection.execSQL(
                        "CREATE TABLE IF NOT EXISTS youtube_watch_history (" +
                            "historyId INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, " +
                            "videoId TEXT NOT NULL, " +
                            "playedAt INTEGER NOT NULL" +
                            ")",
                    )
                    connection.execSQL(
                        "CREATE INDEX IF NOT EXISTS index_youtube_watch_history_playedAt " +
                            "ON youtube_watch_history(playedAt)",
                    )
                    connection.execSQL(
                        "CREATE INDEX IF NOT EXISTS index_youtube_watch_history_videoId " +
                            "ON youtube_watch_history(videoId)",
                    )
                }
            }
        private val MIGRATION_6_7 =
            object : Migration(6, 7) {
                override suspend fun migrate(connection: SQLiteConnection) {
                    connection.execSQL(
                        "ALTER TABLE youtube_cache ADD COLUMN audioStreamUrl TEXT NOT NULL DEFAULT ''",
                    )
                }
            }
        private val MIGRATION_7_8 =
            object : Migration(7, 8) {
                override suspend fun migrate(connection: SQLiteConnection) {
                    connection.execSQL(
                        "ALTER TABLE youtube_cache ADD COLUMN consumedSegmentsMask INTEGER NOT NULL DEFAULT 0",
                    )
                }
            }
        private val MIGRATION_8_9 =
            object : Migration(8, 9) {
                override suspend fun migrate(connection: SQLiteConnection) {
                    connection.execSQL(
                        "ALTER TABLE youtube_cache ADD COLUMN startTime INTEGER NOT NULL DEFAULT 0",
                    )
                    connection.execSQL(
                        "ALTER TABLE youtube_cache ADD COLUMN endTime INTEGER NOT NULL DEFAULT 0",
                    )
                    connection.execSQL(
                        "ALTER TABLE youtube_cache ADD COLUMN biome TEXT NOT NULL DEFAULT ''",
                    )
                    connection.execSQL(
                        "ALTER TABLE youtube_cache ADD COLUMN oledBurnInSafety TEXT NOT NULL DEFAULT 'SAFE'",
                    )
                }
            }
        private val MIGRATION_9_10 =
            object : Migration(9, 10) {
                override suspend fun migrate(connection: SQLiteConnection) {
                    connection.execSQL(
                        "CREATE INDEX IF NOT EXISTS index_youtube_watch_history_playedAt " +
                            "ON youtube_watch_history(playedAt)",
                    )
                    connection.execSQL(
                        "CREATE INDEX IF NOT EXISTS index_youtube_watch_history_videoId " +
                            "ON youtube_watch_history(videoId)",
                    )
                }
            }
        private val MIGRATION_10_11 =
            object : Migration(10, 11) {
                override suspend fun migrate(connection: SQLiteConnection) {
                    connection.execSQL(
                        "ALTER TABLE youtube_cache ADD COLUMN dashMetadataJson TEXT NOT NULL DEFAULT ''",
                    )
                }
            }

        @Volatile
        private var instance: YouTubeCacheDatabase? = null

        fun getInstance(context: Context): YouTubeCacheDatabase =
            instance
                ?: synchronized(this) {
                    instance
                        ?: Room
                            .databaseBuilder(
                                context.applicationContext,
                                YouTubeCacheDatabase::class.java,
                                DATABASE_NAME,
                            ).addMigrations(
                                MIGRATION_1_2,
                                MIGRATION_2_3,
                                MIGRATION_3_4,
                                MIGRATION_4_5,
                                MIGRATION_5_6,
                                MIGRATION_6_7,
                                MIGRATION_7_8,
                                MIGRATION_8_9,
                                MIGRATION_9_10,
                                MIGRATION_10_11,
                            )
                            // All upgrade paths have explicit migrations; only wipe on
                            // downgrade (e.g. beta back to stable), never on upgrade.
                            // A full destructive fallback here silently discarded the
                            // cache and the 7-day watch history, causing repeats.
                            .fallbackToDestructiveMigrationOnDowngrade(dropAllTables = false)
                            .setDriver(AndroidSQLiteDriver())
                            .build()
                            .also { instance = it }
                }
    }
}
