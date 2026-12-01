package com.neilturner.aerialviews.providers.curated

import java.security.MessageDigest

data class ApprovedCatalog(
    val sources: List<ApprovedSource>,
    val segments: List<ApprovedSegment>,
    val revocations: Set<String>,
) {
    companion object {
        fun sha256(bytes: ByteArray): String = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }
    }
}
