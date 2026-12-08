package com.neilturner.aerialviews.ui.helpers

import android.content.Context
import com.neilturner.aerialviews.R
import com.neilturner.aerialviews.providers.curated.CatalogUpdateNotice

internal object CatalogUpdateToastHelper {
    fun formatMessage(
        context: Context,
        notice: CatalogUpdateNotice,
    ): String =
        if (notice.addedVideos > 0) {
            context.resources.getQuantityString(
                R.plurals.catalog_sync_updated_new_videos,
                notice.addedVideos,
                notice.addedVideos,
                notice.totalVideos,
                notice.totalHours,
            )
        } else {
            context.getString(
                R.string.catalog_sync_updated_summary,
                notice.totalVideos,
                notice.totalHours,
            )
        }
}
