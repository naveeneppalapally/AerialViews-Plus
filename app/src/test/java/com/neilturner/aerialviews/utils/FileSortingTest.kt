package com.neilturner.aerialviews.utils

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import java.io.File
import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.attribute.FileTime

internal class FileSortingTest {
    @TempDir
    lateinit var root: Path

    @Test
    fun `sort snapshots changing timestamps once and preserves equal keys`() {
        // A mount can report a transient zero on a subsequent stat. No actual mount is used.
        val files = List(4096) { index -> ChangingFile("clip-$index.mp4", (index * 17L) % 101) }
        val expected = files.sortedByDescending { it.firstTimestamp }
        assertEquals(expected, files.sortedByLastModifiedDescending())
        assertTrue(files.all { it.reads == 1 }, "Sort must stat each entry just once")
    }

    @Test
    fun `rescan on local and removable paths uses fresh timestamps and keeps missing entries last`() {
        val local = Files.createDirectory(root.resolve("local")).resolve("old.jpg")
        val usb = Files.createDirectory(root.resolve("removable")).resolve("new.mp4")
        val removed = root.resolve("missing.mp3")
        Files.createFile(local)
        Files.createFile(usb)
        Files.setLastModifiedTime(local, FileTime.fromMillis(1000))
        Files.setLastModifiedTime(usb, FileTime.fromMillis(2000))
        val entries = listOf(removed.toFile(), local.toFile(), usb.toFile())
        assertEquals(listOf(usb, local, removed).map(Path::toFile), entries.sortedByLastModifiedDescending())

        Files.setLastModifiedTime(local, FileTime.fromMillis(3000))
        assertEquals(listOf(local, usb, removed).map(Path::toFile), entries.sortedByLastModifiedDescending())
        Files.delete(usb)
        // Disappearing entries read as 0; equal keys keep their input order until the next scan.
        assertEquals(listOf(local, removed, usb).map(Path::toFile), entries.sortedByLastModifiedDescending())
    }

    @Test
    fun `no extra filesystem reads for empty and singleton scans`() {
        assertEquals(emptyList<File>(), emptyList<File>().sortedByLastModifiedDescending())
        val item = ChangingFile("only", 1L)
        assertEquals(listOf(item), listOf(item).sortedByLastModifiedDescending())
        assertEquals(0, item.reads)
    }

    private class ChangingFile(
        path: String,
        val firstTimestamp: Long,
    ) : File(path) {
        var reads = 0
            private set

        override fun lastModified(): Long = if (reads++ == 0) firstTimestamp else 0L
    }
}
