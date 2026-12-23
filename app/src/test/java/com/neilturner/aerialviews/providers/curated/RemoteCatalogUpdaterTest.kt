package com.neilturner.aerialviews.providers.curated

import android.content.SharedPreferences
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.file.Files
import java.util.zip.GZIPOutputStream

class RemoteCatalogUpdaterTest {
    private data class RemoteBundle(
        val generation: String,
        val manifestBytes: ByteArray,
        val catalogBytes: ByteArray,
        val gzipBytes: ByteArray,
        val evidenceBytes: ByteArray,
        val evidenceFile: String,
    ) {
        fun writeTo(dir: File) {
            val generationDir = File(dir, "generations/$generation")
            generationDir.mkdirs()
            File(dir, "evidence").mkdirs()
            File(dir, "current.json").writeBytes(manifestBytes)
            File(generationDir, "catalog.json").writeBytes(catalogBytes)
            File(generationDir, "catalog.gzip").writeBytes(gzipBytes)
            File(dir, evidenceFile).writeBytes(evidenceBytes)
        }

        fun asUrlMap(baseUrl: String): MutableMap<String, CatalogFetchResponse> =
            mutableMapOf(
                "${baseUrl}current.json" to
                    CatalogFetchResponse(200, manifestBytes, etag = "\"$generation\"", lastModified = "Mon, 30 Nov 2026 00:00:00 GMT"),
                "${baseUrl}generations/$generation/catalog.json" to CatalogFetchResponse(200, catalogBytes),
                "${baseUrl}generations/$generation/catalog.gzip" to CatalogFetchResponse(200, gzipBytes),
                "${baseUrl}$evidenceFile" to CatalogFetchResponse(200, evidenceBytes),
            )
    }

    private fun gzip(bytes: ByteArray): ByteArray =
        ByteArrayOutputStream()
            .apply {
                GZIPOutputStream(this).use { it.write(bytes) }
            }.toByteArray()

    private fun createBundle(
        videoId: String,
        title: String,
        startMs: Long = 10_000L,
        endMs: Long = 250_000L,
    ): RemoteBundle {
        val row =
            buildJsonObject {
                put("videoId", videoId)
                put("title", title)
                put("theme", "NATURE")
                put("startMs", startMs)
                put("endMs", endMs)
            }
        val catalogBytes = JsonArray(listOf(row)).toString().toByteArray()
        val gzipBytes = gzip(catalogBytes)
        val generation = ApprovedCatalog.sha256(catalogBytes)
        val segId = YouTubeCatalog.segmentId(videoId, startMs, endMs)
        val proof =
            buildJsonObject {
                put("status", "REVIEWED_SEGMENT")
                put("videoId", videoId)
                put("startMs", startMs)
                put("endMs", endMs)
                put("themes", JsonArray(listOf(JsonPrimitive("NATURE"))))
                put("review_method", "local_audit+ffmpeg_window_check")
                put(
                    "checks",
                    buildJsonObject {
                        put("freeze_clean", true)
                        put("montage_clean", true)
                    },
                )
            }
        val evidenceBytes =
            buildJsonObject {
                put("segments", buildJsonObject { put(segId, proof) })
                put("revocations", buildJsonArray { })
            }.toString().toByteArray()
        val evidenceHash = ApprovedCatalog.sha256(evidenceBytes)
        val evidenceFile = "evidence/$evidenceHash.json"
        val manifestBytes =
            buildJsonObject {
                put("generation", generation)
                put("catalog_sha256", generation)
                put("gzip_sha256", ApprovedCatalog.sha256(gzipBytes))
                put("evidence_sha256", evidenceHash)
                put("evidence_file", evidenceFile)
                put("entries", 1)
            }.toString().toByteArray()
        return RemoteBundle(generation, manifestBytes, catalogBytes, gzipBytes, evidenceBytes, evidenceFile)
    }

    @Test
    fun `atomic remote catalog installs valid generation, caches ETag, and respects rate limit`() =
        runTest {
            val filesDir = Files.createTempDirectory("remote_catalog_test").toFile()
            try {
                val baseUrl = "https://example.invalid/catalog/"
                val bundle1 = createBundle("EColTNIbOko", "Forest V1")
                val responses = bundle1.asUrlMap(baseUrl)
                val fetchedUrls = mutableListOf<String>()
                var now = 1_000_000L
                val prefs = LocalTestSharedPreferences()

                val updater =
                    RemoteCatalogUpdater(
                        filesDir = filesDir,
                        prefs = prefs,
                        baseUrlProvider = { baseUrl },
                        fetcher = { url, headers, _ ->
                            fetchedUrls += url
                            if (url == "${baseUrl}current.json" && headers["If-None-Match"] == "\"${bundle1.generation}\"") {
                                CatalogFetchResponse(304)
                            } else {
                                responses[url] ?: CatalogFetchResponse(404)
                            }
                        },
                        clockMs = { now },
                        minSyncIntervalMs = 60_000L,
                    )

                // First sync installs generation atomically.
                val first = updater.sync(force = false)
                assertEquals(CatalogSyncResult.Updated(bundle1.generation, 1, addedVideos = 1, totalVideos = 1, totalHours = 0), first)
                val installedDir = File(filesDir, "youtube_catalog")
                assertTrue(File(installedDir, "current.json").exists())
                assertFalse(File(filesDir, "youtube_catalog.staged").exists())
                assertFalse(File(filesDir, "youtube_catalog.backup").exists())
                val loaded =
                    YouTubeCatalog.readGeneration(File(installedDir, "current.json").readBytes()) {
                        File(installedDir, it).readBytes()
                    }
                assertEquals("Forest V1", loaded.sources.single().title)

                // Subsequent non-forced sync within interval is rate-limited without network calls.
                val beforeCount = fetchedUrls.size
                now += 10_000L
                assertEquals(CatalogSyncResult.SkippedRateLimited, updater.sync(force = false))
                assertEquals(beforeCount, fetchedUrls.size)

                // Forced sync sends If-None-Match and handles 304 cleanly.
                val forced = updater.sync(force = true)
                assertEquals(CatalogSyncResult.UpToDate, forced)
                assertEquals(beforeCount + 1, fetchedUrls.size)
            } finally {
                filesDir.deleteRecursively()
            }
        }

    @Test
    fun `failed validation or network error keeps previous working snapshot intact`() =
        runTest {
            val filesDir = Files.createTempDirectory("remote_catalog_rollback_test").toFile()
            try {
                val baseUrl = "https://example.invalid/catalog/"
                val goodBundle = createBundle("EColTNIbOko", "Good Snapshot")
                val reports = mutableListOf<Pair<CatalogFailure, CatalogFallback>>()
                var activeResponses = goodBundle.asUrlMap(baseUrl)
                var now = 1_000_000L
                val prefs = LocalTestSharedPreferences()

                val updater =
                    RemoteCatalogUpdater(
                        filesDir = filesDir,
                        prefs = prefs,
                        baseUrlProvider = { baseUrl },
                        fetcher = { url, _, _ -> activeResponses[url] ?: CatalogFetchResponse(500) },
                        reportFailure = { reason, retained -> reports += reason to retained },
                        clockMs = { now },
                    )

                assertTrue(updater.sync(force = true) is CatalogSyncResult.Updated)

                // Case 1: Bad gzip SHA-256 / corrupt gzip bytes -> rejected, previous snapshot preserved.
                val v2 = createBundle("hIwyUDzpYfo", "Bad Gzip")
                activeResponses =
                    v2.asUrlMap(baseUrl).apply {
                        put("${baseUrl}generations/${v2.generation}/catalog.gzip", CatalogFetchResponse(200, byteArrayOf(1, 2, 3)))
                    }
                val badGzipResult = updater.sync(force = true)
                assertTrue(badGzipResult is CatalogSyncResult.Failed)

                // Case 2: Sub-180s invalid segment bounds -> rejected, previous snapshot preserved.
                val shortBundle = createBundle("hIwyUDzpYfo", "Too Short", startMs = 0L, endMs = 120_000L)
                activeResponses = shortBundle.asUrlMap(baseUrl)
                val shortResult = updater.sync(force = true)
                assertTrue(shortResult is CatalogSyncResult.Failed)

                // Case 3: HTTP 500 fetching evidence -> rejected, previous snapshot preserved.
                val missingEvidence = createBundle("hIwyUDzpYfo", "Missing Evidence")
                activeResponses =
                    missingEvidence.asUrlMap(baseUrl).apply {
                        remove("${baseUrl}${missingEvidence.evidenceFile}")
                    }
                val httpErrResult = updater.sync(force = true)
                assertTrue(httpErrResult is CatalogSyncResult.Failed)
                assertEquals(3, reports.size)
                assertEquals(CatalogSyncResult.SkippedRateLimited, updater.syncIfDue())
                assertEquals(3, reports.size)

                assertEquals(listOf(CatalogFailure.CHECKSUM, CatalogFailure.VALIDATION, CatalogFailure.FETCH), reports.map { it.first })
                assertTrue(reports.all { it.second == CatalogFallback.LAST_KNOWN_GOOD_RETAINED })

                // Previous working snapshot must still be intact and readable!
                val installedDir = File(filesDir, "youtube_catalog")
                val surviving =
                    YouTubeCatalog.readGeneration(File(installedDir, "current.json").readBytes()) {
                        File(installedDir, it).readBytes()
                    }
                assertEquals("Good Snapshot", surviving.sources.single().title)
                assertFalse(File(filesDir, "youtube_catalog.staged").exists())
                assertFalse(File(filesDir, "youtube_catalog.backup").exists())
            } finally {
                filesDir.deleteRecursively()
            }
        }

    @Test
    fun `non-https or credentialed catalog URL is rejected without touching snapshot`() =
        runTest {
            val filesDir = Files.createTempDirectory("remote_catalog_url_test").toFile()
            try {
                val prefs = LocalTestSharedPreferences()
                var configuredUrl = "http://insecure.example.invalid/catalog/"
                val updater =
                    RemoteCatalogUpdater(
                        filesDir = filesDir,
                        prefs = prefs,
                        baseUrlProvider = { configuredUrl },
                        fetcher = { _, _, _ -> error("Fetcher should not be called for invalid URL") },
                    )

                assertTrue(updater.sync(force = true) is CatalogSyncResult.Failed)

                configuredUrl = "https://user:pass@example.invalid/catalog/"
                assertTrue(updater.sync(force = true) is CatalogSyncResult.Failed)
            } finally {
                filesDir.deleteRecursively()
            }
        }

    private fun createMultiEntryBundle(
        videos: List<Pair<String, String>>,
        publishedAtMs: Long? = null,
    ): RemoteBundle {
        val rows =
            videos.map { (videoId, title) ->
                buildJsonObject {
                    put("videoId", videoId)
                    put("title", title)
                    put("theme", "NATURE")
                    put("startMs", 10_000L)
                    put("endMs", 250_000L)
                }
            }
        val catalogBytes = JsonArray(rows).toString().toByteArray()
        val gzipBytes = gzip(catalogBytes)
        val generation = ApprovedCatalog.sha256(catalogBytes)
        val segmentsObj =
            buildJsonObject {
                videos.forEach { (videoId, _) ->
                    val segId = YouTubeCatalog.segmentId(videoId, 10_000L, 250_000L)
                    put(
                        segId,
                        buildJsonObject {
                            put("status", "REVIEWED_SEGMENT")
                            put("videoId", videoId)
                            put("startMs", 10_000L)
                            put("endMs", 250_000L)
                            put("themes", JsonArray(listOf(JsonPrimitive("NATURE"))))
                            put("review_method", "local_audit+ffmpeg_window_check")
                            put(
                                "checks",
                                buildJsonObject {
                                    put("freeze_clean", true)
                                    put("montage_clean", true)
                                },
                            )
                        },
                    )
                }
            }
        val evidenceBytes =
            buildJsonObject {
                put("segments", segmentsObj)
                put("revocations", buildJsonArray { })
            }.toString().toByteArray()
        val evidenceHash = ApprovedCatalog.sha256(evidenceBytes)
        val evidenceFile = "evidence/$evidenceHash.json"
        val manifestBytes =
            buildJsonObject {
                put("generation", generation)
                put("catalog_sha256", generation)
                put("gzip_sha256", ApprovedCatalog.sha256(gzipBytes))
                put("evidence_sha256", evidenceHash)
                put("evidence_file", evidenceFile)
                put("entries", videos.size)
                if (publishedAtMs != null) {
                    put("published_at_ms", publishedAtMs)
                }
            }.toString().toByteArray()
        return RemoteBundle(generation, manifestBytes, catalogBytes, gzipBytes, evidenceBytes, evidenceFile)
    }

    @Test
    fun `sync skips older published remote catalog when bundled APK is newer and accepts newer pruned catalog`() =
        runTest {
            val filesDir = Files.createTempDirectory("catalog_bundled_guard_test").toFile()
            val prefs = LocalTestSharedPreferences()
            val olderRemote = createMultiEntryBundle(listOf("AAAAAAAAAAA" to "Old 1"), publishedAtMs = 1_000L)
            val bundled =
                createMultiEntryBundle(
                    listOf("AAAAAAAAAAA" to "New 1", "BBBBBBBBBBB" to "New 2", "DDDDDDDDDDD" to "New 3"),
                    publishedAtMs = 2_000L,
                )
            val prunedNewerRemote =
                createMultiEntryBundle(
                    listOf("AAAAAAAAAAA" to "New 1", "CCCCCCCCCCC" to "Verified Replacement"),
                    publishedAtMs = 3_000L,
                )
            val baseUrl = "https://example.invalid/catalog/"
            var activeMap = olderRemote.asUrlMap(baseUrl)
            var stale = 0

            try {
                val updater =
                    RemoteCatalogUpdater(
                        filesDir = filesDir,
                        prefs = prefs,
                        baseUrlProvider = { baseUrl },
                        fetcher = { url, _, _ -> activeMap[url] ?: CatalogFetchResponse(404) },
                        clockMs = { 30L * 86_400_000 + 2_000L },
                        reportStale = { stale++ },
                        minSyncIntervalMs = 0L,
                        bundledManifestProvider = { bundled.manifestBytes },
                    )

                assertEquals(CatalogSyncResult.UpToDate, updater.sync(force = true))
                assertFalse(File(filesDir, "youtube_catalog/current.json").exists())

                assertEquals(1, stale)
                activeMap = prunedNewerRemote.asUrlMap(baseUrl)
                assertEquals(
                    CatalogSyncResult.Updated(
                        generation = prunedNewerRemote.generation,
                        entries = 2,
                        addedVideos = 2,
                        totalVideos = 2,
                        totalHours = 0,
                    ),
                    updater.sync(force = true),
                )
                assertTrue(File(filesDir, "youtube_catalog/current.json").exists())
                assertEquals(1, stale, "promoting a fresh snapshot must clear the stale condition")
            } finally {
                filesDir.deleteRecursively()
            }
        }

    @Test
    fun `sync skips superseded older generation without overwriting bundled catalog`() =
        runTest {
            val filesDir = Files.createTempDirectory("catalog_superseded_test").toFile()
            val prefs = LocalTestSharedPreferences()
            val olderBundle = createBundle("AAAAAAAAAAA", "Older Remote")
            val newerBundle = createBundle("BBBBBBBBBBB", "Newer Remote")
            prefs.edit().putStringSet("superseded_generations", setOf(olderBundle.generation)).commit()
            val baseUrl = "https://example.invalid/catalog/"
            var activeMap = olderBundle.asUrlMap(baseUrl)

            try {
                val updater =
                    RemoteCatalogUpdater(
                        filesDir = filesDir,
                        prefs = prefs,
                        baseUrlProvider = { baseUrl },
                        fetcher = { url, _, _ -> activeMap[url] ?: CatalogFetchResponse(404) },
                        clockMs = { 10_000L },
                        minSyncIntervalMs = 0L,
                    )

                assertEquals(CatalogSyncResult.UpToDate, updater.sync(force = true))
                assertFalse(File(filesDir, "youtube_catalog/current.json").exists())

                activeMap = newerBundle.asUrlMap(baseUrl)
                val result = updater.sync(force = true)
                assertEquals(CatalogSyncResult.Updated(newerBundle.generation, 1, addedVideos = 1, totalVideos = 1, totalHours = 0), result)
                assertTrue(File(filesDir, "youtube_catalog/current.json").exists())
            } finally {
                filesDir.deleteRecursively()
            }
        }

    @Test
    fun `tracks added video count across snapshots, consumes pending notice once, and enforces foreground cooldown`() =
        runTest {
            val filesDir = Files.createTempDirectory("remote_catalog_notice_test").toFile()
            try {
                val baseUrl = "https://example.invalid/catalog/"
                val prefs = LocalTestSharedPreferences()
                var now = 1_000_000L

                val v1 = createMultiEntryBundle(listOf("vidAAAAAAAA" to "Clip A"))
                val v2 =
                    createMultiEntryBundle(listOf("vidAAAAAAAA" to "Clip A Clean", "vidBBBBBBBB" to "Clip B", "vidCCCCCCCC" to "Clip C"))
                val v3 =
                    createMultiEntryBundle(
                        listOf(
                            "vidAAAAAAAA" to "Clip A Clean",
                            "vidBBBBBBBB" to "Clip B POI",
                            "vidCCCCCCCC" to "Clip C",
                        ),
                    )

                var activeMap = v1.asUrlMap(baseUrl)
                val updater =
                    RemoteCatalogUpdater(
                        filesDir = filesDir,
                        prefs = prefs,
                        baseUrlProvider = { baseUrl },
                        fetcher = { url, _, _ -> activeMap[url] ?: CatalogFetchResponse(404) },
                        clockMs = { now },
                        minSyncIntervalMs = 6 * 3_600_000L,
                    )

                // Background sync installs v1 with emitUpdateNotice=true and queues a pending notice.
                assertTrue(updater.sync(force = false, emitUpdateNotice = true) is CatalogSyncResult.Updated)
                val firstNotice = updater.consumePendingUpdateNotice()
                assertEquals(CatalogUpdateNotice(v1.generation, addedVideos = 1, totalVideos = 1, totalHours = 0), firstNotice)
                assertEquals(null, updater.consumePendingUpdateNotice())

                // Immediate syncIfDue within cooldown skips without network work.
                now += 60_000L
                activeMap = v2.asUrlMap(baseUrl)
                assertEquals(CatalogSyncResult.SkippedRateLimited, updater.syncIfDue(minIntervalMs = 300_000L))

                // Once foreground cooldown elapses, syncIfDue discovers 2 newly added videos out of 3 total.
                now += 300_000L
                val second = updater.syncIfDue(minIntervalMs = 300_000L) as CatalogSyncResult.Updated
                assertEquals(2, second.addedVideos)
                assertEquals(3, second.totalVideos)
                val secondNotice = updater.consumePendingUpdateNotice()
                assertEquals(2, secondNotice?.addedVideos)
                assertEquals(3, secondNotice?.totalVideos)

                // Manual refresh (emitUpdateNotice=false) on metadata-only change reports 0 addedVideos and clears pending notice.
                activeMap = v3.asUrlMap(baseUrl)
                val third = updater.sync(force = true, emitUpdateNotice = false) as CatalogSyncResult.Updated
                assertEquals(0, third.addedVideos)
                assertEquals(3, third.totalVideos)
                assertEquals(null, updater.consumePendingUpdateNotice())
            } finally {
                filesDir.deleteRecursively()
            }
        }

    @Test
    fun `interrupted atomic promotion recovers valid backup catalog instead of losing local state`() =
        runTest {
            val filesDir = Files.createTempDirectory("catalog-backup-recovery").toFile()
            try {
                val baseUrl = "https://example.com/catalog/"
                val bundle = createBundle("recover1234", "Recovered Norway Aerial")
                val backupDir = File(filesDir, "youtube_catalog.backup")
                bundle.writeTo(backupDir)

                val stagedDir = File(filesDir, "youtube_catalog.staged")
                stagedDir.mkdirs()
                File(stagedDir, "partial.tmp").writeText("incomplete")

                val updater =
                    RemoteCatalogUpdater(
                        filesDir = filesDir,
                        prefs = LocalTestSharedPreferences(),
                        baseUrlProvider = { baseUrl },
                        fetcher = { url, _, _ ->
                            val map = bundle.asUrlMap(baseUrl)
                            if (url == "${baseUrl}current.json") {
                                CatalogFetchResponse(304)
                            } else {
                                map[url] ?: CatalogFetchResponse(404)
                            }
                        },
                    )

                val result = updater.sync(force = true)
                assertEquals(CatalogSyncResult.UpToDate, result)
                assertTrue(File(filesDir, "youtube_catalog/current.json").isFile)
                assertFalse(backupDir.exists())
                assertFalse(stagedDir.exists())
            } finally {
                filesDir.deleteRecursively()
            }
        }

    @Test
    fun `concurrent reader recovery cannot delete active staging directory and sees valid catalog`() =
        runTest {
            val filesDir = Files.createTempDirectory("catalog-concurrent-stage").toFile()
            try {
                val baseUrl = "https://example.com/catalog/"
                val v1 = createBundle("EColTNIbOko", "Initial Working Catalog")
                val v2 = createBundle("5MtaQzFseho", "Updated Staged Catalog")
                var activeMap = v1.asUrlMap(baseUrl)

                val initialUpdater =
                    RemoteCatalogUpdater(
                        filesDir = filesDir,
                        prefs = LocalTestSharedPreferences(),
                        baseUrlProvider = { baseUrl },
                        fetcher = { url, _, _ -> activeMap[url] ?: CatalogFetchResponse(404) },
                    )
                assertTrue(initialUpdater.sync(force = true) is CatalogSyncResult.Updated)

                val stagingEntered = java.util.concurrent.CountDownLatch(1)
                val readerStarted = java.util.concurrent.CountDownLatch(1)
                var readerSawValidManifest = false
                var readerException: Throwable? = null
                val readerThread =
                    Thread {
                        stagingEntered.await(5, java.util.concurrent.TimeUnit.SECONDS)
                        readerStarted.countDown()
                        runCatching {
                            RemoteCatalogUpdater.recoverInterruptedBackup(filesDir)
                            val manifest = File(filesDir, "youtube_catalog/current.json").readBytes()
                            val parsed =
                                YouTubeCatalog.readGeneration(manifest) { path ->
                                    File(filesDir, "youtube_catalog/$path").readBytes()
                                }
                            readerSawValidManifest = parsed.segments.isNotEmpty()
                        }.onFailure { readerException = it }
                    }
                readerThread.start()

                activeMap = v2.asUrlMap(baseUrl)
                val concurrentUpdater =
                    RemoteCatalogUpdater(
                        filesDir = filesDir,
                        prefs = LocalTestSharedPreferences(),
                        baseUrlProvider = { baseUrl },
                        fetcher = { url, _, _ -> activeMap[url] ?: CatalogFetchResponse(404) },
                        beforeStagedValidateForTest = { stagedDir ->
                            stagingEntered.countDown()
                            readerStarted.await(5, java.util.concurrent.TimeUnit.SECONDS)
                            Thread.sleep(50L)
                            assertTrue(File(stagedDir, "current.json").isFile)
                        },
                    )
                val syncResult = concurrentUpdater.sync(force = true)
                readerThread.join(5_000L)

                assertEquals(null, readerException)
                assertTrue(readerSawValidManifest)
                assertTrue(syncResult is CatalogSyncResult.Updated)
                val finalBytes = File(filesDir, "youtube_catalog/current.json").readBytes()
                assertTrue(finalBytes.contentEquals(v2.manifestBytes))
            } finally {
                filesDir.deleteRecursively()
            }
        }

    @Test
    fun `corrupt staged replacement fails validation and preserves previous working catalog`() =
        runTest {
            val filesDir = Files.createTempDirectory("catalog-corrupt-stage").toFile()
            try {
                val baseUrl = "https://example.com/catalog/"
                val v1 = createBundle("EColTNIbOko", "Initial Valid Catalog")
                val v2 = createBundle("5MtaQzFseho", "Corrupt On Disk Target")
                var activeMap = v1.asUrlMap(baseUrl)
                val prefs = LocalTestSharedPreferences()

                val updater =
                    RemoteCatalogUpdater(
                        filesDir = filesDir,
                        prefs = prefs,
                        baseUrlProvider = { baseUrl },
                        fetcher = { url, _, _ -> activeMap[url] ?: CatalogFetchResponse(404) },
                        beforeStagedValidateForTest = { stagedDir ->
                            if (activeMap.values.any { it.bytes.contentEquals(v2.manifestBytes) }) {
                                File(stagedDir, "generations/${v2.generation}/catalog.json").writeText("{corrupted")
                            }
                        },
                    )
                assertTrue(updater.sync(force = true) is CatalogSyncResult.Updated)
                activeMap = v2.asUrlMap(baseUrl)
                val failed = updater.sync(force = true)
                assertTrue(failed is CatalogSyncResult.Failed)
                assertTrue(File(filesDir, "youtube_catalog/current.json").readBytes().contentEquals(v1.manifestBytes))
                assertFalse(File(filesDir, "youtube_catalog.staged").exists())
            } finally {
                filesDir.deleteRecursively()
            }
        }

    @Test
    fun `corrupt target with intact manifest recovers valid backup`() {
        val dir = Files.createTempDirectory("catalog-corrupt-target").toFile()
        try {
            val target = File(dir, "youtube_catalog")
            val backup = File(dir, "youtube_catalog.backup")
            val old = createBundle("recover1234", "Backup")
            val current = createBundle("staged12345", "Replacement")
            old.writeTo(backup)
            current.writeTo(target)
            File(target, current.evidenceFile).writeText("corrupt")

            RemoteCatalogUpdater.recoverInterruptedBackup(dir)

            assertTrue(File(target, "current.json").readBytes().contentEquals(old.manifestBytes))
            assertTrue(File(target, old.evidenceFile).readBytes().contentEquals(old.evidenceBytes))
            assertFalse(backup.exists())
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun `valid target wins over stale backup`() {
        val dir = Files.createTempDirectory("catalog-valid-target").toFile()
        try {
            val target = File(dir, "youtube_catalog")
            val backup = File(dir, "youtube_catalog.backup")
            val current = createBundle("staged12345", "Replacement")
            createBundle("recover1234", "Backup").writeTo(backup)
            current.writeTo(target)

            RemoteCatalogUpdater.recoverInterruptedBackup(dir)

            assertTrue(File(target, "current.json").readBytes().contentEquals(current.manifestBytes))
            assertFalse(backup.exists())
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun `failed restore leaves backup for next recovery attempt`() {
        val dir = Files.createTempDirectory("catalog-retry-restore").toFile()
        try {
            val target = File(dir, "youtube_catalog")
            val backup = File(dir, "youtube_catalog.backup")
            val old = createBundle("recover1234", "Backup")
            old.writeTo(backup)
            target.mkdirs()
            File(target, "current.json").writeText("bad")

            synchronized(RemoteCatalogUpdater.CATALOG_FILE_LOCK) {
                RemoteCatalogUpdater.recoverInterruptedBackupLocked(dir) { _, _ -> false }
            }
            assertFalse(target.exists())
            assertTrue(File(backup, "current.json").readBytes().contentEquals(old.manifestBytes))

            RemoteCatalogUpdater.recoverInterruptedBackup(dir)
            assertTrue(File(target, "current.json").readBytes().contentEquals(old.manifestBytes))
            assertFalse(backup.exists())
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun `interrupted promotion promotes valid complete stage before removing backup`() =
        runTest {
            val filesDir = Files.createTempDirectory("catalog-complete-stage-recovery").toFile()
            try {
                val backupBundle = createBundle("recover1234", "Backup V1")
                val stagedBundle = createBundle("staged12345", "Complete Staged V2")
                val backupDir = File(filesDir, "youtube_catalog.backup")
                backupBundle.writeTo(backupDir)

                val stagedDir = File(filesDir, "youtube_catalog.staged")
                stagedBundle.writeTo(stagedDir)

                RemoteCatalogUpdater.recoverInterruptedBackup(filesDir)
                assertTrue(File(filesDir, "youtube_catalog/current.json").readBytes().contentEquals(stagedBundle.manifestBytes))
                assertFalse(backupDir.exists())
                assertFalse(stagedDir.exists())
            } finally {
                filesDir.deleteRecursively()
            }
        }

    private class LocalTestSharedPreferences : SharedPreferences {
        private val data = mutableMapOf<String, Any?>()

        override fun getAll(): MutableMap<String, *> = data.toMutableMap()

        override fun getString(
            key: String?,
            defValue: String?,
        ): String? = data[key] as? String ?: defValue

        @Suppress("UNCHECKED_CAST")
        override fun getStringSet(
            key: String?,
            defValues: MutableSet<String>?,
        ): MutableSet<String>? = (data[key] as? Set<*>)?.filterIsInstance<String>()?.toMutableSet() ?: defValues

        override fun getInt(
            key: String?,
            defValue: Int,
        ): Int = data[key] as? Int ?: defValue

        override fun getLong(
            key: String?,
            defValue: Long,
        ): Long = data[key] as? Long ?: defValue

        override fun getFloat(
            key: String?,
            defValue: Float,
        ): Float = data[key] as? Float ?: defValue

        override fun getBoolean(
            key: String?,
            defValue: Boolean,
        ): Boolean = data[key] as? Boolean ?: defValue

        override fun contains(key: String?): Boolean = key != null && data.containsKey(key)

        override fun edit(): SharedPreferences.Editor =
            object : SharedPreferences.Editor {
                private val updates = mutableMapOf<String, Any?>()
                private val removals = mutableSetOf<String>()
                private var clear = false

                override fun putString(
                    key: String?,
                    value: String?,
                ) = apply { if (key != null) updates[key] = value }

                override fun putStringSet(
                    key: String?,
                    values: MutableSet<String>?,
                ) = apply { if (key != null) updates[key] = values?.toSet() }

                override fun putInt(
                    key: String?,
                    value: Int,
                ) = apply { if (key != null) updates[key] = value }

                override fun putLong(
                    key: String?,
                    value: Long,
                ) = apply { if (key != null) updates[key] = value }

                override fun putFloat(
                    key: String?,
                    value: Float,
                ) = apply { if (key != null) updates[key] = value }

                override fun putBoolean(
                    key: String?,
                    value: Boolean,
                ) = apply { if (key != null) updates[key] = value }

                override fun remove(key: String?) = apply { if (key != null) removals += key }

                override fun clear() = apply { clear = true }

                override fun commit(): Boolean {
                    apply()
                    return true
                }

                override fun apply() {
                    if (clear) data.clear()
                    removals.forEach { data.remove(it) }
                    data.putAll(updates)
                }
            }

        override fun registerOnSharedPreferenceChangeListener(listener: SharedPreferences.OnSharedPreferenceChangeListener?) {}

        override fun unregisterOnSharedPreferenceChangeListener(listener: SharedPreferences.OnSharedPreferenceChangeListener?) {}
    }
}
