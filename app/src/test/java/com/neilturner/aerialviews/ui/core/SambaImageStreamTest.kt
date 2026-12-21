package com.neilturner.aerialviews.ui.core

import android.net.Uri
import com.hierynomus.smbj.SMBClient
import com.hierynomus.smbj.connection.Connection
import com.hierynomus.smbj.session.Session
import com.hierynomus.smbj.share.DiskShare
import com.hierynomus.smbj.share.File
import io.mockk.every
import io.mockk.mockk
import org.junit.jupiter.api.Assertions.assertArrayEquals
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertSame
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Test
import java.io.ByteArrayInputStream
import java.io.IOException
import java.util.concurrent.CancellationException

internal class SambaImageStreamTest {
    private val closed = mutableListOf<String>()
    private val bytes = byteArrayOf(1, 2, 3)
    private val input =
        object : ByteArrayInputStream(bytes) {
            override fun close() {
                closed.add("stream")
            }
        }
    private val file =
        mockk<File> {
            every { inputStream } returns input
            every { close() } answers { closed += "file" }
        }
    private val share =
        mockk<DiskShare> {
            every { openFile("image.jpg", any(), null, any(), any(), null) } returns file
            every { close() } answers { closed += "share" }
        }
    private val session =
        mockk<Session> {
            every { connectShare("images") } returns share
            every { close() } answers { closed += "session" }
        }
    private val connection = mockk<Connection> { every { authenticate(any()) } returns session }
    private val client =
        mockk<SMBClient> {
            every { connect("fixture.invalid") } returns connection
            every { close() } answers { closed += "client" }
        }
    private val uri =
        mockk<Uri> {
            every { host } returns "fixture.invalid"
            every { userInfo } returns "fixture-user"
            every { pathSegments } returns listOf("images", "image.jpg")
            every { getQueryParameter(any()) } returns null
        }

    @Test
    fun `decoder reads the file then closes all owners exactly once`() {
        val image = requireNotNull(ImagePlayerHelper.streamFromSambaFile(uri) { client })
        assertArrayEquals(bytes, image.readBytes())
        assertEquals(emptyList<String>(), closed)
        image.close()
        image.close()
        assertEquals(listOf("stream", "file", "share", "session", "client"), closed)
    }

    @Test
    fun `one failed close does not strand later SMB resources`() {
        every { file.close() } answers {
            closed.add("file")
            throw IOException("fixture file close")
        }
        val image = requireNotNull(ImagePlayerHelper.streamFromSambaFile(uri) { client })
        assertArrayEquals(bytes, image.readBytes())
        image.close() // A cleanup-only error must not invalidate a successfully decoded image.
        image.close()
        assertEquals(listOf("stream", "file", "share", "session", "client"), closed)
    }

    @Test
    fun `cancelled partial acquisition unwinds and preserves the cancellation`() {
        val cancelled = CancellationException("fixture cancellation")
        every { file.inputStream } throws cancelled
        val cleanupFailure = IOException("fixture cleanup")
        every { share.close() } answers {
            closed.add("share")
            throw cleanupFailure
        }
        val thrown = assertThrows(CancellationException::class.java) { ImagePlayerHelper.streamFromSambaFile(uri) { client } }
        assertSame(cancelled, thrown)
        assertSame(cleanupFailure, thrown.suppressed.single())
        assertEquals(listOf("file", "share", "session", "client"), closed)
    }
}
