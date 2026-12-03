package com.neilturner.aerialviews.providers.curated

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.math.BigDecimal
import java.util.zip.GZIPInputStream

// Playback consumes only discovered catalog rows. Search/cache results are not a catalog.
object YouTubeCatalog {
    private val sha256Regex = Regex("[a-f0-9]{64}")
    private val videoIdRegex = Regex("[A-Za-z0-9_-]{11}")
    private val validStatuses =
        setOf(
            "LEGACY_PROVISIONAL",
            "LEGACY_REVIEW_REQUIRED",
            "AUTOMATED_AUDIT_APPROVED",
            "REVIEWED_SEGMENT",
        )

    private fun integer(
        obj: JsonObject,
        key: String,
    ): Long {
        val primitive = obj[key]?.jsonPrimitive ?: throw IllegalArgumentException("Missing $key")
        require(!primitive.isString) { "Expected integer for $key" }
        return primitive.content.toLongOrNull() ?: throw IllegalArgumentException("Expected integer for $key")
    }

    private fun string(
        obj: JsonObject,
        key: String,
    ): String {
        val primitive = obj[key]?.jsonPrimitive ?: throw IllegalArgumentException("Missing $key")
        require(primitive.isString) { "Expected string for $key" }
        return primitive.content
    }

    private fun bool(
        obj: JsonObject,
        key: String,
    ): Boolean {
        val primitive = obj[key]?.jsonPrimitive ?: throw IllegalArgumentException("Missing $key")
        require(!primitive.isString) { "Expected boolean for $key" }
        return primitive.booleanOrNull ?: throw IllegalArgumentException("Expected boolean for $key")
    }

    private fun doubleValue(
        obj: JsonObject,
        key: String,
    ): Double {
        val primitive = obj[key]?.jsonPrimitive ?: throw IllegalArgumentException("Missing $key")
        require(!primitive.isString) { "Expected number for $key" }
        return primitive.doubleOrNull ?: throw IllegalArgumentException("Expected number for $key")
    }

    private fun optBool(
        obj: JsonObject,
        key: String,
        default: Boolean = false,
    ): Boolean {
        val element = obj[key] ?: return default
        if (element is JsonNull) return default
        val primitive = element.jsonPrimitive
        return if (!primitive.isString) primitive.booleanOrNull ?: default else default
    }

    private fun optString(
        obj: JsonObject,
        key: String,
        default: String = "",
    ): String {
        val element = obj[key] ?: return default
        if (element is JsonNull) return default
        val primitive = element.jsonPrimitive
        return if (primitive.isString) primitive.content else default
    }

    private fun stringList(array: JsonArray): List<String> =
        array.map { element ->
            element.jsonPrimitive.also { require(it.isString) }.content
        }

    private fun jsonQuote(value: String): String = Json.encodeToString(JsonPrimitive.serializer(), JsonPrimitive(value))

    fun readGeneration(
        manifestBytes: ByteArray,
        read: (String) -> ByteArray,
    ): ApprovedCatalog {
        val manifest = Json.parseToJsonElement(manifestBytes.toString(Charsets.UTF_8)).jsonObject
        val generation = string(manifest, "generation")
        require(generation.matches(sha256Regex))
        val data = read("generations/$generation/catalog.json")
        val zipped = read("generations/$generation/catalog.gzip")
        val evidenceHash = string(manifest, "evidence_sha256")
        require(evidenceHash.matches(sha256Regex))
        val evidencePath = "evidence/$evidenceHash.json"
        require(string(manifest, "evidence_file") == evidencePath)
        val evidence = read(evidencePath)
        require(ApprovedCatalog.sha256(data) == generation && generation == string(manifest, "catalog_sha256"))
        require(ApprovedCatalog.sha256(zipped) == string(manifest, "gzip_sha256"))
        require(ApprovedCatalog.sha256(evidence) == evidenceHash)
        require(GZIPInputStream(zipped.inputStream()).use { it.readBytes() }.contentEquals(data))

        val evidenceRoot = Json.parseToJsonElement(evidence.toString(Charsets.UTF_8)).jsonObject
        val proofs = evidenceRoot.getValue("segments").jsonObject
        val legacyShortIds =
            proofs.entries
                .filter { (_, value) ->
                    val proof = value.jsonObject
                    optBool(proof, "legacy_short_window", false) && optString(proof, "status") in
                        setOf("LEGACY_PROVISIONAL", "LEGACY_REVIEW_REQUIRED")
                }.map { it.key }
                .toSet()

        val catalog = parse(data, legacyShortIds)
        val byId = catalog.sources.associateBy { it.sourceId }.toMutableMap()
        val segments =
            catalog.segments.map { segment ->
                val proof = proofs[segment.segmentId]?.takeUnless { it is JsonNull }?.jsonObject
                val status = proof?.let { optString(it, "status", "LEGACY_REVIEW_REQUIRED") } ?: "LEGACY_REVIEW_REQUIRED"
                require(status in validStatuses)
                when (status) {
                    "REVIEWED_SEGMENT" -> {
                        requireNotNull(proof)
                        val source = requireNotNull(byId[segment.sourceId])
                        validateReviewedSegmentProof(proof, segment, source)
                        segment.copy(auditStatus = status, evidenceIdentity = evidenceHash).also {
                            FootagePolicy.validate(it, source)
                        }
                    }

                    "AUTOMATED_AUDIT_APPROVED" -> {
                        require(proof != null && string(proof, "quality_tier") == "EXCEPTIONAL")
                        val candidate = proof.getValue("candidate").jsonObject
                        val source = proof.getValue("source").jsonObject
                        val bounds = candidate.getValue("bounds").jsonObject
                        val mapping = candidate.getValue("footage_bounds").jsonObject
                        require(!bool(candidate, "fixture") && !bool(proof.getValue("inspection").jsonObject, "fixture"))
                        require(string(candidate, "policy") == FootagePolicy.POLICY)
                        val sourceRevision = string(candidate, "source_revision")
                        val candidateIdentity =
                            "{\"bounds\":{\"end_ms\":${segment.endMs},\"start_ms\":${segment.startMs}}," +
                                "\"policy\":${jsonQuote(FootagePolicy.POLICY)}," +
                                "\"revision\":${jsonQuote(sourceRevision)}," +
                                "\"source\":${jsonQuote(segment.sourceId)}}"
                        val expectedCandidateId = "seg_" + ApprovedCatalog.sha256(candidateIdentity.toByteArray()).take(32)
                        require(string(candidate, "candidate_id") == expectedCandidateId)
                        require(
                            string(source, "source_id") == segment.sourceId &&
                                string(source, "external_id") == byId[segment.sourceId]?.externalId,
                        )
                        require(string(candidate, "source_id") == segment.sourceId && sourceRevision == string(source, "revision"))
                        require(integer(bounds, "start_ms") == segment.startMs && integer(bounds, "end_ms") == segment.endMs)
                        val auditKeys = proof.getValue("audit_keys").jsonArray
                        val audits = proof.getValue("audits").jsonArray
                        require(auditKeys.isNotEmpty() && audits.size == auditKeys.size)
                        validateAuditProof(proof, candidate, segment)
                        val themes = stringList(proof.getValue("themes").jsonArray)
                        require(segment.themes.split(',').all { it in themes })
                        val updatedSource =
                            requireNotNull(byId[segment.sourceId]).copy(
                                revision = string(source, "revision"),
                                durationMs = integer(source, "duration_ms"),
                                creatorName = string(source, "creator_name"),
                                creatorId = string(source, "creator_id"),
                                provenance = string(source, "provenance"),
                                lineage = source.getValue("lineage").jsonArray.toString(),
                                width = integer(source, "width").toInt(),
                                height = integer(source, "height").toInt(),
                            )
                        require(
                            updatedSource.creatorId.isNotBlank() &&
                                updatedSource.provenance.isNotBlank() &&
                                updatedSource.height >= 2160,
                        )
                        byId[segment.sourceId] = updatedSource
                        segment
                            .copy(
                                sourceRevision = updatedSource.revision,
                                themes = themes.joinToString(","),
                                footageId = string(candidate, "footage_id"),
                                footageStartMs = integer(mapping, "start_ms"),
                                footageEndMs = integer(mapping, "end_ms"),
                                auditStatus = status,
                                evidenceIdentity = evidenceHash,
                            ).also {
                                FootagePolicy.validate(it, updatedSource)
                            }
                    }

                    else -> {
                        segment.copy(auditStatus = status, evidenceIdentity = evidenceHash)
                    }
                }
            }
        val revoked =
            evidenceRoot["revocations"]?.takeUnless { it is JsonNull }?.jsonArray?.let { rows ->
                stringList(rows).toSet()
            } ?: emptySet()
        require(segments.size == integer(manifest, "entries").toInt())
        // A source is one revision in a generation, even when it has several islands.
        segments.forEach { FootagePolicy.validate(it, requireNotNull(byId[it.sourceId])) }
        return ApprovedCatalog(byId.values.toList(), segments, revoked)
    }

    private fun validateReviewedSegmentProof(
        proof: JsonObject,
        segment: ApprovedSegment,
        source: ApprovedSource,
    ) {
        require(string(proof, "videoId") == source.externalId)
        require(integer(proof, "startMs") == segment.startMs && integer(proof, "endMs") == segment.endMs)
        require(!segment.legacyShort && segment.endMs - segment.startMs >= FootagePolicy.MIN_MS)
        require(string(proof, "review_method").isNotBlank())
        val checks = proof.getValue("checks").jsonObject
        require(bool(checks, "freeze_clean") && bool(checks, "montage_clean"))
        val themes = stringList(proof.getValue("themes").jsonArray)
        require(themes.isNotEmpty() && themes.size == themes.toSet().size && themes.all { it in FootagePolicy.themes })
        require("OTHER" !in themes || themes.size == 1)
        require(segment.themes.split(',').toSet() == themes.toSet())
    }

    private fun validateAuditProof(
        proof: JsonObject,
        candidate: JsonObject,
        segment: ApprovedSegment,
    ) {
        fun tags(array: JsonArray) = stringList(array).toSet()
        val expectedThemes = tags(proof.getValue("themes").jsonArray)
        require(expectedThemes.isNotEmpty())
        val records = proof.getValue("audits").jsonArray
        val keys = stringList(proof.getValue("audit_keys").jsonArray)
        require(keys.toSet().size == keys.size)

        fun normalized(value: JsonElement): String =
            when (value) {
                is JsonObject -> {
                    value.keys.sorted().joinToString(",", "{", "}") { key -> jsonQuote(key) + ":" + normalized(value.getValue(key)) }
                }

                is JsonArray -> {
                    value.joinToString(",", "[", "]") { normalized(it) }
                }

                is JsonNull -> {
                    "null"
                }

                is JsonPrimitive -> {
                    when {
                        value.isString -> {
                            jsonQuote(value.content)
                        }

                        value.content == "true" || value.content == "false" -> {
                            value.content
                        }

                        else -> {
                            value.content
                                .toBigDecimalOrNull()
                                ?.stripTrailingZeros()
                                ?.toPlainString() ?: value.content
                        }
                    }
                }
            }
        val divisions =
            records
                .mapIndexed { index, element ->
                    val record = element.jsonObject
                    val identity = string(record, "request_identity_json")
                    require(string(record, "audit_key") == keys[index] && ApprovedCatalog.sha256(identity.toByteArray()) == keys[index])
                    require(normalized(Json.parseToJsonElement(identity)) == normalized(record.getValue("request")))
                    record
                }.sortedBy {
                    integer(
                        it
                            .getValue("request")
                            .jsonObject
                            .getValue("bounds")
                            .jsonObject,
                        "start_ms",
                    )
                }

        var cursor = segment.startMs
        for (record in divisions) {
            val request = record.getValue("request").jsonObject
            val bounds = request.getValue("bounds").jsonObject
            val start = integer(bounds, "start_ms")
            val end = integer(bounds, "end_ms")
            require(start == cursor && end > start && end <= segment.endMs)
            cursor = end
            require(string(request.getValue("candidate").jsonObject, "candidate_id") == string(candidate, "candidate_id"))
            require(string(request, "media_revision") == string(candidate, "source_revision"))
            require(
                string(request, "time_mapping") == "ABSOLUTE_SOURCE_SECONDS" && string(request, "audio") == "INCLUDED" &&
                    string(request, "processing") == "STATIC",
            )
            require(doubleValue(request, "fps").let { it.isFinite() && it > 0 })
            require(string(request, "resolution") in setOf("LOW", "MEDIUM", "HIGH"))
            for (key in listOf("prompt_sha256", "schema_sha256", "inspection_revision")) {
                require(string(request, key).matches(sha256Regex))
            }
            require(string(request, "model").isNotBlank() && request.getValue("generation").jsonObject.isNotEmpty())
            val completion = record.getValue("completion").jsonObject
            require(bool(completion, "complete") && string(completion, "finish_reason") == "STOP")
            require(
                string(completion, "model_revision") == string(request, "model_revision") && string(completion, "response_id").isNotBlank(),
            )
            val usage = completion.getValue("usage").jsonObject

            fun tokens(key: String): Long = integer(usage, key).also { require(it >= 0) }
            require(tokens("total_tokens") >= Math.addExact(tokens("prompt_tokens"), tokens("output_tokens")))
            val report = record.getValue("report").jsonObject
            require(
                string(report, "candidate_id") == string(candidate, "candidate_id") &&
                    string(report, "time_basis") == "ABSOLUTE_SOURCE_SECONDS",
            )
            val required =
                mapOf(
                    "quality_tier" to "EXCEPTIONAL",
                    "theme_consistency" to "STABLE",
                    "motion" to "CALM_INTENTIONAL",
                    "pacing" to "CONTINUOUS",
                    "provenance" to "REAL_FOOTAGE_SUPPORTED",
                    "coverage" to "COMPLETE_SUPPLIED_WINDOW",
                )
            require(required.all { (key, value) -> string(report, key) == value })
            require(string(report, "audio") in setOf("NATURE_OR_SILENCE", "QUIET_INSTRUMENTAL"))
            require(report.getValue("issues").jsonArray.isEmpty() && report.getValue("uncertainties").jsonArray.isEmpty())
            require(
                string(report, "quality_rationale").isNotBlank() && tags(report.getValue("eligible_themes").jsonArray) == expectedThemes,
            )

            fun observations(values: JsonArray) {
                require(values.isNotEmpty())
                for (element in values) {
                    val observation = element.jsonObject
                    val at = doubleValue(observation, "at_s")
                    require(at.isFinite() && at * 1000 >= start && at * 1000 < end && string(observation, "observation").isNotBlank())
                }
            }
            observations(report.getValue("evidence").jsonArray)
            val themeEvidence = report.getValue("theme_evidence").jsonArray
            observations(themeEvidence)
            require(themeEvidence.map { string(it.jsonObject, "theme") }.toSet() == expectedThemes)
        }
        require(cursor == segment.endMs)
    }

    fun segmentId(
        videoId: String,
        startMs: Long,
        endMs: Long,
    ): String = "yt_" + ApprovedCatalog.sha256("$videoId:$startMs:$endMs".toByteArray()).take(32)

    fun parse(
        bytes: ByteArray,
        legacyShortIds: Set<String> = emptySet(),
    ): ApprovedCatalog {
        val rows = Json.parseToJsonElement(bytes.toString(Charsets.UTF_8)).jsonArray
        val sources = linkedMapOf<String, ApprovedSource>()
        val segments = mutableListOf<ApprovedSegment>()
        val requiredFields = setOf("videoId", "title", "theme", "startMs", "endMs")
        for (element in rows) {
            val row = element.jsonObject
            // Forward-compatible: allow optional keys (e.g., audioLufs, maxSdrHeight) without rejecting them.
            require(requiredFields.all { key -> row.containsKey(key) && row[key] !is JsonNull })
            val videoId = string(row, "videoId")
            require(videoId.matches(videoIdRegex))
            val startMs = integer(row, "startMs")
            val endMs = integer(row, "endMs")
            val sourceId = "youtube:$videoId"
            val title = string(row, "title")
            require(title.isNotBlank())
            val channel =
                optString(row, "channel", optString(row, "creatorName"))
                    .trim()
                    .ifBlank { "YouTube" }
            val source =
                ApprovedSource(
                    sourceId = sourceId,
                    revision = sourceId,
                    url = "https://www.youtube.com/watch?v=$videoId",
                    title = title,
                    creatorName = channel,
                    durationMs = maxOf(endMs, sources[sourceId]?.durationMs ?: 0),
                    externalId = videoId,
                )
            sources[sourceId] = source
            val id = segmentId(videoId, startMs, endMs)
            val segment =
                ApprovedSegment(
                    segmentId = id,
                    sourceId = sourceId,
                    sourceRevision = sourceId,
                    startMs = startMs,
                    endMs = endMs,
                    footageId = sourceId,
                    footageStartMs = startMs,
                    footageEndMs = endMs,
                    themes = string(row, "theme"),
                    legacyShort = id in legacyShortIds,
                )
            FootagePolicy.validate(segment, source)
            require(segments.none { old -> old.sourceId == sourceId && old.startMs < endMs && startMs < old.endMs })
            segments.add(segment)
        }
        return ApprovedCatalog(sources.values.toList(), segments, emptySet())
    }
}
