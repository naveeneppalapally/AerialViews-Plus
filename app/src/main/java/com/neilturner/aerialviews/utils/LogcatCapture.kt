package com.neilturner.aerialviews.utils

import android.content.ContentValues
import android.content.Context
import android.media.MediaScannerConnection
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import com.neilturner.aerialviews.BuildConfig
import com.neilturner.aerialviews.data.network.NetworkHelper
import com.neilturner.aerialviews.ui.helpers.DeviceHelper
import timber.log.Timber
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

object LogcatCapture {
    private var process: Process? = null
    private var logFile: File? = null

    @Volatile
    private var stopping = false

    fun start(context: Context) {
        stop() // Ensure any existing process is stopped
        stopping = false

        val logsDir = File(context.cacheDir, "logs")
        if (!logsDir.exists()) {
            logsDir.mkdirs()
        }

        // Clear existing log files in the cache logs directory
        logsDir.listFiles()?.forEach { it.delete() }

        val targetFile = createTimestampedLogFile(logsDir)
        logFile = targetFile

        writeDiagnosticHeader(context, targetFile)

        try {
            val command = arrayOf("logcat", "-v", "threadtime")
            process = Runtime.getRuntime().exec(command)

            // Use a separate thread to read from logcat output and write to file
            Thread {
                try {
                    process?.inputStream?.use { input ->
                        FileOutputStream(targetFile, true).use { output ->
                            input.copyTo(output)
                        }
                    }
                } catch (e: IOException) {
                    if (!stopping) {
                        Timber.e(e, "Error writing logcat to file")
                    }
                }
            }.start()

            Timber.i("Started logcat capture to ${targetFile.absolutePath}")
        } catch (e: IOException) {
            Timber.e(e, "Failed to start logcat process")
        }
    }

    private fun writeDiagnosticHeader(
        context: Context,
        targetFile: File,
    ) {
        val header =
            StringBuilder()
                .apply {
                    append("=== AerialViews Diagnostic Log ===\n")
                    append("Timestamp: ${SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(Date())}\n")
                    append(
                        "App Version: ${BuildConfig.VERSION_NAME} (${BuildConfig.VERSION_CODE}) - ${BuildConfig.FLAVOR} ${BuildConfig.BUILD_TYPE}\n",
                    )
                    append("Device: ${DeviceHelper.deviceName()}\n")
                    append("Android: ${DeviceHelper.androidVersion()}\n")
                    append("CPU: ${DeviceHelper.getCpuInfo()}\n")
                    append("Memory: ${DeviceHelper.getMemoryInfo(context)}\n")
                    append("Display: ${DeviceHelper.getDisplayInfo(context)}\n")
                    append("Network: ${getNetworkInfo(context)}\n")
                    append("==================================\n\n")
                }.toString()

        try {
            FileOutputStream(targetFile).use { it.write(header.toByteArray()) }
        } catch (e: IOException) {
            Timber.e(e, "Failed to write diagnostic header")
        }
    }

    private fun getNetworkInfo(context: Context): String {
        val type = NetworkHelper.getNetworkType(context)
        val capabilities = NetworkHelper.getActiveNetworkCapabilities(context) ?: return type

        val linkSpeed =
            if (capabilities.linkDownstreamBandwidthKbps > 0) {
                ", Down: ${capabilities.linkDownstreamBandwidthKbps / 1000}Mbps, Up: ${capabilities.linkUpstreamBandwidthKbps / 1000}Mbps"
            } else {
                ""
            }

        return "$type$linkSpeed"
    }

    fun stop() {
        try {
            stopping = true
            process?.destroy()
            process = null
            Timber.i("Stopped logcat capture")
        } catch (e: Exception) {
            Timber.e(e, "Error stopping logcat process")
        }
    }

    fun saveToDocuments(context: Context): String? {
        val currentLogFile = resolveOrCaptureLogFile(context) ?: return null

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            return saveViaMediaStore(context, currentLogFile)
                ?: saveToAppExternalDocuments(context, currentLogFile)
        }

        val publicPath = saveToLegacyPublicDocuments(context, currentLogFile)
        return publicPath ?: saveToAppExternalDocuments(context, currentLogFile)
    }

    internal fun resolveSourceLogFile(
        inMemoryFile: File?,
        logsDir: File,
        snapshotCapture: () -> File?,
    ): File? {
        if (inMemoryFile != null && inMemoryFile.isFile) {
            return inMemoryFile
        }
        val latestCached =
            logsDir
                .listFiles()
                ?.filter { it.isFile && it.length() > 0 }
                ?.maxByOrNull { it.lastModified() }
        if (latestCached != null) {
            return latestCached
        }
        return snapshotCapture()?.takeIf { it.isFile }
    }

    internal fun usesMediaStore(sdkInt: Int): Boolean = sdkInt >= Build.VERSION_CODES.Q

    private fun resolveOrCaptureLogFile(context: Context): File? {
        val logsDir = File(context.cacheDir, "logs")
        val resolved =
            resolveSourceLogFile(
                inMemoryFile = logFile,
                logsDir = logsDir,
                snapshotCapture = { captureSnapshotToCache(context, logsDir) },
            )
        if (resolved != null) {
            logFile = resolved
        }
        return resolved
    }

    private fun createTimestampedLogFile(logsDir: File): File {
        val timestamp = SimpleDateFormat("yyyy-MM-dd_HH-mm-ss", Locale.US).format(Date())
        return File(logsDir, "AerialViews_log_$timestamp.txt")
    }

    private fun captureSnapshotToCache(
        context: Context,
        logsDir: File,
    ): File? =
        try {
            if (!logsDir.exists()) {
                logsDir.mkdirs()
            }
            val snapshotFile = createTimestampedLogFile(logsDir)
            writeDiagnosticHeader(context, snapshotFile)
            val dumpProcess = Runtime.getRuntime().exec(arrayOf("logcat", "-d", "-v", "threadtime"))
            dumpProcess.inputStream.use { input ->
                FileOutputStream(snapshotFile, true).use { output ->
                    input.copyTo(output)
                }
            }
            dumpProcess.waitFor()
            snapshotFile
        } catch (e: Exception) {
            Timber.e(e, "Failed to capture fallback logcat snapshot")
            null
        }

    @Suppress("DEPRECATION")
    private fun saveToLegacyPublicDocuments(
        context: Context,
        currentLogFile: File,
    ): String? =
        try {
            val docsDir = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOCUMENTS)
            if (!docsDir.exists()) {
                docsDir.mkdirs()
            }

            val destFile = File(docsDir, currentLogFile.name)
            currentLogFile.copyTo(destFile, overwrite = true)

            // Notify Media Scanner so the file appears immediately over MTP / USB
            MediaScannerConnection.scanFile(
                context,
                arrayOf(destFile.absolutePath),
                null,
                null,
            )

            Timber.i("Saved logcat copy to ${destFile.absolutePath}")
            destFile.absolutePath
        } catch (e: Exception) {
            Timber.e(e, "Failed to save log to Documents")
            null
        }

    private fun saveToAppExternalDocuments(
        context: Context,
        currentLogFile: File,
    ): String? =
        try {
            val docsDir = context.getExternalFilesDir(Environment.DIRECTORY_DOCUMENTS) ?: return null
            if (!docsDir.exists()) {
                docsDir.mkdirs()
            }
            val destFile = File(docsDir, currentLogFile.name)
            currentLogFile.copyTo(destFile, overwrite = true)
            Timber.i("Saved logcat copy to app documents fallback: ${destFile.absolutePath}")
            destFile.absolutePath
        } catch (e: Exception) {
            Timber.e(e, "Failed to save log to app external Documents")
            null
        }

    private fun saveViaMediaStore(
        context: Context,
        currentLogFile: File,
    ): String? {
        val resolver = context.contentResolver
        val externalUri = MediaStore.Files.getContentUri("external")
        val values =
            ContentValues().apply {
                put(MediaStore.MediaColumns.DISPLAY_NAME, currentLogFile.name)
                put(MediaStore.MediaColumns.MIME_TYPE, "text/plain")
                put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOCUMENTS)
            }
        var insertedUri: android.net.Uri? = null
        return try {
            insertedUri = resolver.insert(externalUri, values) ?: return null
            val stream = resolver.openOutputStream(insertedUri)
            if (stream == null) {
                resolver.delete(insertedUri, null, null)
                return null
            }
            stream.use { out ->
                currentLogFile.inputStream().use { input -> input.copyTo(out) }
            }
            val displayPath = "${Environment.DIRECTORY_DOCUMENTS}/${currentLogFile.name}"
            Timber.i("Saved logcat copy via MediaStore to $displayPath")
            displayPath
        } catch (e: Exception) {
            insertedUri?.let { uri -> runCatching { resolver.delete(uri, null, null) } }
            Timber.e(e, "Failed to save log via MediaStore")
            null
        }
    }
}
