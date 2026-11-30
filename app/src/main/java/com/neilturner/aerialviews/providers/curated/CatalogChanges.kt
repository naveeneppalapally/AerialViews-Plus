package com.neilturner.aerialviews.providers.curated

import android.content.Context
import android.content.SharedPreferences
import android.os.FileObserver
import androidx.preference.PreferenceManager
import java.io.File
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.flow.conflate

object CatalogChanges {
    // Generation files must be staged before current.json is atomically replaced.
    @Suppress("DEPRECATION")
    fun observe(context: Context) = callbackFlow {
        val root = context.filesDir
        val names = setOf("youtube_catalog", "curation_v2")
        val lock = Any()
        var closed = false
        val children = mutableListOf<FileObserver>()
        val mask = FileObserver.CLOSE_WRITE or FileObserver.MOVED_TO or FileObserver.MOVED_FROM or
            FileObserver.CREATE or FileObserver.DELETE or FileObserver.DELETE_SELF or FileObserver.MOVE_SELF

        fun watchChildren() = synchronized(lock) {
            if (!closed) {
                children.forEach { it.stopWatching() }
                children.clear()
                names.map { File(root, it) }.filter { it.isDirectory }.forEach { directory ->
                    children += object : FileObserver(directory.path, mask) {
                        override fun onEvent(event: Int, path: String?) {
                            if (path == "current.json" || event and (DELETE_SELF or MOVE_SELF) != 0) trySend(Unit)
                        }
                    }.also { it.startWatching() }
                }
            }
        }
        val parent = object : FileObserver(root.path, mask) {
            override fun onEvent(event: Int, path: String?) {
                if (path in names) {
                    watchChildren()
                    trySend(Unit)
                }
            }
        }
        val preferences = PreferenceManager.getDefaultSharedPreferences(context)
        val keys = CatalogCategory.entries.map { it.preferenceKey }.toSet() + setOf("yt_enabled", "yt_approved_only", "yt_strict_no_repeat", "approved_theme", "yt_playback_max_minutes", "yt_playback_length_mode")
        val listener = SharedPreferences.OnSharedPreferenceChangeListener { _, key ->
            if (key == null || key in keys) trySend(Unit)
        }
        parent.startWatching()
        watchChildren()
        preferences.registerOnSharedPreferenceChangeListener(listener)
        trySend(Unit)
        awaitClose {
            preferences.unregisterOnSharedPreferenceChangeListener(listener)
            parent.stopWatching()
            synchronized(lock) {
                closed = true
                children.forEach { it.stopWatching() }
                children.clear()
            }
        }
    }.conflate()
}
