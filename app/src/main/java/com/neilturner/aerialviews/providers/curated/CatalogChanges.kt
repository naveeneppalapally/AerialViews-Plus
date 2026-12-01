package com.neilturner.aerialviews.providers.curated

import android.content.Context
import android.content.SharedPreferences
import android.os.FileObserver
import androidx.preference.PreferenceManager
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.flow.conflate
import java.io.File

object CatalogChanges {
    // Generation files must be staged before current.json is atomically replaced.
    @Suppress("DEPRECATION")
    fun observe(context: Context) =
        callbackFlow {
            val root = context.filesDir
            val directory = File(root, "youtube_catalog")
            val lock = Any()
            var closed = false
            var child: FileObserver? = null
            val mask =
                FileObserver.CLOSE_WRITE or FileObserver.MOVED_TO or FileObserver.MOVED_FROM or
                    FileObserver.CREATE or FileObserver.DELETE or FileObserver.DELETE_SELF or FileObserver.MOVE_SELF

            fun watchCatalog() =
                synchronized(lock) {
                    if (!closed) {
                        child?.stopWatching()
                        child =
                            if (directory.isDirectory) {
                                object : FileObserver(directory.path, mask) {
                                    override fun onEvent(
                                        event: Int,
                                        path: String?,
                                    ) {
                                        if (path == "current.json" || event and (DELETE_SELF or MOVE_SELF) != 0) trySend(Unit)
                                    }
                                }.also { it.startWatching() }
                            } else {
                                null
                            }
                    }
                }
            val parent =
                object : FileObserver(root.path, mask) {
                    override fun onEvent(
                        event: Int,
                        path: String?,
                    ) {
                        if (path == directory.name) {
                            watchCatalog()
                            trySend(Unit)
                        }
                    }
                }
            val preferences = PreferenceManager.getDefaultSharedPreferences(context)
            val keys =
                setOf(
                    "yt_enabled",
                    "yt_approved_only",
                    "yt_strict_no_repeat",
                    com.neilturner.aerialviews.providers.youtube.YouTubeSourceRepository.KEY_APPROVED_THEMES,
                    "yt_playback_max_minutes",
                    "yt_playback_length_mode",
                )
            val listener =
                SharedPreferences.OnSharedPreferenceChangeListener { _, key ->
                    if (key == null || key in keys) trySend(Unit)
                }
            parent.startWatching()
            watchCatalog()
            preferences.registerOnSharedPreferenceChangeListener(listener)
            trySend(Unit)
            awaitClose {
                preferences.unregisterOnSharedPreferenceChangeListener(listener)
                parent.stopWatching()
                synchronized(lock) {
                    closed = true
                    child?.stopWatching()
                    child = null
                }
            }
        }.conflate()
}
