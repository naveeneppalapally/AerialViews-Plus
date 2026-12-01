package com.neilturner.aerialviews.providers.curated

import android.content.Context
import android.database.sqlite.SQLiteDatabase
import androidx.room3.Room
import androidx.sqlite.driver.AndroidSQLiteDriver
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

// Isolated disposable-emulator regression; never reads the user database.
@RunWith(AndroidJUnit4::class)
class CuratedHistoryPersistenceTest {
    @Test fun versionOneMigrationPreservesPreciseHistoryAndSegments() =
        runBlocking<Unit> {
            val instrumentation = InstrumentationRegistry.getInstrumentation()
            val context = instrumentation.targetContext
            val name = "isolated-v1-migration-test.db"
            context.deleteDatabase(name)
            val file = context.getDatabasePath(name).also { it.parentFile?.mkdirs() }
            val schemaJson =
                instrumentation.context.assets
                    .open("streaming-schema-v1.json")
                    .bufferedReader()
                    .use { it.readText() }
            val schema = JSONObject(schemaJson).getJSONObject("database")
            SQLiteDatabase.openOrCreateDatabase(file, null).use { old ->
                val entities = schema.getJSONArray("entities")
                for (i in 0 until entities.length()) {
                    val entity = entities.getJSONObject(i)
                    old.execSQL(entity.getString("createSql").replace("${'$'}{TABLE_NAME}", entity.getString("tableName")))
                }
                old.execSQL("CREATE TABLE room_master_table (id INTEGER PRIMARY KEY,identity_hash TEXT)")
                old.execSQL("INSERT INTO room_master_table VALUES (42,?)", arrayOf(schema.getString("identityHash")))
                old.execSQL(
                    "INSERT INTO approved_segments VALUES " +
                        "('segment','source','revision',1000,301000,'canonical',0,300000,'FOREST',1)",
                )
                old.execSQL(
                    "INSERT INTO footage_ledger VALUES " +
                        "('reservation','segment','source',1000,301000,'canonical',0,300000,1,1000,2500)",
                )
                old.version = 1
            }
            val migrated =
                Room
                    .databaseBuilder(context, CuratedDatabase::class.java, name)
                    .addMigrations(
                        CuratedDatabase.MIGRATION_1_2,
                        CuratedDatabase.MIGRATION_2_3,
                        CuratedDatabase.MIGRATION_3_4,
                    ).setDriver(AndroidSQLiteDriver())
                    .build()
            try {
                assertEquals(1, migrated.dao().ledger().size)
                assertEquals(
                    2500L,
                    migrated
                        .dao()
                        .ledger()
                        .single()
                        .lastRenderedMs,
                )
                assertTrue(
                    !migrated
                        .dao()
                        .active()
                        .single()
                        .legacyShort,
                )
            } finally {
                migrated.close()
                context.deleteDatabase(name)
            }
        }

    @Test fun armedExecutionAndDisjointSpansSurviveReopenAndAreQuarantinedWithoutExpiryRollover() =
        runBlocking<Unit> {
            val context = ApplicationProvider.getApplicationContext<Context>()
            val name = "isolated-execution-recovery.db"
            context.deleteDatabase(name)

            fun open() = Room.databaseBuilder(context, CuratedDatabase::class.java, name).setDriver(AndroidSQLiteDriver()).build()
            val first = open()
            first.dao().execution(
                PlaybackExecution(
                    "e",
                    "old-process",
                    "segment",
                    "source",
                    3700000,
                    4180000,
                    "family",
                    0,
                    480000,
                    "proof",
                    "PLAYING",
                    10000,
                    1,
                ),
            )
            first.dao().watched(WatchedSpan("a", "e", "source", 3700000, 3711000, "family", 0, 11000))
            first.dao().watched(WatchedSpan("b", "e", "source", 3940000, 3951000, "family", 240000, 251000))
            first.close()
            val second = open()
            try {
                second.dao().recover("new-process")
                assertEquals("UNCERTAIN", second.dao().execution("e")!!.status)
                assertEquals(2, second.dao().watched().size)
                assertEquals(
                    480000L,
                    second
                        .dao()
                        .execution("e")!!
                        .blocker()
                        .endMs,
                )
            } finally {
                second.close()
                context.deleteDatabase(name)
            }
        }

    @Test fun reservationSurvivesDatabaseReopenAndCatalogRemoval() =
        runBlocking<Unit> {
            val context = ApplicationProvider.getApplicationContext<Context>()
            val name = "isolated-footage-history-test.db"
            context.deleteDatabase(name)

            fun open() = Room.databaseBuilder(context, CuratedDatabase::class.java, name).setDriver(AndroidSQLiteDriver()).build()
            val first = open()
            first.dao().reserve(FootageReservation("reserved", "segment", "source", 3_700_000, 4_000_000, "canonical", 0, 300_000, 1))
            first.close()
            val second = open()
            second.dao().deactivate()
            val history = second.dao().ledger()
            assertEquals(1, history.size)
            val reupload = ApprovedSegment("new-id", "different-source", "new-revision", 0, 300_000, "canonical", 0, 300_000, "FOREST")
            assertTrue(FootagePolicy.overlaps(reupload, history.single()))
            second.close()
            context.deleteDatabase(name)
        }
}
