package com.neilturner.aerialviews.providers.curated

import android.content.Context
import androidx.room3.ColumnInfo
import androidx.room3.Dao
import androidx.room3.Database
import androidx.room3.Entity
import androidx.room3.Insert
import androidx.room3.OnConflictStrategy
import androidx.room3.PrimaryKey
import androidx.room3.Query
import androidx.room3.Room
import androidx.room3.RoomDatabase
import androidx.room3.migration.Migration
import androidx.sqlite.SQLiteConnection
import androidx.sqlite.driver.AndroidSQLiteDriver
import androidx.sqlite.execSQL

// Additive database: never rewrites/deletes legacy search, seeds or watch records.
@Entity(tableName = "approved_sources")
data class ApprovedSource(
    @PrimaryKey val sourceId: String,
    val revision: String,
    val url: String,
    val title: String,
    val creatorName: String,
    val durationMs: Long,
    val externalId: String = "",
    @ColumnInfo(defaultValue = "''") val creatorId: String = "",
    @ColumnInfo(defaultValue = "''") val provenance: String = "",
    @ColumnInfo(defaultValue = "'[]'") val lineage: String = "[]",
    @ColumnInfo(defaultValue = "0") val width: Int = 0,
    @ColumnInfo(defaultValue = "0") val height: Int = 0,
)

@Entity(tableName = "approved_segments")
data class ApprovedSegment(
    @PrimaryKey val segmentId: String,
    val sourceId: String,
    val sourceRevision: String,
    val startMs: Long,
    val endMs: Long,
    val footageId: String,
    val footageStartMs: Long,
    val footageEndMs: Long,
    val themes: String,
    val active: Boolean = true,
    @ColumnInfo(defaultValue = "0") val legacyShort: Boolean = false,
    @ColumnInfo(defaultValue = "'LEGACY_REVIEW_REQUIRED'") val auditStatus: String = "LEGACY_REVIEW_REQUIRED",
    @ColumnInfo(defaultValue = "''") val evidenceIdentity: String = "",
)

@Entity(tableName = "footage_ledger")
data class FootageReservation(
    @PrimaryKey val reservationId: String,
    val segmentId: String,
    val sourceId: String,
    val sourceStartMs: Long,
    val sourceEndMs: Long,
    val footageId: String,
    val startMs: Long,
    val endMs: Long,
    val reservedAt: Long,
    val firstRenderedMs: Long = -1,
    val lastRenderedMs: Long = -1,
)

// Selected executions are separate from the retained version-1/2 whole-island ledger.
// An orphan ARMED/PLAYING execution stays quarantined. Wall-clock expiry cannot prove non-display.
@Entity(tableName = "playback_executions")
data class PlaybackExecution(
    @PrimaryKey val executionId: String,
    val owner: String,
    val segmentId: String,
    val sourceId: String,
    val sourceStartMs: Long,
    val sourceEndMs: Long,
    val footageId: String,
    val footageStartMs: Long,
    val footageEndMs: Long,
    val evidenceIdentity: String,
    val status: String = "RESERVED",
    val cursorMs: Long = -1,
    val updatedAt: Long,
) {
    fun blocker() =
        FootageReservation(
            executionId,
            segmentId,
            sourceId,
            sourceStartMs,
            sourceEndMs,
            footageId,
            footageStartMs,
            footageEndMs,
            updatedAt,
        )
}

@Entity(tableName = "watched_spans")
data class WatchedSpan(
    @PrimaryKey val spanId: String,
    val executionId: String,
    val sourceId: String,
    val sourceStartMs: Long,
    val sourceEndMs: Long,
    val footageId: String,
    val footageStartMs: Long,
    val footageEndMs: Long,
) {
    fun blocker() =
        FootageReservation(
            spanId,
            executionId,
            sourceId,
            sourceStartMs,
            sourceEndMs,
            footageId,
            footageStartMs,
            footageEndMs,
            0,
        )
}

@Entity(tableName = "segment_revocations")
data class SegmentRevocation(
    @PrimaryKey val segmentId: String,
)

@Entity(tableName = "legacy_seen_sources")
data class LegacySeenSource(
    @PrimaryKey val externalId: String,
)

@Entity(tableName = "segment_play_history")
data class SegmentPlayHistory(
    @PrimaryKey val segmentId: String,
    val sourceId: String,
    val lastPlayedAt: Long,
    val playCount: Int = 1,
)

@Dao
interface CuratedDao {
    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun sources(rows: List<ApprovedSource>)

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun segments(rows: List<ApprovedSegment>)

    @Insert(onConflict = OnConflictStrategy.IGNORE)
    suspend fun revoke(rows: List<SegmentRevocation>)

    @Query("SELECT segmentId FROM segment_revocations")
    suspend fun revoked(): List<String>

    @Insert(onConflict = OnConflictStrategy.IGNORE)
    suspend fun legacySeen(rows: List<LegacySeenSource>)

    @Query("SELECT externalId FROM legacy_seen_sources")
    suspend fun legacySeenIds(): List<String>

    @Query("UPDATE approved_segments SET active=0")
    suspend fun deactivate()

    @Query("SELECT * FROM approved_sources WHERE sourceId=:id")
    suspend fun source(id: String): ApprovedSource?

    @Query("SELECT * FROM approved_sources")
    suspend fun allSources(): List<ApprovedSource>

    @Query("SELECT * FROM approved_segments WHERE segmentId=:id AND active=1")
    suspend fun segment(id: String): ApprovedSegment?

    @Query("SELECT * FROM approved_segments WHERE active=1")
    suspend fun active(): List<ApprovedSegment>

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun execution(row: PlaybackExecution)

    @Query("SELECT * FROM playback_executions WHERE executionId=:id")
    suspend fun execution(id: String): PlaybackExecution?

    @Query("SELECT * FROM playback_executions")
    fun observeExecutions(): kotlinx.coroutines.flow.Flow<List<PlaybackExecution>>

    @Query("SELECT COUNT(*) FROM watched_spans")
    fun observeWatched(): kotlinx.coroutines.flow.Flow<Long>

    @Query("SELECT * FROM playback_executions")
    suspend fun executions(): List<PlaybackExecution>

    @Query(
        "UPDATE playback_executions SET status=CASE WHEN status IN ('RESERVED','ARMED') " +
            "THEN 'CLOSED' ELSE 'UNCERTAIN' END WHERE owner!=:owner AND status IN ('RESERVED','ARMED','PLAYING')",
    )
    suspend fun recover(owner: String)

    @Query("DELETE FROM playback_executions WHERE executionId IN (:ids)")
    suspend fun removeExecutions(ids: List<String>)

    @Query("DELETE FROM footage_ledger WHERE reservationId IN (:ids)")
    suspend fun removeLedger(ids: List<String>)

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertPlayHistory(row: SegmentPlayHistory)

    @Query("SELECT * FROM segment_play_history WHERE segmentId=:id")
    suspend fun playHistory(id: String): SegmentPlayHistory?

    @Query("SELECT * FROM segment_play_history")
    suspend fun allPlayHistory(): List<SegmentPlayHistory>

    @Query("SELECT * FROM watched_spans WHERE executionId=:id AND sourceStartMs<=:end AND sourceEndMs>=:start")
    suspend fun connectedSpans(
        id: String,
        start: Long,
        end: Long,
    ): List<WatchedSpan>

    @Query("DELETE FROM watched_spans WHERE spanId IN (:ids)")
    suspend fun removeSpans(ids: List<String>)

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun watched(row: WatchedSpan)

    @Query("SELECT * FROM watched_spans")
    suspend fun watched(): List<WatchedSpan>

    @Query("SELECT * FROM footage_ledger")
    suspend fun ledger(): List<FootageReservation>

    @Query("SELECT * FROM footage_ledger WHERE reservationId=:id")
    suspend fun reservation(id: String): FootageReservation?

    @Insert
    suspend fun reserve(row: FootageReservation)

    @Query(
        "UPDATE footage_ledger SET firstRenderedMs=CASE WHEN firstRenderedMs<0 THEN :atMs " +
            "ELSE MIN(firstRenderedMs,:atMs) END, lastRenderedMs=MAX(lastRenderedMs,:atMs) WHERE reservationId=:id",
    )
    suspend fun rendered(
        id: String,
        atMs: Long,
    )
}

@Database(
    entities = [
        ApprovedSource::class,
        ApprovedSegment::class,
        FootageReservation::class,
        SegmentRevocation::class,
        LegacySeenSource::class,
        PlaybackExecution::class,
        WatchedSpan::class,
        SegmentPlayHistory::class,
    ],
    version = 4,
    exportSchema = true,
)
abstract class CuratedDatabase : RoomDatabase() {
    abstract fun dao(): CuratedDao

    companion object {
        val MIGRATION_1_2 =
            object : Migration(1, 2) {
                override suspend fun migrate(connection: SQLiteConnection) {
                    connection.execSQL("ALTER TABLE approved_segments ADD COLUMN legacyShort INTEGER NOT NULL DEFAULT 0")
                }
            }
        val MIGRATION_2_3 =
            object : Migration(2, 3) {
                override suspend fun migrate(connection: SQLiteConnection) {
                    connection.execSQL("ALTER TABLE approved_sources ADD COLUMN creatorId TEXT NOT NULL DEFAULT ''")
                    connection.execSQL("ALTER TABLE approved_sources ADD COLUMN provenance TEXT NOT NULL DEFAULT ''")
                    connection.execSQL("ALTER TABLE approved_sources ADD COLUMN lineage TEXT NOT NULL DEFAULT '[]'")
                    connection.execSQL("ALTER TABLE approved_sources ADD COLUMN width INTEGER NOT NULL DEFAULT 0")
                    connection.execSQL("ALTER TABLE approved_sources ADD COLUMN height INTEGER NOT NULL DEFAULT 0")
                    connection.execSQL(
                        "ALTER TABLE approved_segments ADD COLUMN auditStatus TEXT NOT NULL DEFAULT 'LEGACY_REVIEW_REQUIRED'",
                    )
                    connection.execSQL("ALTER TABLE approved_segments ADD COLUMN evidenceIdentity TEXT NOT NULL DEFAULT ''")
                    connection.execSQL(
                        "CREATE TABLE IF NOT EXISTS playback_executions (" +
                            "executionId TEXT NOT NULL PRIMARY KEY, owner TEXT NOT NULL, segmentId TEXT NOT NULL, " +
                            "sourceId TEXT NOT NULL, sourceStartMs INTEGER NOT NULL, sourceEndMs INTEGER NOT NULL, " +
                            "footageId TEXT NOT NULL, footageStartMs INTEGER NOT NULL, footageEndMs INTEGER NOT NULL, " +
                            "evidenceIdentity TEXT NOT NULL, status TEXT NOT NULL, cursorMs INTEGER NOT NULL, " +
                            "updatedAt INTEGER NOT NULL)",
                    )
                    connection.execSQL(
                        "CREATE TABLE IF NOT EXISTS watched_spans (" +
                            "spanId TEXT NOT NULL PRIMARY KEY, executionId TEXT NOT NULL, sourceId TEXT NOT NULL, " +
                            "sourceStartMs INTEGER NOT NULL, sourceEndMs INTEGER NOT NULL, footageId TEXT NOT NULL, " +
                            "footageStartMs INTEGER NOT NULL, footageEndMs INTEGER NOT NULL)",
                    )
                }
            }
        val MIGRATION_3_4 =
            object : Migration(3, 4) {
                override suspend fun migrate(connection: SQLiteConnection) {
                    connection.execSQL(
                        "CREATE TABLE IF NOT EXISTS segment_play_history (" +
                            "segmentId TEXT NOT NULL PRIMARY KEY, sourceId TEXT NOT NULL, " +
                            "lastPlayedAt INTEGER NOT NULL, playCount INTEGER NOT NULL)",
                    )
                }
            }

        @Volatile private var instance: CuratedDatabase? = null

        fun get(context: Context): CuratedDatabase =
            instance ?: synchronized(this) {
                instance ?: Room
                    .databaseBuilder(context.applicationContext, CuratedDatabase::class.java, "approved_footage.db")
                    .addMigrations(MIGRATION_1_2, MIGRATION_2_3, MIGRATION_3_4)
                    .setDriver(AndroidSQLiteDriver())
                    .setJournalMode(JournalMode.WRITE_AHEAD_LOGGING)
                    .addCallback(
                        object : Callback() {
                            override suspend fun onOpen(connection: SQLiteConnection) {
                                connection.execSQL("PRAGMA synchronous=NORMAL")
                                connection.execSQL("PRAGMA busy_timeout=5000")
                            }
                        },
                    ).build()
                    .also { instance = it }
            }
    }
}
