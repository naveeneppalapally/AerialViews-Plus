package com.neilturner.aerialviews.providers.curated

import android.content.Context
import android.content.SharedPreferences
import com.neilturner.aerialviews.models.prefs.YouTubeVideoPrefs
import com.neilturner.aerialviews.utils.DiagnosticField
import com.neilturner.aerialviews.utils.DiagnosticValue
import com.neilturner.aerialviews.utils.PlaybackIssue
import com.neilturner.aerialviews.utils.getPackageInfoCompat
import com.neilturner.aerialviews.utils.staleCatalog
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.OkHttpClient
import okhttp3.Request
import timber.log.Timber
import java.io.ByteArrayOutputStream
import java.io.File
import java.net.URI
import java.util.concurrent.TimeUnit
import java.util.zip.GZIPInputStream

data class CatalogUpdateNotice(
    val generation: String,
    val addedVideos: Int,
    val totalVideos: Int,
    val totalHours: Int,
)

sealed interface CatalogSyncResult {
    data class Updated(
        val generation: String,
        val entries: Int,
        val addedVideos: Int = 0,
        val totalVideos: Int = 0,
        val totalHours: Int = 0,
    ) : CatalogSyncResult {
        fun toNotice(): CatalogUpdateNotice =
            CatalogUpdateNotice(
                generation = generation,
                addedVideos = addedVideos,
                totalVideos = totalVideos,
                totalHours = totalHours,
            )
    }

    data object UpToDate : CatalogSyncResult

    data object SkippedRateLimited : CatalogSyncResult

    data class Failed(
        val reason: String,
        val cause: Throwable? = null,
    ) : CatalogSyncResult
}

data class CatalogFetchResponse(
    val code: Int,
    val bytes: ByteArray = ByteArray(0),
    val etag: String? = null,
    val lastModified: String? = null,
)

internal enum class CatalogFailure : DiagnosticValue {
    INVALID_CONFIGURATION,
    FETCH,
    INVALID_GENERATION,
    CHECKSUM,
    EMPTY_CATALOG,
    VALIDATION,
    APPLY,
}

internal enum class CatalogFallback : DiagnosticValue { LAST_KNOWN_GOOD_RETAINED, UNKNOWN }

private class EmptyCatalog : IllegalArgumentException("Catalog has no entries")

/**
 * Fetches, verifies, stages, and atomically promotes remote YouTube catalog generations
 * into `filesDir/youtube_catalog/`, keeping the previous working snapshot intact on any failure.
 */
class RemoteCatalogUpdater internal constructor(
    private val filesDir: File,
    private val prefs: SharedPreferences,
    private val baseUrlProvider: () -> String,
    private val fetcher: suspend (url: String, headers: Map<String, String>, maxBytes: Int) -> CatalogFetchResponse,
    private val clockMs: () -> Long = System::currentTimeMillis,
    private val minSyncIntervalMs: Long = DEFAULT_MIN_SYNC_INTERVAL_MS,
    private val bundledManifestProvider: () -> ByteArray? = { null },
    private val bundledCatalogProvider: () -> ApprovedCatalog? = { null },
    private val reportFailure: (CatalogFailure, CatalogFallback) -> Unit = { reason, fallback ->
        PlaybackIssue.CATALOG_UPDATE.report(DiagnosticField.REASON to reason, DiagnosticField.FALLBACK to fallback)
    },
    private val reportStale: () -> Unit = PlaybackIssue.STALE_CATALOG::report,
    private val beforeStagedValidateForTest: ((File) -> Unit)? = null,
) {
    private val syncMutex = Mutex()
    private val pendingNoticeLock = Any()

    suspend fun syncIfDue(
        minIntervalMs: Long = DEFAULT_FOREGROUND_SYNC_INTERVAL_MS,
        emitUpdateNotice: Boolean = true,
    ): CatalogSyncResult =
        withContext(Dispatchers.IO) {
            syncMutex.withLock {
                syncLocked(minIntervalMs = minIntervalMs, emitUpdateNotice = emitUpdateNotice)
            }
        }

    suspend fun sync(
        force: Boolean = false,
        emitUpdateNotice: Boolean = true,
    ): CatalogSyncResult =
        withContext(Dispatchers.IO) {
            syncMutex.withLock {
                syncLocked(
                    minIntervalMs = if (force) null else minSyncIntervalMs,
                    emitUpdateNotice = emitUpdateNotice,
                )
            }
        }

    private suspend fun syncLocked(
        minIntervalMs: Long?,
        emitUpdateNotice: Boolean,
    ): CatalogSyncResult {
        var reason = CatalogFailure.INVALID_CONFIGURATION
        var fallback = CatalogFallback.UNKNOWN
        val result = updateSnapshot(minIntervalMs, emitUpdateNotice, { reason = it }, { fallback = it })
        if (result is CatalogSyncResult.Failed) {
            reportFailure(if (result.cause is EmptyCatalog) CatalogFailure.EMPTY_CATALOG else reason, fallback)
        }
        return result
    }

    private suspend fun updateSnapshot(
        minIntervalMs: Long?,
        emitUpdateNotice: Boolean,
        phase: (CatalogFailure) -> Unit,
        fallback: (CatalogFallback) -> Unit,
    ): CatalogSyncResult {
        val now = clockMs()
        val lastAttempt = prefs.getLong(KEY_LAST_ATTEMPT_MS, 0L)
        if (minIntervalMs != null && lastAttempt > 0L && now - lastAttempt in 0 until minIntervalMs) {
            return CatalogSyncResult.SkippedRateLimited
        }
        prefs.edit().putLong(KEY_LAST_ATTEMPT_MS, now).apply()

        val baseUrl =
            normalizeHttpsBaseUrl(baseUrlProvider())
                ?: return CatalogSyncResult.Failed("Invalid catalog URL; HTTPS without credentials required")

        val targetDir = File(filesDir, CATALOG_DIR_NAME)
        val stagedDir = File(filesDir, STAGING_DIR_NAME)
        val backupDir = File(filesDir, BACKUP_DIR_NAME)

        val localValidManifest =
            synchronized(CATALOG_FILE_LOCK) {
                recoverInterruptedBackupLocked(filesDir)
                readValidLocalManifest(targetDir)
            }
        val bundledValidManifest =
            if (localValidManifest == null) {
                bundledManifestProvider()?.let { bytes ->
                    runCatching { parseAndValidateManifest(bytes) }.getOrNull()
                }
            } else {
                null
            }
        // Only the local generation has both its manifest and retained artifacts verified here.
        if (localValidManifest != null) fallback(CatalogFallback.LAST_KNOWN_GOOD_RETAINED)
        val effectiveManifest = localValidManifest ?: bundledValidManifest
        var activePublishedMs = effectiveManifest?.publishedAtMs
        val headers =
            buildMap {
                if (effectiveManifest != null) {
                    prefs.getString(KEY_MANIFEST_ETAG, null)?.takeIf { it.isNotBlank() }?.let {
                        put("If-None-Match", it)
                    }
                    prefs.getString(KEY_MANIFEST_LAST_MODIFIED, null)?.takeIf { it.isNotBlank() }?.let {
                        put("If-Modified-Since", it)
                    }
                }
            }

        return try {
            phase(CatalogFailure.FETCH)
            val manifestResponse = fetcher("${baseUrl}current.json", headers, MAX_MANIFEST_BYTES)
            if (manifestResponse.code == 304 && effectiveManifest != null) {
                prefs.edit().putLong(KEY_LAST_SUCCESS_MS, now).apply()
                return CatalogSyncResult.UpToDate
            }
            if (manifestResponse.code != 200) {
                return CatalogSyncResult.Failed("HTTP ${manifestResponse.code} fetching manifest")
            }

            phase(CatalogFailure.INVALID_GENERATION)
            val manifestBytes = manifestResponse.bytes
            val parsedManifest = parseAndValidateManifest(manifestBytes)
            val superseded = prefs.getStringSet(KEY_SUPERSEDED_GENERATIONS, emptySet()).orEmpty()
            if (parsedManifest.generation in superseded) {
                Timber.tag(TAG).d("Catalog rollback rejected: superseded generation")
                prefs
                    .edit()
                    .putLong(KEY_LAST_SUCCESS_MS, now)
                    .apply {
                        manifestResponse.etag?.let { putString(KEY_MANIFEST_ETAG, it) }
                        manifestResponse.lastModified?.let { putString(KEY_MANIFEST_LAST_MODIFIED, it) }
                    }.apply()
                return CatalogSyncResult.UpToDate
            }

            val isOlderPublished =
                bundledValidManifest != null &&
                    parsedManifest.publishedAtMs != null &&
                    bundledValidManifest.publishedAtMs != null &&
                    parsedManifest.publishedAtMs < bundledValidManifest.publishedAtMs
            if (bundledValidManifest != null &&
                (parsedManifest.generation == bundledValidManifest.generation || isOlderPublished)
            ) {
                if (isOlderPublished) Timber.tag(TAG).d("Catalog rollback rejected: older than bundled generation")
                val updatedSuperseded =
                    buildSet {
                        addAll(superseded)
                        if (isOlderPublished) {
                            add(parsedManifest.generation)
                        }
                    }
                prefs
                    .edit()
                    .putLong(KEY_LAST_SUCCESS_MS, now)
                    .putStringSet(KEY_SUPERSEDED_GENERATIONS, updatedSuperseded)
                    .apply {
                        manifestResponse.etag?.let { putString(KEY_MANIFEST_ETAG, it) }
                        manifestResponse.lastModified?.let { putString(KEY_MANIFEST_LAST_MODIFIED, it) }
                    }.apply()
                return CatalogSyncResult.UpToDate
            }

            if (localValidManifest != null && localValidManifest.generation == parsedManifest.generation) {
                prefs
                    .edit()
                    .putLong(KEY_LAST_SUCCESS_MS, now)
                    .putString(KEY_LAST_GENERATION, parsedManifest.generation)
                    .apply {
                        manifestResponse.etag?.let { putString(KEY_MANIFEST_ETAG, it) }
                        manifestResponse.lastModified?.let { putString(KEY_MANIFEST_LAST_MODIFIED, it) }
                    }.apply()
                return CatalogSyncResult.UpToDate
            }

            val catalogPath = "generations/${parsedManifest.generation}/catalog.json"
            val gzipPath = "generations/${parsedManifest.generation}/catalog.gzip"
            val evidencePath = parsedManifest.evidenceFile

            phase(CatalogFailure.FETCH)
            val catalogResponse = fetcher("$baseUrl$catalogPath", emptyMap(), MAX_ARTIFACT_BYTES)
            if (catalogResponse.code != 200) {
                return CatalogSyncResult.Failed("HTTP ${catalogResponse.code} fetching catalog.json")
            }
            val gzipResponse = fetcher("$baseUrl$gzipPath", emptyMap(), MAX_ARTIFACT_BYTES)
            if (gzipResponse.code != 200) {
                return CatalogSyncResult.Failed("HTTP ${gzipResponse.code} fetching catalog.gzip")
            }
            val evidenceResponse = fetcher("$baseUrl$evidencePath", emptyMap(), MAX_ARTIFACT_BYTES)
            if (evidenceResponse.code != 200) {
                return CatalogSyncResult.Failed("HTTP ${evidenceResponse.code} fetching evidence")
            }

            val catalogBytes = catalogResponse.bytes
            val gzipBytes = gzipResponse.bytes
            val evidenceBytes = evidenceResponse.bytes

            phase(CatalogFailure.CHECKSUM)
            require(ApprovedCatalog.sha256(catalogBytes) == parsedManifest.generation) {
                "catalog.json SHA-256 mismatch"
            }
            require(ApprovedCatalog.sha256(gzipBytes) == parsedManifest.gzipSha256) {
                "catalog.gzip SHA-256 mismatch"
            }
            require(ApprovedCatalog.sha256(evidenceBytes) == parsedManifest.evidenceSha256) {
                "evidence SHA-256 mismatch"
            }
            phase(CatalogFailure.VALIDATION)
            val decompressed = GZIPInputStream(gzipBytes.inputStream()).use { it.readBytes() }
            require(decompressed.contentEquals(catalogBytes)) {
                "catalog.gzip decompression mismatch"
            }

            val artifacts =
                mapOf(
                    catalogPath to catalogBytes,
                    gzipPath to gzipBytes,
                    evidencePath to evidenceBytes,
                )
            val approvedCatalog =
                YouTubeCatalog.readGeneration(manifestBytes) { path ->
                    artifacts[path] ?: throw IllegalArgumentException("Unexpected manifest path: $path")
                }
            require(approvedCatalog.segments.size == parsedManifest.entries) {
                "Entry count mismatch"
            }

            // Perform all local filesystem staging, on-disk verification, and atomic directory swap
            // strictly inside CATALOG_FILE_LOCK (with zero network I/O held inside the lock) so
            // concurrent catalog readers/recovery never delete an active staging directory.
            phase(CatalogFailure.APPLY)
            val previousVideoIds =
                synchronized(CATALOG_FILE_LOCK) {
                    recoverInterruptedBackupLocked(filesDir)
                    val prevIds = loadPreviousVideoIds(targetDir)
                    writeStagingDirectory(
                        stagedDir = stagedDir,
                        manifest = parsedManifest,
                        manifestBytes = manifestBytes,
                        catalogBytes = catalogBytes,
                        gzipBytes = gzipBytes,
                        evidenceBytes = evidenceBytes,
                    )
                    beforeStagedValidateForTest?.invoke(stagedDir)
                    checkNotNull(readValidLocalManifest(stagedDir)) {
                        "Staged catalog failed on-disk verification before promotion"
                    }
                    // A partial disk failure during promotion cannot prove which generation is active.
                    fallback(CatalogFallback.UNKNOWN)
                    promoteAtomicallyLocked(stagedDir, targetDir, backupDir)
                    activePublishedMs = parsedManifest.publishedAtMs
                    prevIds
                }

            val newVideoIds = approvedCatalog.sources.mapTo(HashSet()) { it.sourceId }
            val addedVideos = newVideoIds.count { it !in previousVideoIds }
            val totalVideos = newVideoIds.size
            val totalHours =
                Math
                    .round(
                        approvedCatalog.segments.sumOf { (it.endMs - it.startMs).coerceAtLeast(0L) } / 3_600_000.0,
                    ).toInt()
            val result =
                CatalogSyncResult.Updated(
                    generation = parsedManifest.generation,
                    entries = approvedCatalog.segments.size,
                    addedVideos = addedVideos,
                    totalVideos = totalVideos,
                    totalHours = totalHours,
                )
            val notice = result.toNotice()
            val editor =
                prefs
                    .edit()
                    .putLong(KEY_LAST_SUCCESS_MS, now)
                    .putString(KEY_LAST_GENERATION, parsedManifest.generation)
                    .putString(KEY_MANIFEST_ETAG, manifestResponse.etag)
                    .putString(KEY_MANIFEST_LAST_MODIFIED, manifestResponse.lastModified)
            synchronized(pendingNoticeLock) {
                if (emitUpdateNotice) {
                    writePendingNotice(editor, notice)
                } else {
                    clearPendingNoticeKeys(editor)
                }
                editor.apply()
            }
            if (emitUpdateNotice) {
                _catalogUpdateNotices.tryEmit(notice)
            }

            result
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            Timber.tag(TAG).w(error, "Remote catalog update rejected; keeping existing snapshot")
            CatalogSyncResult.Failed(error.message ?: error.javaClass.simpleName, error)
        } finally {
            if (staleCatalog(activePublishedMs, now)) reportStale()
            synchronized(CATALOG_FILE_LOCK) {
                if (stagedDir.exists()) {
                    stagedDir.deleteRecursively()
                }
            }
        }
    }

    private data class ManifestSummary(
        val generation: String,
        val catalogSha256: String,
        val gzipSha256: String,
        val evidenceSha256: String,
        val evidenceFile: String,
        val entries: Int,
        val publishedAtMs: Long? = null,
    )

    fun consumePendingUpdateNotice(): CatalogUpdateNotice? =
        synchronized(pendingNoticeLock) {
            val generation = prefs.getString(KEY_PENDING_NOTICE_GENERATION, null)?.takeIf { it.isNotBlank() } ?: return null
            val notice =
                CatalogUpdateNotice(
                    generation = generation,
                    addedVideos = prefs.getInt(KEY_PENDING_NOTICE_ADDED_VIDEOS, 0),
                    totalVideos = prefs.getInt(KEY_PENDING_NOTICE_TOTAL_VIDEOS, 0),
                    totalHours = prefs.getInt(KEY_PENDING_NOTICE_TOTAL_HOURS, 0),
                )
            prefs.edit().also { clearPendingNoticeKeys(it) }.apply()
            notice
        }

    fun clearPendingUpdateNotice() {
        synchronized(pendingNoticeLock) {
            prefs.edit().also { clearPendingNoticeKeys(it) }.apply()
        }
    }

    private fun writePendingNotice(
        editor: SharedPreferences.Editor,
        notice: CatalogUpdateNotice,
    ) {
        editor
            .putString(KEY_PENDING_NOTICE_GENERATION, notice.generation)
            .putInt(KEY_PENDING_NOTICE_ADDED_VIDEOS, notice.addedVideos)
            .putInt(KEY_PENDING_NOTICE_TOTAL_VIDEOS, notice.totalVideos)
            .putInt(KEY_PENDING_NOTICE_TOTAL_HOURS, notice.totalHours)
    }

    private fun clearPendingNoticeKeys(editor: SharedPreferences.Editor) {
        editor
            .remove(KEY_PENDING_NOTICE_GENERATION)
            .remove(KEY_PENDING_NOTICE_ADDED_VIDEOS)
            .remove(KEY_PENDING_NOTICE_TOTAL_VIDEOS)
            .remove(KEY_PENDING_NOTICE_TOTAL_HOURS)
    }

    private fun loadPreviousVideoIds(targetDir: File): Set<String> {
        val localCatalog =
            File(targetDir, "current.json").takeIf { it.exists() }?.let { currentFile ->
                runCatching {
                    val manifestBytes = currentFile.readBytes()
                    parseAndValidateManifest(manifestBytes)
                    YouTubeCatalog.readGeneration(manifestBytes) { path -> File(targetDir, path).readBytes() }
                }.getOrNull()
            }
        val previousCatalog = localCatalog ?: runCatching { bundledCatalogProvider() }.getOrNull()
        return previousCatalog?.sources?.mapTo(HashSet()) { it.sourceId }.orEmpty()
    }

    private fun writeStagingDirectory(
        stagedDir: File,
        manifest: ManifestSummary,
        manifestBytes: ByteArray,
        catalogBytes: ByteArray,
        gzipBytes: ByteArray,
        evidenceBytes: ByteArray,
    ) {
        if (stagedDir.exists()) {
            check(stagedDir.deleteRecursively()) { "Could not clear catalog staging directory" }
        }
        check(stagedDir.mkdirs()) { "Could not create catalog staging directory" }

        fun writeFile(
            relativePath: String,
            bytes: ByteArray,
        ) {
            val file = File(stagedDir, relativePath)
            file.parentFile?.mkdirs()
            file.writeBytes(bytes)
        }

        val genPrefix = "generations/${manifest.generation}"
        writeFile("$genPrefix/catalog.json", catalogBytes)
        writeFile("$genPrefix/catalog.gzip", gzipBytes)
        writeFile(manifest.evidenceFile, evidenceBytes)

        val tempManifest = File(stagedDir, "current.tmp")
        tempManifest.writeBytes(manifestBytes)
        val stagedManifest = File(stagedDir, "current.json")
        check(tempManifest.renameTo(stagedManifest)) { "Could not finalize staged current.json" }
    }

    private fun promoteAtomicallyLocked(
        stagedDir: File,
        targetDir: File,
        backupDir: File,
    ) {
        // A previous restore may have failed. Never overwrite its only good snapshot.
        check(!backupDir.exists()) { "Catalog backup recovery is still pending" }
        if (targetDir.exists()) {
            check(targetDir.renameTo(backupDir)) { "Could not move previous catalog to backup" }
            if (!stagedDir.renameTo(targetDir) || readValidLocalManifest(targetDir) == null) {
                if (targetDir.exists()) {
                    targetDir.deleteRecursively()
                }
                backupDir.renameTo(targetDir)
                throw IllegalStateException("Could not promote verified staged catalog into place")
            }
            backupDir.deleteRecursively()
        } else {
            check(stagedDir.renameTo(targetDir) && readValidLocalManifest(targetDir) != null) {
                if (targetDir.exists()) {
                    targetDir.deleteRecursively()
                }
                "Could not promote verified staged catalog into place"
            }
        }
    }

    companion object {
        private const val TAG = "RemoteCatalogUpdater"
        const val DEFAULT_CATALOG_BASE_URL =
            "https://raw.githubusercontent.com/naveeneppalapally/AerialViews-Plus/main/app/src/main/assets/youtube_catalog/"
        const val DEFAULT_MIN_SYNC_INTERVAL_MS = 6 * 60 * 60_000L
        const val DEFAULT_FOREGROUND_SYNC_INTERVAL_MS = 5 * 60_000L
        const val MAX_MANIFEST_BYTES = 64 * 1024
        const val MAX_ARTIFACT_BYTES = 16 * 1024 * 1024
        const val MAX_CATALOG_ENTRIES = 10_000

        private const val CATALOG_DIR_NAME = "youtube_catalog"
        private const val STAGING_DIR_NAME = "youtube_catalog.staged"
        private const val BACKUP_DIR_NAME = "youtube_catalog.backup"
        private const val PREFS_NAME = "youtube_catalog_sync"
        private const val KEY_LAST_ATTEMPT_MS = "last_attempt_at_ms"
        private const val KEY_LAST_SUCCESS_MS = "last_success_at_ms"
        private const val KEY_LAST_GENERATION = "last_generation"
        private const val KEY_MANIFEST_ETAG = "manifest_etag"
        private const val KEY_MANIFEST_LAST_MODIFIED = "manifest_last_modified"
        private const val KEY_SUPERSEDED_GENERATIONS = "superseded_generations"
        private const val KEY_PENDING_NOTICE_GENERATION = "pending_notice_generation"
        private const val KEY_PENDING_NOTICE_ADDED_VIDEOS = "pending_notice_added_videos"
        private const val KEY_PENDING_NOTICE_TOTAL_VIDEOS = "pending_notice_total_videos"
        private const val KEY_PENDING_NOTICE_TOTAL_HOURS = "pending_notice_total_hours"
        private val SHA256_REGEX = Regex("[a-f0-9]{64}")
        internal val CATALOG_FILE_LOCK = Any()
        private val _catalogUpdateNotices = MutableSharedFlow<CatalogUpdateNotice>(extraBufferCapacity = 4)
        val catalogUpdateNotices: SharedFlow<CatalogUpdateNotice> = _catalogUpdateNotices.asSharedFlow()

        @Volatile
        private var instance: RemoteCatalogUpdater? = null

        private val defaultHttpClient: OkHttpClient by lazy {
            OkHttpClient
                .Builder()
                .connectTimeout(15, TimeUnit.SECONDS)
                .readTimeout(30, TimeUnit.SECONDS)
                .callTimeout(45, TimeUnit.SECONDS)
                .build()
        }

        private fun parseAndValidateManifest(manifestBytes: ByteArray): ManifestSummary {
            val root = Json.parseToJsonElement(manifestBytes.toString(Charsets.UTF_8)).jsonObject
            val generation = requireString(root, "generation")
            val catalogSha256 = requireString(root, "catalog_sha256")
            val gzipSha256 = requireString(root, "gzip_sha256")
            val evidenceSha256 = requireString(root, "evidence_sha256")
            val evidenceFile = requireString(root, "evidence_file")
            val entries = requireInt(root, "entries")
            val publishedAtMs = optionalPositiveLong(root, "published_at_ms")

            require(generation.matches(SHA256_REGEX)) { "Invalid generation hash" }
            require(catalogSha256 == generation) { "catalog_sha256 must match generation" }
            require(gzipSha256.matches(SHA256_REGEX)) { "Invalid gzip_sha256" }
            require(evidenceSha256.matches(SHA256_REGEX)) { "Invalid evidence_sha256" }
            require(evidenceFile == "evidence/$evidenceSha256.json") { "Invalid evidence_file path" }
            if (entries == 0) throw EmptyCatalog()
            require(entries in 1..MAX_CATALOG_ENTRIES) { "Entries out of bounds: $entries" }

            return ManifestSummary(
                generation = generation,
                catalogSha256 = catalogSha256,
                gzipSha256 = gzipSha256,
                evidenceSha256 = evidenceSha256,
                evidenceFile = evidenceFile,
                entries = entries,
                publishedAtMs = publishedAtMs,
            )
        }

        private fun requireString(
            obj: JsonObject,
            key: String,
        ): String {
            val primitive = obj[key]?.jsonPrimitive ?: throw IllegalArgumentException("Missing $key")
            require(primitive.isString) { "Expected string for $key" }
            return primitive.content
        }

        private fun requireInt(
            obj: JsonObject,
            key: String,
        ): Int {
            val primitive = obj[key]?.jsonPrimitive ?: throw IllegalArgumentException("Missing $key")
            require(!primitive.isString) { "Expected integer for $key" }
            val value = primitive.content.toLongOrNull() ?: throw IllegalArgumentException("Expected integer for $key")
            require(value in Int.MIN_VALUE..Int.MAX_VALUE) { "Integer out of range for $key" }
            return value.toInt()
        }

        private fun optionalPositiveLong(
            obj: JsonObject,
            key: String,
        ): Long? {
            val primitive = obj[key]?.jsonPrimitive ?: return null
            if (primitive.isString) return null
            return primitive.content.toLongOrNull()?.takeIf { it > 0L }
        }

        private fun readValidLocalManifest(targetDir: File): ManifestSummary? {
            val currentFile = File(targetDir, "current.json")
            if (!currentFile.exists()) return null
            return runCatching {
                val manifestBytes = currentFile.readBytes()
                val summary = parseAndValidateManifest(manifestBytes)
                YouTubeCatalog.readGeneration(manifestBytes) { path ->
                    File(targetDir, path).readBytes()
                }
                summary
            }.getOrNull()
        }

        internal fun recoverInterruptedBackup(filesDir: File) {
            synchronized(CATALOG_FILE_LOCK) {
                recoverInterruptedBackupLocked(filesDir)
            }
        }

        internal fun recoverInterruptedBackupLocked(
            filesDir: File,
            restore: (File, File) -> Boolean = File::renameTo,
        ) {
            val targetDir = File(filesDir, CATALOG_DIR_NAME)
            val stagedDir = File(filesDir, STAGING_DIR_NAME)
            val backupDir = File(filesDir, BACKUP_DIR_NAME)

            if (!targetDir.exists() && stagedDir.exists() && readValidLocalManifest(stagedDir) != null) {
                stagedDir.renameTo(targetDir)
            }
            if (backupDir.exists()) {
                when {
                    readValidLocalManifest(targetDir) != null -> {
                        backupDir.deleteRecursively()
                    }

                    readValidLocalManifest(backupDir) != null -> {
                        // If either operation fails, leave the backup for the next recovery attempt.
                        if ((!targetDir.exists() || targetDir.deleteRecursively()) && !restore(backupDir, targetDir)) {
                            Timber.tag(TAG).w("Failed to restore interrupted catalog backup")
                        }
                    }

                    else -> {
                        backupDir.deleteRecursively()
                    }
                }
            }
            if (stagedDir.exists()) {
                stagedDir.deleteRecursively()
            }
        }

        fun get(context: Context): RemoteCatalogUpdater {
            val appContext = context.applicationContext
            reconcileBundledCatalogUpgrade(appContext)
            return instance ?: synchronized(this) {
                instance ?: RemoteCatalogUpdater(
                    filesDir = appContext.filesDir,
                    prefs = appContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE),
                    baseUrlProvider = { YouTubeVideoPrefs.catalogUrl },
                    fetcher = ::httpFetch,
                    bundledManifestProvider = {
                        runCatching {
                            appContext.assets.open("youtube_catalog/current.json").use { it.readBytes() }
                        }.getOrNull()
                    },
                    bundledCatalogProvider = {
                        runCatching {
                            val manifestBytes = appContext.assets.open("youtube_catalog/current.json").use { it.readBytes() }
                            YouTubeCatalog.readGeneration(manifestBytes) { path ->
                                appContext.assets.open("youtube_catalog/$path").use { it.readBytes() }
                            }
                        }.getOrNull()
                    },
                ).also { instance = it }
            }
        }

        /**
         * When a newer APK is installed over a previously downloaded remote catalog, prefer the
         * newly bundled catalog and remember the older generation so remote sync does not roll back
         * before the remote repository catches up.
         */
        internal fun reconcileBundledCatalogUpgrade(context: Context) {
            synchronized(CATALOG_FILE_LOCK) {
                val catalogDir = File(context.filesDir, CATALOG_DIR_NAME)
                val installedManifest = File(catalogDir, "current.json")
                if (!installedManifest.exists()) return
                val apkUpdatedAt =
                    runCatching {
                        context.packageManager.getPackageInfoCompat(context.packageName).lastUpdateTime
                    }.getOrDefault(0L)

                val installedObj =
                    runCatching {
                        Json.parseToJsonElement(installedManifest.readText()).jsonObject
                    }.getOrNull() ?: return
                val installedGen = installedObj["generation"]?.jsonPrimitive?.content
                val installedPublishedAtMs =
                    installedObj["published_at_ms"]
                        ?.jsonPrimitive
                        ?.takeUnless { it.isString }
                        ?.content
                        ?.toLongOrNull()

                val bundledObj =
                    runCatching {
                        context.assets.open("youtube_catalog/current.json").use { input ->
                            Json.parseToJsonElement(input.readBytes().toString(Charsets.UTF_8)).jsonObject
                        }
                    }.getOrNull() ?: return
                val bundledGen = bundledObj["generation"]?.jsonPrimitive?.content
                val bundledPublishedAtMs =
                    bundledObj["published_at_ms"]
                        ?.jsonPrimitive
                        ?.takeUnless { it.isString }
                        ?.content
                        ?.toLongOrNull()
                if (bundledGen.isNullOrBlank() || installedGen == bundledGen) return

                val apkIsNewer = apkUpdatedAt > 0L && installedManifest.lastModified() < apkUpdatedAt
                val bundledIsNewer =
                    installedPublishedAtMs != null &&
                        bundledPublishedAtMs != null &&
                        bundledPublishedAtMs > installedPublishedAtMs
                if (!apkIsNewer && !bundledIsNewer) return

                val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                val updatedSuperseded =
                    buildSet {
                        addAll(prefs.getStringSet(KEY_SUPERSEDED_GENERATIONS, emptySet()).orEmpty())
                        if (!installedGen.isNullOrBlank()) add(installedGen)
                    }
                prefs
                    .edit()
                    .putStringSet(KEY_SUPERSEDED_GENERATIONS, updatedSuperseded)
                    .remove(KEY_MANIFEST_ETAG)
                    .remove(KEY_MANIFEST_LAST_MODIFIED)
                    .commit()
                catalogDir.deleteRecursively()
            }
        }

        internal fun normalizeHttpsBaseUrl(raw: String): String? {
            val trimmed = raw.trim()
            if (trimmed.isEmpty()) return null
            val uri = runCatching { URI(trimmed) }.getOrNull() ?: return null
            if (!uri.scheme.equals("https", ignoreCase = true)) return null
            if (uri.host.isNullOrBlank() || uri.userInfo != null) return null
            return if (trimmed.endsWith("/")) trimmed else "$trimmed/"
        }

        private fun httpFetch(
            url: String,
            headers: Map<String, String>,
            maxBytes: Int,
        ): CatalogFetchResponse {
            val requestBuilder =
                Request
                    .Builder()
                    .url(url)
                    .header("Accept", "application/json, application/gzip, */*")
            headers.forEach { (name, value) -> requestBuilder.header(name, value) }

            defaultHttpClient.newCall(requestBuilder.build()).execute().use { response ->
                require(response.request.url.isHttps) { "Non-HTTPS redirect rejected" }
                if (response.code == 304 || response.code != 200) {
                    return CatalogFetchResponse(
                        code = response.code,
                        etag = response.header("ETag"),
                        lastModified = response.header("Last-Modified"),
                    )
                }
                val body = response.body
                val contentLength = body.contentLength()
                require(contentLength <= maxBytes) { "Response exceeds size limit ($contentLength > $maxBytes)" }

                val buffer = ByteArrayOutputStream()
                val chunk = ByteArray(8192)
                var total = 0
                body.byteStream().use { input ->
                    while (true) {
                        val read = input.read(chunk)
                        if (read == -1) break
                        total += read
                        require(total <= maxBytes) { "Stream exceeds size limit ($total > $maxBytes)" }
                        buffer.write(chunk, 0, read)
                    }
                }
                return CatalogFetchResponse(
                    code = response.code,
                    bytes = buffer.toByteArray(),
                    etag = response.header("ETag"),
                    lastModified = response.header("Last-Modified"),
                )
            }
        }
    }
}
