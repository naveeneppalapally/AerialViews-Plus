package com.neilturner.aerialviews.services.projectivy

import android.content.Context
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase
import com.neilturner.aerialviews.providers.youtube.YouTubeDashMediaSpec
import com.neilturner.aerialviews.providers.youtube.YouTubeDashSpecCodec
import kotlinx.coroutines.runBlocking
import timber.log.Timber
import java.io.File

/**
 * Disk-backed manifest cache under `cacheDir/projectivy_mpd` served read-only
 * by [ProjectivyDashContentProvider].
 */
internal object ProjectivyDashManifestStore {
    private const val DIR_NAME = "projectivy_mpd"
    private const val MAX_CACHED_MPD_FILES = 40
    private val fileLock = Any()

    fun authorityFor(context: Context): String = "${context.packageName}.projectivy.mpd"

    fun prepareMpdUri(
        context: Context,
        videoId: String,
        startMs: Long,
        expiresAtMs: Long,
        spec: YouTubeDashMediaSpec,
        fallbackDurationMs: Long,
        fragments: String?,
    ): String? {
        val totalDurationMs =
            spec.durationMs.takeIf { it > 0L }
                ?: fallbackDurationMs.takeIf { it > 0L }
                ?: 0L
        val effectiveStartMs = ProjectivyDashManifestBuilder.clampStartMs(startMs, totalDurationMs)
        val xml =
            ProjectivyDashManifestBuilder.buildMpdXml(
                spec = spec,
                startMs = effectiveStartMs,
                fallbackDurationMs = fallbackDurationMs,
            ) ?: return null

        val safeExp = expiresAtMs.coerceAtLeast(0L)
        val fileName = ProjectivyDashManifestBuilder.buildFileName(videoId, effectiveStartMs, safeExp)
        writeManifestFile(context, fileName, xml)

        return ProjectivyDashManifestBuilder.buildContentUri(
            authority = authorityFor(context),
            videoId = videoId,
            startMs = effectiveStartMs,
            expiresAtMs = safeExp,
            fragments = fragments,
        )
    }

    fun resolveOrRebuildManifestFile(
        context: Context,
        fileName: String,
    ): File? {
        val parsed = ProjectivyDashManifestBuilder.parseMpdFileName(fileName) ?: return null
        val dir = manifestDir(context)
        val target = File(dir, fileName)
        synchronized(fileLock) {
            if (target.isFile && target.length() > 0L) {
                return target
            }
        }

        // If the OS evicted cacheDir after Projectivy received the URI, rebuild from Room cache.
        val rebuiltXml =
            runCatching {
                runBlocking {
                    val dao = YouTubeCacheDatabase.getInstance(context.applicationContext).youtubeCacheDao()
                    val watchUrl = "https://www.youtube.com/watch?v=${parsed.videoId}"
                    val entry = dao.getByVideoPageUrl(watchUrl) ?: return@runBlocking null
                    val spec = YouTubeDashSpecCodec.decodeOrNull(entry.dashMetadataJson) ?: return@runBlocking null
                    ProjectivyDashManifestBuilder.buildMpdXml(
                        spec = spec,
                        startMs = parsed.startMs,
                        fallbackDurationMs = entry.durationSeconds.toLong().coerceAtLeast(0L) * 1000L,
                    )
                }
            }.getOrNull() ?: return null

        return writeManifestFile(context, fileName, rebuiltXml)
    }

    private fun manifestDir(context: Context): File = File(context.applicationContext.cacheDir, DIR_NAME)

    private fun writeManifestFile(
        context: Context,
        fileName: String,
        xml: String,
    ): File? =
        synchronized(fileLock) {
            runCatching {
                val dir = manifestDir(context)
                if (!dir.exists()) {
                    dir.mkdirs()
                }
                val target = File(dir, fileName)
                if (!target.isFile || target.length() == 0L) {
                    val tmp = File(dir, "$fileName.tmp")
                    tmp.writeText(xml, Charsets.UTF_8)
                    if (!tmp.renameTo(target)) {
                        target.writeText(xml, Charsets.UTF_8)
                        tmp.delete()
                    }
                }
                pruneExcessFilesLocked(dir, keepName = fileName)
                target
            }.onFailure { error ->
                Timber.w(error, "Failed writing Projectivy MPD manifest %s", fileName)
            }.getOrNull()
        }

    private fun pruneExcessFilesLocked(
        dir: File,
        keepName: String,
    ) {
        val files =
            dir
                .listFiles { file -> file.isFile && file.name.endsWith(".mpd") }
                ?.takeIf { it.size > MAX_CACHED_MPD_FILES }
                ?: return
        files
            .filter { it.name != keepName }
            .sortedBy { it.lastModified() }
            .take((files.size - MAX_CACHED_MPD_FILES).coerceAtLeast(0))
            .forEach { oldFile -> oldFile.delete() }
    }
}
