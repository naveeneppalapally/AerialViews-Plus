package com.neilturner.aerialviews.utils

import android.os.Build
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import java.io.File

class LogcatCaptureTest {
    @TempDir
    lateinit var tempDir: File

    @Test
    fun `uses MediaStore starting on Android Q`() {
        assertFalse(LogcatCapture.usesMediaStore(Build.VERSION_CODES.P))
        assertTrue(LogcatCapture.usesMediaStore(Build.VERSION_CODES.Q))
        assertTrue(LogcatCapture.usesMediaStore(Build.VERSION_CODES.R))
    }

    @Test
    fun `falls back to latest cached log file when in-memory reference is null`() {
        val older =
            File(tempDir, "AerialViews_log_older.txt").apply {
                writeText("older")
                setLastModified(1_000L)
            }
        val newer =
            File(tempDir, "AerialViews_log_newer.txt").apply {
                writeText("newer")
                setLastModified(2_000L)
            }

        var snapshotCalled = false
        val resolved =
            LogcatCapture.resolveSourceLogFile(
                inMemoryFile = null,
                logsDir = tempDir,
                snapshotCapture = {
                    snapshotCalled = true
                    null
                },
            )

        assertEquals(newer.absolutePath, resolved?.absolutePath)
        assertFalse(snapshotCalled)
        assertTrue(older.exists())
    }

    @Test
    fun `captures snapshot when neither in-memory nor cached log file exists`() {
        val snapshot = File(tempDir, "AerialViews_log_snapshot.txt").apply { writeText("snapshot") }

        val resolved =
            LogcatCapture.resolveSourceLogFile(
                inMemoryFile = File(tempDir, "missing.txt"),
                logsDir = File(tempDir, "empty_logs").apply { mkdirs() },
                snapshotCapture = { snapshot },
            )

        assertEquals(snapshot.absolutePath, resolved?.absolutePath)
    }
}
