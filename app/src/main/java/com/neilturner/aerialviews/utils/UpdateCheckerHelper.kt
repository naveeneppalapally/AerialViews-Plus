package com.neilturner.aerialviews.utils

import android.app.DownloadManager
import android.content.Context
import android.net.Uri
import android.os.Environment
import com.neilturner.aerialviews.BuildConfig
import com.neilturner.aerialviews.models.prefs.UpdatePrefs
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import timber.log.Timber
import java.net.HttpURLConnection
import java.net.URL

data class UpdateInfo(
    val tagName: String,
    val downloadUrl: String,
    val releaseNotes: String = "",
)

enum class UpdateDownloadStatus {
    NONE,
    RUNNING,
    SUCCESSFUL,
    FAILED,
}

data class UpdateDownloadSnapshot(
    val status: UpdateDownloadStatus,
    val percent: Int,
)

sealed interface UpdateCheckResult {
    data class Available(
        val updateInfo: UpdateInfo,
    ) : UpdateCheckResult

    data object UpToDate : UpdateCheckResult

    data object Failed : UpdateCheckResult
}

object UpdateCheckerHelper {
    private const val GITHUB_REPO = "naveeneppalapally/AerialViews-Plus"
    private const val GITHUB_API_URL = "https://api.github.com/repos/$GITHUB_REPO/releases/latest"
    private const val GITHUB_LATEST_URL = "https://github.com/$GITHUB_REPO/releases/latest"
    const val RELEASES_LATEST_FALLBACK_URL = "https://github.com/$GITHUB_REPO/releases"
    private const val GITHUB_DOWNLOAD_URL = "https://github.com/$GITHUB_REPO/releases/download"
    private const val UPDATE_METADATA_FILE = "update-metadata.json"

    internal data class HttpFetchResult(
        val code: Int,
        val body: String = "",
        val location: String? = null,
    )

    suspend fun checkForUpdate(currentVersion: String): UpdateCheckResult = checkForUpdateInternal(currentVersion = currentVersion)

    internal suspend fun checkForUpdateInternal(
        currentVersion: String,
        apiUrl: String = GITHUB_API_URL,
        latestRedirectUrl: String = GITHUB_LATEST_URL,
        metadataUrlBuilder: (String) -> String = ::buildMetadataUrl,
        apkUrlBuilder: (String) -> String = ::buildApkDownloadUrl,
        httpGet: (url: String, headers: Map<String, String>, followRedirects: Boolean) -> HttpFetchResult = ::defaultHttpGet,
    ): UpdateCheckResult =
        withContext(Dispatchers.IO) {
            try {
                val latest =
                    fetchLatestReleaseInfo(
                        currentVersion = currentVersion,
                        apiUrl = apiUrl,
                        latestRedirectUrl = latestRedirectUrl,
                        metadataUrlBuilder = metadataUrlBuilder,
                        apkUrlBuilder = apkUrlBuilder,
                        httpGet = httpGet,
                    ) ?: return@withContext UpdateCheckResult.Failed
                if (isNewerVersion(latest.tagName, currentVersion)) {
                    UpdateCheckResult.Available(latest)
                } else {
                    UpdateCheckResult.UpToDate
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Timber.e(e, "UpdateChecker: check failed")
                UpdateCheckResult.Failed
            }
        }

    internal fun parseLatestApiResponse(
        body: String,
        apkUrlBuilder: (String) -> String = ::buildApkDownloadUrl,
    ): UpdateInfo? {
        val json = Json.parseToJsonElement(body).jsonObject
        val tag =
            json["tag_name"]
                ?.takeUnless { it is JsonNull }
                ?.jsonPrimitive
                ?.takeIf { it.isString }
                ?.content
                ?.takeIf { it.isNotBlank() } ?: return null
        val expectedAssetName = canonicalApkFileName(tag)
        val expectedUrl = apkUrlBuilder(tag)
        val apkUrl =
            json["assets"]
                ?.takeUnless { it is JsonNull }
                ?.jsonArray
                ?.mapNotNull { element -> element.jsonObject }
                ?.firstOrNull { asset ->
                    asset["name"]
                        ?.takeUnless { it is JsonNull }
                        ?.jsonPrimitive
                        ?.takeIf { it.isString }
                        ?.content == expectedAssetName
                }?.get("browser_download_url")
                ?.takeUnless { it is JsonNull }
                ?.jsonPrimitive
                ?.takeIf { it.isString }
                ?.content
                ?.takeIf { it == expectedUrl } ?: return null
        val releaseBody =
            json["body"]
                ?.takeUnless { it is JsonNull }
                ?.jsonPrimitive
                ?.takeIf { it.isString }
                ?.content
                .orEmpty()
        return UpdateInfo(
            tagName = tag,
            downloadUrl = apkUrl,
            releaseNotes = normaliseReleaseNotes(releaseBody),
        )
    }

    internal fun parseReleaseMetadataJson(
        body: String,
        fallbackTag: String,
        apkUrlBuilder: (String) -> String = ::buildApkDownloadUrl,
    ): UpdateInfo? {
        val json = Json.parseToJsonElement(body).jsonObject
        val rawTag =
            json["tagName"]
                ?.takeUnless { it is JsonNull }
                ?.jsonPrimitive
                ?.takeIf { it.isString }
                ?.content
                ?.takeIf { it.isNotBlank() }
        if (rawTag != null && rawTag != fallbackTag) {
            Timber.w("UpdateChecker: metadata tag mismatch $rawTag != $fallbackTag")
            return null
        }
        val expectedVersionName = fallbackTag.removePrefix("v").removePrefix("V")
        val rawVersionName =
            json["versionName"]
                ?.takeUnless { it is JsonNull }
                ?.jsonPrimitive
                ?.takeIf { it.isString }
                ?.content
                ?.takeIf { it.isNotBlank() }
        if (rawVersionName != null && rawVersionName != expectedVersionName) {
            Timber.w("UpdateChecker: metadata versionName mismatch $rawVersionName != $expectedVersionName")
            return null
        }
        val expectedApkName = canonicalApkFileName(fallbackTag)
        val rawApkName =
            json["apkFileName"]
                ?.takeUnless { it is JsonNull }
                ?.jsonPrimitive
                ?.takeIf { it.isString }
                ?.content
                ?.takeIf { it.isNotBlank() }
        if (rawApkName != null && rawApkName != expectedApkName) {
            Timber.w("UpdateChecker: metadata apkFileName mismatch $rawApkName != $expectedApkName")
            return null
        }
        val expectedUrl = apkUrlBuilder(fallbackTag)
        val rawUrl =
            json["downloadUrl"]
                ?.takeUnless { it is JsonNull }
                ?.jsonPrimitive
                ?.takeIf { it.isString }
                ?.content
                ?.takeIf { it.isNotBlank() }
        if (rawUrl != null && rawUrl != expectedUrl) {
            Timber.w("UpdateChecker: metadata downloadUrl mismatch $rawUrl != $expectedUrl")
            return null
        }
        val notes =
            json["releaseNotes"]
                ?.takeUnless { it is JsonNull }
                ?.jsonPrimitive
                ?.takeIf { it.isString }
                ?.content
                .orEmpty()
        return UpdateInfo(
            tagName = fallbackTag,
            downloadUrl = expectedUrl,
            releaseNotes = normaliseReleaseNotes(notes),
        )
    }

    private fun defaultHttpGet(
        url: String,
        headers: Map<String, String>,
        followRedirects: Boolean,
    ): HttpFetchResult {
        val conn = URL(url).openConnection() as HttpURLConnection
        return try {
            conn.instanceFollowRedirects = followRedirects
            conn.requestMethod = "GET"
            headers.forEach { (key, value) -> conn.setRequestProperty(key, value) }
            conn.connectTimeout = 10_000
            conn.readTimeout = 10_000
            val code = conn.responseCode
            val location = conn.getHeaderField("Location")
            val body =
                if (code == 200) {
                    conn.inputStream.bufferedReader().readText()
                } else {
                    ""
                }
            HttpFetchResult(code = code, body = body, location = location)
        } finally {
            conn.disconnect()
        }
    }

    private fun fetchLatestReleaseInfo(
        currentVersion: String,
        apiUrl: String,
        latestRedirectUrl: String,
        metadataUrlBuilder: (String) -> String,
        apkUrlBuilder: (String) -> String,
        httpGet: (url: String, headers: Map<String, String>, followRedirects: Boolean) -> HttpFetchResult,
    ): UpdateInfo? =
        fetchLatestReleaseInfoFromApi(currentVersion, apiUrl, apkUrlBuilder, httpGet)
            ?: fetchLatestReleaseInfoFromRedirect(
                currentVersion = currentVersion,
                latestRedirectUrl = latestRedirectUrl,
                metadataUrlBuilder = metadataUrlBuilder,
                apkUrlBuilder = apkUrlBuilder,
                httpGet = httpGet,
            )

    private fun fetchLatestReleaseInfoFromApi(
        currentVersion: String,
        apiUrl: String,
        apkUrlBuilder: (String) -> String,
        httpGet: (url: String, headers: Map<String, String>, followRedirects: Boolean) -> HttpFetchResult,
    ): UpdateInfo? =
        try {
            val response =
                httpGet(
                    apiUrl,
                    mapOf(
                        "Accept" to "application/vnd.github+json",
                        "X-GitHub-Api-Version" to "2022-11-28",
                        "User-Agent" to "AerialViewsPlus/$currentVersion",
                    ),
                    true,
                )
            if (response.code != 200) {
                Timber.w("UpdateChecker: API HTTP ${response.code}")
                null
            } else {
                parseLatestApiResponse(response.body, apkUrlBuilder)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Timber.w(e, "UpdateChecker: API check failed; falling back to redirect")
            null
        }

    private fun fetchLatestReleaseInfoFromRedirect(
        currentVersion: String,
        latestRedirectUrl: String,
        metadataUrlBuilder: (String) -> String,
        apkUrlBuilder: (String) -> String,
        httpGet: (url: String, headers: Map<String, String>, followRedirects: Boolean) -> HttpFetchResult,
    ): UpdateInfo? =
        try {
            val response =
                httpGet(
                    latestRedirectUrl,
                    mapOf("User-Agent" to "AerialViewsPlus/$currentVersion"),
                    false,
                )
            val location = response.location
            if (location.isNullOrBlank()) {
                Timber.w("UpdateChecker: latest redirect missing Location header (HTTP ${response.code})")
                null
            } else {
                val tag = location.substringAfterLast('/').takeIf { it.startsWith("v") }
                when {
                    tag == null -> {
                        null
                    }

                    !isNewerVersion(tag, currentVersion) -> {
                        UpdateInfo(tagName = tag, downloadUrl = apkUrlBuilder(tag))
                    }

                    else -> {
                        fetchReleaseMetadata(tag, currentVersion, metadataUrlBuilder, apkUrlBuilder, httpGet)
                            ?: UpdateInfo(tagName = tag, downloadUrl = apkUrlBuilder(tag))
                    }
                }
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Timber.w(e, "UpdateChecker: redirect fallback failed")
            null
        }

    private fun fetchReleaseMetadata(
        tag: String,
        currentVersion: String,
        metadataUrlBuilder: (String) -> String,
        apkUrlBuilder: (String) -> String,
        httpGet: (url: String, headers: Map<String, String>, followRedirects: Boolean) -> HttpFetchResult,
    ): UpdateInfo? =
        try {
            val response =
                httpGet(
                    metadataUrlBuilder(tag),
                    mapOf(
                        "Accept" to "application/json",
                        "User-Agent" to "AerialViewsPlus/$currentVersion",
                    ),
                    true,
                )
            if (response.code != 200) {
                Timber.w("UpdateChecker: metadata HTTP ${response.code} for $tag")
                null
            } else {
                parseReleaseMetadataJson(response.body, tag, apkUrlBuilder)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Timber.w(e, "UpdateChecker: metadata parse/fetch failed for $tag; using canonical fallback")
            null
        }

    private fun canonicalApkFileName(tag: String): String = "AerialViews-Plus-$tag.apk"

    private fun buildMetadataUrl(tag: String): String = "$GITHUB_DOWNLOAD_URL/$tag/$UPDATE_METADATA_FILE"

    private fun buildApkDownloadUrl(tag: String): String = "$GITHUB_DOWNLOAD_URL/$tag/${canonicalApkFileName(tag)}"

    private fun normaliseReleaseNotes(releaseNotes: String): String =
        releaseNotes
            .lineSequence()
            .map { line ->
                when {
                    line.startsWith("## ") -> line.removePrefix("## ").trim()
                    line.startsWith("# ") -> line.removePrefix("# ").trim()
                    else -> line.trimEnd()
                }
            }.joinToString("\n")
            .trim()

    fun enqueueDownload(
        context: Context,
        updateInfo: UpdateInfo,
    ): Long {
        val previousDownloadId = UpdatePrefs.activeUpdateDownloadId
        if (previousDownloadId > 0L) {
            cancelDownload(context, previousDownloadId)
        }
        val fileName = "AerialViews-${updateInfo.tagName}.apk"
        val request =
            DownloadManager
                .Request(Uri.parse(updateInfo.downloadUrl))
                .setTitle("AerialViews+ ${updateInfo.tagName}")
                .setDescription("Downloading update…")
                .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                .setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, fileName)
                .setMimeType("application/vnd.android.package-archive")
        val downloadManager = context.getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
        val downloadId = downloadManager.enqueue(request)
        saveActiveDownload(downloadId, updateInfo)
        return downloadId
    }

    fun queryDownloadProgress(
        context: Context,
        downloadId: Long,
    ): UpdateDownloadSnapshot {
        if (downloadId <= 0L) {
            return UpdateDownloadSnapshot(UpdateDownloadStatus.NONE, 0)
        }
        val downloadManager = context.getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
        val query = DownloadManager.Query().setFilterById(downloadId)
        return runCatching {
            downloadManager.query(query)?.use { cursor ->
                if (!cursor.moveToFirst()) {
                    return@use UpdateDownloadSnapshot(UpdateDownloadStatus.NONE, 0)
                }
                val status = cursor.getInt(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS))
                val downloaded = cursor.getLong(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_BYTES_DOWNLOADED_SO_FAR))
                val total = cursor.getLong(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_TOTAL_SIZE_BYTES))
                when (status) {
                    DownloadManager.STATUS_SUCCESSFUL -> {
                        UpdateDownloadSnapshot(UpdateDownloadStatus.SUCCESSFUL, 100)
                    }

                    DownloadManager.STATUS_FAILED -> {
                        UpdateDownloadSnapshot(UpdateDownloadStatus.FAILED, 0)
                    }

                    else -> {
                        val percent = if (total > 0L) ((downloaded * 100L) / total).toInt().coerceIn(0, 99) else 0
                        UpdateDownloadSnapshot(UpdateDownloadStatus.RUNNING, percent)
                    }
                }
            } ?: UpdateDownloadSnapshot(UpdateDownloadStatus.NONE, 0)
        }.getOrElse {
            UpdateDownloadSnapshot(UpdateDownloadStatus.NONE, 0)
        }
    }

    fun cancelDownload(
        context: Context,
        downloadId: Long,
    ) {
        if (downloadId > 0L) {
            runCatching {
                val downloadManager = context.getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
                downloadManager.remove(downloadId)
            }.onFailure { exception ->
                Timber.w(exception, "UpdateChecker: failed to remove download id=$downloadId")
            }
        }
        clearActiveDownload()
    }

    fun saveActiveDownload(
        downloadId: Long,
        updateInfo: UpdateInfo,
    ) {
        UpdatePrefs.activeUpdateDownloadId = downloadId
        UpdatePrefs.activeUpdateTagName = updateInfo.tagName
        UpdatePrefs.activeUpdateDownloadUrl = updateInfo.downloadUrl
        UpdatePrefs.activeUpdateReleaseNotes = updateInfo.releaseNotes
        UpdatePrefs.installerLaunchedForDownloadId = -1L
    }

    fun activeUpdateInfo(): UpdateInfo? {
        if (UpdatePrefs.activeUpdateDownloadId <= 0L || UpdatePrefs.activeUpdateTagName.isBlank()) {
            return null
        }
        return UpdateInfo(
            tagName = UpdatePrefs.activeUpdateTagName,
            downloadUrl = UpdatePrefs.activeUpdateDownloadUrl,
            releaseNotes = UpdatePrefs.activeUpdateReleaseNotes,
        )
    }

    fun clearActiveDownload() {
        UpdatePrefs.activeUpdateDownloadId = -1L
        UpdatePrefs.activeUpdateTagName = ""
        UpdatePrefs.activeUpdateDownloadUrl = ""
        UpdatePrefs.activeUpdateReleaseNotes = ""
        UpdatePrefs.installerLaunchedForDownloadId = -1L
    }

    fun shouldCleanupInstalledDownload(
        downloadId: Long,
        downloadedTagName: String,
        currentVersion: String,
    ): Boolean =
        downloadId > 0L &&
            downloadedTagName.isNotBlank() &&
            !isNewerVersion(downloadedTagName, currentVersion)

    /** Removes a previously downloaded update APK from DownloadManager once installed. */
    fun cleanupInstalledUpdateDownload(
        context: Context,
        currentVersion: String = BuildConfig.VERSION_NAME,
    ): Boolean {
        val activeId = UpdatePrefs.activeUpdateDownloadId
        val activeTag = UpdatePrefs.activeUpdateTagName
        if (!shouldCleanupInstalledDownload(activeId, activeTag, currentVersion)) {
            return false
        }
        Timber.i("UpdateChecker: removing installed update APK download id=$activeId tag=$activeTag")
        cancelDownload(context, activeId)
        return true
    }

    fun installDownloadedApk(
        context: Context,
        downloadId: Long,
    ): Boolean {
        val downloadManager = context.getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
        val uri = downloadManager.getUriForDownloadedFile(downloadId)
        if (uri == null) {
            Timber.e("UpdateChecker: downloaded file URI null for id=$downloadId")
            return false
        }
        // Keep ACTION_INSTALL_PACKAGE for reliable Android TV OEM package-installer handoff from DownloadManager URIs.
        @Suppress("DEPRECATION")
        val intent =
            android.content.Intent(android.content.Intent.ACTION_INSTALL_PACKAGE).apply {
                data = uri
                flags = android.content.Intent.FLAG_ACTIVITY_NEW_TASK or android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION
                putExtra(android.content.Intent.EXTRA_NOT_UNKNOWN_SOURCE, true)
                putExtra(android.content.Intent.EXTRA_RETURN_RESULT, true)
            }
        return runCatching {
            context.startActivity(intent)
            UpdatePrefs.installerLaunchedForDownloadId = downloadId
            true
        }.onFailure { exception ->
            Timber.e(exception, "UpdateChecker: failed to launch installer for id=$downloadId")
        }.getOrDefault(false)
    }

    fun isNewerVersion(
        tagName: String,
        currentVersion: String,
    ): Boolean {
        val remote = parseVersionParts(tagName)
        val local = parseVersionParts(currentVersion)
        for (index in 0 until maxOf(remote.size, local.size)) {
            val remoteValue = remote.getOrElse(index) { 0 }
            val localValue = local.getOrElse(index) { 0 }
            if (remoteValue > localValue) return true
            if (remoteValue < localValue) return false
        }
        return false
    }

    fun isSameVersion(
        firstVersion: String,
        secondVersion: String,
    ): Boolean {
        val first = parseVersionParts(firstVersion)
        val second = parseVersionParts(secondVersion)
        for (index in 0 until maxOf(first.size, second.size)) {
            val firstValue = first.getOrElse(index) { 0 }
            val secondValue = second.getOrElse(index) { 0 }
            if (firstValue != secondValue) return false
        }
        return true
    }

    private fun parseVersionParts(version: String): List<Int> =
        version
            .removePrefix("v")
            .split(".")
            .mapNotNull { segment ->
                segment
                    .takeWhile { character -> character.isDigit() }
                    .takeIf { it.isNotEmpty() }
                    ?.toIntOrNull()
            }
}
