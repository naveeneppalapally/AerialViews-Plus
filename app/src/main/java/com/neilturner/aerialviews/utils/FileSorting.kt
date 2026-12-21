package com.neilturner.aerialviews.utils

import java.io.File

/** Snapshot timestamps so a file changing or disappearing during a scan cannot invalidate the sort. */
internal fun List<File>.sortedByLastModifiedDescending(): List<File> {
    if (size < 2) return toList()
    // Sorting is stable: equal timestamps (including unavailable timestamps of zero) retain scan order.
    return map { file -> file to file.lastModified() }
        .sortedByDescending { it.second }
        .map { it.first }
}
