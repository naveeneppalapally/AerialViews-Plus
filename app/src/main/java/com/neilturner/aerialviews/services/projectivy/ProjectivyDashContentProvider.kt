package com.neilturner.aerialviews.services.projectivy

import android.content.ContentProvider
import android.content.ContentValues
import android.content.res.AssetFileDescriptor
import android.database.Cursor
import android.net.Uri
import android.os.Bundle
import android.os.ParcelFileDescriptor
import com.neilturner.aerialviews.utils.DiagnosticField
import com.neilturner.aerialviews.utils.PlaybackIssue
import com.neilturner.aerialviews.utils.YouTubeDiagnosticStage
import java.io.File
import java.io.FileNotFoundException

/**
 * Read-only ContentProvider serving short-lived MPEG-DASH MPD manifests to
 * Projectivy Launcher so Media3 starts YouTube clips past channel intros.
 */
class ProjectivyDashContentProvider : ContentProvider() {
    override fun onCreate(): Boolean = true

    override fun getType(uri: Uri): String? = extractValidatedFileName(uri)?.let { ProjectivyDashManifestBuilder.MIME_DASH_MPD }

    override fun getStreamTypes(
        uri: Uri,
        mimeTypeFilter: String,
    ): Array<String>? {
        extractValidatedFileName(uri) ?: return null
        val filter = mimeTypeFilter.trim().lowercase()
        val matches =
            filter == "*/*" ||
                filter == "application/*" ||
                filter == ProjectivyDashManifestBuilder.MIME_DASH_MPD
        return if (matches) arrayOf(ProjectivyDashManifestBuilder.MIME_DASH_MPD) else null
    }

    override fun openTypedAssetFile(
        uri: Uri,
        mimeTypeFilter: String,
        opts: Bundle?,
    ): AssetFileDescriptor {
        val acceptedTypes = getStreamTypes(uri, mimeTypeFilter)
        if (acceptedTypes == null) {
            throw FileNotFoundException("Unsupported MIME type '$mimeTypeFilter' for $uri")
        }
        return openAssetFile(uri, "r")
    }

    override fun openFile(
        uri: Uri,
        mode: String,
    ): ParcelFileDescriptor {
        val file = openValidatedManifestFile(uri, mode)
        return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY)
    }

    override fun openAssetFile(
        uri: Uri,
        mode: String,
    ): AssetFileDescriptor {
        val file = openValidatedManifestFile(uri, mode)
        val pfd = ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY)
        return AssetFileDescriptor(pfd, 0L, file.length())
    }

    private fun openValidatedManifestFile(
        uri: Uri,
        mode: String,
    ): File {
        if (!mode.equals("r", ignoreCase = true)) {
            throw FileNotFoundException("Read-only provider: mode=$mode")
        }
        val appContext = context ?: throw FileNotFoundException("Provider context unavailable")
        val fileName =
            extractValidatedFileName(uri)
                ?: throw FileNotFoundException("Invalid MPD URI: $uri")
        return ProjectivyDashManifestStore.resolveOrRebuildManifestFile(appContext, fileName)
            ?: run {
                val expiresAt = ProjectivyDashManifestBuilder.parseMpdFileName(fileName)?.expiresAtMs ?: 0L
                val reason =
                    if (ProjectivyDashManifestStore.isManifestExpired(expiresAt)) {
                        WallpaperReason.EXPIRED_MANIFEST_UNAVAILABLE
                    } else {
                        WallpaperReason.MANIFEST_UNAVAILABLE
                    }
                PlaybackIssue.PROJECTIVY_MANIFEST_UNAVAILABLE.report(
                    DiagnosticField.REASON to reason,
                    DiagnosticField.STAGE to YouTubeDiagnosticStage.DASH_MANIFEST,
                )
                throw FileNotFoundException("MPD manifest unavailable: $fileName")
            }
    }

    override fun query(
        uri: Uri,
        projection: Array<out String>?,
        selection: String?,
        selectionArgs: Array<out String>?,
        sortOrder: String?,
    ): Cursor? = null

    override fun insert(
        uri: Uri,
        values: ContentValues?,
    ): Uri? = throw UnsupportedOperationException("Read-only provider")

    override fun delete(
        uri: Uri,
        selection: String?,
        selectionArgs: Array<out String>?,
    ): Int = throw UnsupportedOperationException("Read-only provider")

    override fun update(
        uri: Uri,
        values: ContentValues?,
        selection: String?,
        selectionArgs: Array<out String>?,
    ): Int = throw UnsupportedOperationException("Read-only provider")

    private fun extractValidatedFileName(uri: Uri): String? {
        val segments = uri.pathSegments ?: return null
        if (segments.size != 2 || segments[0] != "v1") {
            return null
        }
        val fileName = segments[1]
        return fileName.takeIf { ProjectivyDashManifestBuilder.parseMpdFileName(it) != null }
    }
}
