package com.neilturner.aerialviews.services.projectivy

import android.content.ContentProvider
import android.content.ContentValues
import android.database.Cursor
import android.database.MatrixCursor
import android.net.Uri
import android.os.Build
import android.os.CancellationSignal
import android.os.Handler
import android.os.HandlerThread
import android.os.ParcelFileDescriptor
import android.os.ProxyFileDescriptorCallback
import android.os.storage.StorageManager
import android.provider.OpenableColumns
import android.system.ErrnoException
import android.system.OsConstants
import androidx.annotation.RequiresApi
import com.neilturner.aerialviews.R
import com.neilturner.aerialviews.data.network.JsonHelper
import com.neilturner.aerialviews.models.videos.Apple2018Videos
import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.json.decodeFromStream
import okhttp3.Call
import okhttp3.HttpUrl.Companion.toHttpUrl
import java.io.FileNotFoundException
import java.io.IOException
import java.util.concurrent.Semaphore
import java.util.concurrent.atomic.AtomicBoolean

/** Private, read-only: only exact catalog URIs granted to the launcher can be opened externally. */
class AppleWallpaperProvider : ContentProvider() {
    internal var testCalls: Call.Factory? = null

    @OptIn(ExperimentalSerializationApi::class)
    private val bundled by lazy {
        requireNotNull(context).resources.openRawResource(R.raw.tvos26).use { input ->
            JsonHelper.json
                .decodeFromStream<Apple2018Videos>(input)
                .assets
                .orEmpty()
                .flatMap { listOfNotNull(it.video1080h264, it.video1080sdr, it.video1080hdr, it.video4ksdr, it.video4khdr) }
                .toSet()
        }
    }

    private fun asset(uri: Uri): String? = AppleWallpaperAsset.resolve(uri.toString(), "${context?.packageName}.projectivy.apple", bundled)

    override fun onCreate(): Boolean = true

    override fun getType(uri: Uri): String? = asset(uri)?.let { "video/quicktime" }

    override fun openFile(
        uri: Uri,
        mode: String,
    ): ParcelFileDescriptor = openFile(uri, mode, null)

    override fun openFile(
        uri: Uri,
        mode: String,
        signal: CancellationSignal?,
    ): ParcelFileDescriptor {
        if (Build.VERSION.SDK_INT < 26 || mode != "r") throw FileNotFoundException("Read-only; API 26+ required")
        signal?.throwIfCanceled()
        val source = asset(uri) ?: throw FileNotFoundException("Not a bundled Apple movie")
        return openSeekable(source, signal)
    }

    @RequiresApi(26)
    private fun openSeekable(
        source: String,
        signal: CancellationSignal?,
    ): ParcelFileDescriptor {
        val manager = context?.getSystemService(StorageManager::class.java) ?: throw FileNotFoundException("Storage service unavailable")
        val reader = AppleWallpaperReader(source.toHttpUrl(), testCalls ?: AppleWallpaperReader.client)
        val thread = HandlerThread("apple-wallpaper-read")
        if (!slots.tryAcquire()) throw FileNotFoundException("Too many simultaneous wallpaper reads")
        var opened = false
        val released = AtomicBoolean()

        fun release() {
            if (!released.compareAndSet(false, true)) return
            signal?.setOnCancelListener(null)
            reader.close()
            thread.quitSafely()
            slots.release()
        }
        try {
            thread.start()
            signal?.setOnCancelListener(reader::close)
            signal?.throwIfCanceled()
            val callback =
                object : ProxyFileDescriptorCallback() {
                    override fun onGetSize(): Long = io { reader.size() }

                    override fun onRead(
                        offset: Long,
                        size: Int,
                        data: ByteArray,
                    ): Int = io { reader.read(offset, size, data) }

                    override fun onRelease() = release()
                }
            return manager.openProxyFileDescriptor(ParcelFileDescriptor.MODE_READ_ONLY, callback, Handler(thread.looper)).also {
                opened =
                    true
            }
        } finally {
            if (!opened) release()
        }
    }

    override fun query(
        uri: Uri,
        projection: Array<out String>?,
        selection: String?,
        selectionArgs: Array<out String>?,
        sortOrder: String?,
    ): Cursor? {
        val url = asset(uri) ?: return null
        val columns = projection ?: arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE)
        return MatrixCursor(columns).apply {
            val row = newRow()
            columns.forEach { row.add(if (it == OpenableColumns.DISPLAY_NAME) url.substringAfterLast('/') else null) }
        }
    }

    override fun insert(
        uri: Uri,
        values: ContentValues?,
    ): Uri? = throw UnsupportedOperationException("Read-only provider")

    override fun update(
        uri: Uri,
        values: ContentValues?,
        selection: String?,
        selectionArgs: Array<out String>?,
    ): Int = throw UnsupportedOperationException("Read-only provider")

    override fun delete(
        uri: Uri,
        selection: String?,
        selectionArgs: Array<out String>?,
    ): Int = throw UnsupportedOperationException("Read-only provider")

    private companion object {
        val slots = Semaphore(8)

        inline fun <T> io(operation: () -> T): T =
            try {
                operation()
            } catch (e: IOException) {
                throw ErrnoException("Apple wallpaper read", OsConstants.EIO, e)
            }
    }
}
