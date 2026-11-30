package com.neilturner.aerialviews.providers.youtube

import org.schabi.newpipe.extractor.stream.StreamInfoItem

// Legacy search seam remains injectable for offline regression tests. Production discovery is cloud-only.
interface VideoSearcher {
    suspend fun searchVideos(
        query: String,
        category: QueryFormulaEngine.ContentCategory?,
    ): List<StreamInfoItem>
}

object NoDeviceVideoSearcher : VideoSearcher {
    override suspend fun searchVideos(query: String, category: QueryFormulaEngine.ContentCategory?): List<StreamInfoItem> = emptyList()
}
