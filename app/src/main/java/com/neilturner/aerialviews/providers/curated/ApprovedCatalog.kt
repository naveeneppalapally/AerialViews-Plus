package com.neilturner.aerialviews.providers.curated

import java.net.URI
import java.security.MessageDigest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

data class ApprovedCatalog(val sources: List<ApprovedSource>, val segments: List<ApprovedSegment>, val revocations: Set<String>) {
    companion object {
        fun sha256(bytes: ByteArray): String = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }

        private fun string(obj: JsonObject, key: String): String {
            val primitive = obj[key]?.jsonPrimitive ?: throw IllegalArgumentException("Missing $key")
            require(primitive.isString)
            return primitive.content
        }

        private fun optString(obj: JsonObject, key: String, default: String = ""): String {
            val element = obj[key] ?: return default
            if (element is JsonNull) return default
            val primitive = element.jsonPrimitive
            return if (primitive.isString) primitive.content else default
        }

        private fun integer(obj: JsonObject, key: String): Long {
            val primitive = obj[key]?.jsonPrimitive ?: throw IllegalArgumentException("Missing $key")
            require(!primitive.isString)
            return primitive.content.toLongOrNull() ?: throw IllegalArgumentException("Expected integer for $key")
        }

        private fun bool(obj: JsonObject, key: String): Boolean {
            val primitive = obj[key]?.jsonPrimitive ?: throw IllegalArgumentException("Missing $key")
            require(!primitive.isString)
            return primitive.booleanOrNull ?: throw IllegalArgumentException("Expected boolean for $key")
        }

        fun parse(bytes: ByteArray): ApprovedCatalog {
            val root = Json.parseToJsonElement(bytes.toString(Charsets.UTF_8)).jsonObject
            require(integer(root, "schema_version") == 2L && string(root, "policy") == FootagePolicy.POLICY)
            val sources = root.getValue("sources").jsonArray.map { element ->
                val row = element.jsonObject
                val delivery = row.getValue("delivery").jsonObject
                val uri = URI(string(delivery, "url"))
                val host = uri.host?.lowercase().orEmpty()
                require(uri.scheme == "https" && host.isNotEmpty() && uri.userInfo == null)
                require(string(delivery, "adapter") in setOf("YOUTUBE", "HTTPS", "PERMITTED_HTTPS"))
                require(string(row, "creator_id").isNotBlank() && string(row, "provenance").isNotBlank())
                val width = integer(row, "width").toInt()
                val height = integer(row, "height").toInt()
                require(width > 0 && height > 0)
                val lineage = (row["lineage"] as? JsonArray)?.toString() ?: "[]"
                ApprovedSource(
                    sourceId = string(row, "source_id"),
                    revision = string(row, "revision"),
                    url = uri.toString(),
                    title = string(row, "title"),
                    creatorName = string(row, "creator_name"),
                    durationMs = integer(row, "duration_ms"),
                    externalId = optString(row, "external_id", ""),
                    creatorId = string(row, "creator_id"),
                    provenance = string(row, "provenance"),
                    lineage = lineage,
                    width = width,
                    height = height,
                )
            }
            require(sources.map { it.sourceId }.toSet().size == sources.size)
            val byId = sources.associateBy { it.sourceId }
            val revoked = root.getValue("revocations").jsonArray.map { element ->
                element.jsonPrimitive.also { require(it.isString) }.content
            }.toSet()
            val evidenceIdentity = sha256(bytes)
            val segments = root.getValue("segments").jsonArray.map { element ->
                val row = element.jsonObject
                require(!bool(row, "fixture") && string(row, "quality_tier") == "EXCEPTIONAL" && string(row, "policy") == FootagePolicy.POLICY)
                require(string(row, "inspection_sha256").matches(Regex("[a-f0-9]{64}")) && row.getValue("audit_keys").jsonArray.isNotEmpty())
                val tags = row.getValue("themes").jsonArray.joinToString(",") { item ->
                    item.jsonPrimitive.also { require(it.isString) }.content
                }
                ApprovedSegment(
                    segmentId = string(row, "segment_id"),
                    sourceId = string(row, "source_id"),
                    sourceRevision = string(row, "source_revision"),
                    startMs = integer(row, "start_ms"),
                    endMs = integer(row, "end_ms"),
                    footageId = string(row, "footage_id"),
                    footageStartMs = integer(row, "footage_start_ms"),
                    footageEndMs = integer(row, "footage_end_ms"),
                    themes = tags,
                    auditStatus = "AUTOMATED_AUDIT_APPROVED",
                    evidenceIdentity = evidenceIdentity,
                ).also { segment ->
                    require(segment.segmentId !in revoked)
                    FootagePolicy.validate(segment, requireNotNull(byId[segment.sourceId]))
                }
            }
            require(segments.map { it.segmentId }.toSet().size == segments.size)
            segments.forEachIndexed { i, segment ->
                require(segments.take(i).none { old ->
                    (old.footageId == segment.footageId && old.footageStartMs < segment.footageEndMs && segment.footageStartMs < old.footageEndMs) ||
                        (old.sourceId == segment.sourceId && old.startMs < segment.endMs && segment.startMs < old.endMs)
                })
            }
            return ApprovedCatalog(sources, segments, revoked)
        }
    }
}
