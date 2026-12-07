package com.neilturner.aerialviews.services.projectivy

import android.content.Context
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheDatabase
import com.neilturner.aerialviews.providers.youtube.YouTubeCacheEntity
import com.neilturner.aerialviews.providers.youtube.YouTubeDashMediaSpec
import com.neilturner.aerialviews.providers.youtube.YouTubeDashSpecCodec
import com.neilturner.aerialviews.providers.youtube.YouTubeFeature
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeoutOrNull
import timber.log.Timber
import java.io.File

/**
 * Disk-backed manifest cache under `cacheDir/projectivy_mpd` served read-only
 * by [ProjectivyDashContentProvider].
 */
internal object ProjectivyDashManifestStore {
    private const val DIR_NAME = "projectivy_mpd"
    private const val MAX_CACHED_MPD_FILES = 40
    private const val STREAM_REFRESH_TIMEOUT_MS = 8_000L
    private val fileLock = Any()

    fun authorityFor(context: Context): String = "${context.packageName}.projectivy.mpd"

    internal fun isManifestExpired(
        expiresAtMs: Long,
        nowMs: Long = System.currentTimeMillis(),
    ): Boolean = expiresAtMs > 0L && nowMs >= expiresAtMs

    internal fun resolveFreshSpec(
        entry: YouTubeCacheEntity?,
        nowMs: Long = System.currentTimeMillis(),
    ): YouTubeDashMediaSpec? {
        if (entry == null || entry.isBad) {
            return null
        }
        if (entry.streamUrlExpiresAt <= nowMs) {
            return null
        }
        return YouTubeDashSpecCodec.decodeOrNull(entry.dashMetadataJson)
    }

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
        val appContext = context.applicationContext
        val dir = manifestDir(appContext)
        val target = File(dir, fileName)
        val nowMs = System.currentTimeMillis()
        val uriExpired = isManifestExpired(parsed.expiresAtMs, nowMs)
        synchronized(fileLock) {
            if (target.isFile && target.length() > 0L) {
                if (!uriExpired) {
                    return target
                }
                // Evict stale manifest XML once the URI's stream expiry has passed.
                target.delete()
            }
        }

        // Rebuild from Room cache when fresh, or re-extract via NewPipe if streams expired.
        val rebuiltXml =
            runCatching {
                runBlocking {
                    val dao = YouTubeCacheDatabase.getInstance(appContext).youtubeCacheDao()
                    val watchUrl = "https://www.youtube.com/watch?v=${parsed.videoId}"
                    val entry = dao.getByVideoPageUrl(watchUrl)
                    val freshSpec = resolveFreshSpec(entry, nowMs)
                    val fallbackDurationMs =
                        entry
                            ?.durationSeconds
                            ?.toLong()
                            ?.coerceAtLeast(0L)
                            ?.times(1000L) ?: 0L
                    if (freshSpec != null) {
                        return@runBlocking ProjectivyDashManifestBuilder.buildMpdXml(
                            spec = freshSpec,
                            startMs = parsed.startMs,
                            fallbackDurationMs = fallbackDurationMs,
                        )
                    }

                    YouTubeFeature.initialize(appContext)
                    val refreshed =
                        withTimeoutOrNull(STREAM_REFRESH_TIMEOUT_MS) {
                            YouTubeFeature.repository(appContext).preloadProjectivyPlayback(watchUrl)
                        } ?: return@runBlocking null
                    val refreshedSpec = refreshed.dashMediaSpec ?: return@runBlocking null
                    ProjectivyDashManifestBuilder.buildMpdXml(
                        spec = refreshedSpec,
                        startMs = parsed.startMs,
                        fallbackDurationMs = fallbackDurationMs,
                    )
                }
            }.getOrNull() ?: return null

        return writeManifestFile(appContext, fileName, rebuiltXml, overwrite = uriExpired)
    }

    private fun manifestDir(context: Context): File = File(context.applicationContext.cacheDir, DIR_NAME)

    private fun writeManifestFile(
        context: Context,
        fileName: String,
        xml: String,
        overwrite: Boolean = false,
    ): File? =
        synchronized(fileLock) {
            runCatching {
                val dir = manifestDir(context)
                if (!dir.exists()) {
                    dir.mkdirs()
                }
                val target = File(dir, fileName)
                if (overwrite || !target.isFile || target.length() == 0L) {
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
