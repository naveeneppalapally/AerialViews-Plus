package com.neilturner.aerialviews.services.projectivy

import com.neilturner.aerialviews.providers.youtube.YouTubeDashMediaSpec
import com.neilturner.aerialviews.providers.youtube.YouTubeDashTrackSpec
import java.util.Locale

/**
 * Generates static MPEG-DASH MPD XML manifests that wrap YouTube adaptive
 * streams with `presentationTimeOffset` so Projectivy Launcher skips
 * channel intros and starts directly at curated mid-video timestamps.
 */
internal object ProjectivyDashManifestBuilder {
    const val MIME_DASH_MPD = "application/dash+xml"
    private const val DEFAULT_VIDEO_BANDWIDTH = 2_000_000
    private const val DEFAULT_AUDIO_BANDWIDTH = 128_000
    private const val MIN_REMAINING_DURATION_MS = 15_000L
    private val SAFE_ID_REGEX = Regex("[^A-Za-z0-9_-]")
    private val VALID_MPD_FILENAME_REGEX = Regex("^[A-Za-z0-9_-]+_\\d+_\\d+\\.mpd$")

    data class ParsedMpdRequest(
        val videoId: String,
        val startMs: Long,
        val expiresAtMs: Long,
    )

    fun clampStartMs(
        requestedStartMs: Long,
        totalDurationMs: Long,
    ): Long {
        val safeStart = requestedStartMs.coerceAtLeast(0L)
        if (totalDurationMs <= 0L) {
            return safeStart
        }
        if (totalDurationMs <= MIN_REMAINING_DURATION_MS) {
            return 0L
        }
        val maxStart = (totalDurationMs - MIN_REMAINING_DURATION_MS).coerceAtLeast(0L)
        return safeStart.coerceAtMost(maxStart)
    }

    fun buildMpdXml(
        spec: YouTubeDashMediaSpec,
        startMs: Long,
        fallbackDurationMs: Long = 0L,
    ): String? {
        if (!spec.isUsable()) {
            return null
        }

        val totalDurationMs =
            spec.durationMs.takeIf { it > 0L }
                ?: fallbackDurationMs.takeIf { it > 0L }
                ?: 0L
        val effectiveStartMs = clampStartMs(startMs, totalDurationMs)
        val remainingDurationMs =
            if (totalDurationMs > effectiveStartMs) {
                totalDurationMs - effectiveStartMs
            } else {
                0L
            }

        val durationAttr =
            if (remainingDurationMs > 0L) {
                " mediaPresentationDuration=\"${formatXsDuration(remainingDurationMs)}\""
            } else {
                ""
            }

        return buildString(768) {
            append("<?xml version=\"1.0\" encoding=\"utf-8\"?>\n")
            append("<MPD xmlns=\"urn:mpeg:dash:schema:mpd:2011\"")
            append(" profiles=\"urn:mpeg:dash:profile:isoff-on-demand:2011\"")
            append(" type=\"static\"")
            append(" minBufferTime=\"PT1.5S\"")
            append(durationAttr)
            append(">\n")
            append("  <Period id=\"0\" start=\"PT0S\">\n")
            appendVideoAdaptationSet(spec.video, effectiveStartMs)
            spec.audio?.let { audio ->
                appendAudioAdaptationSet(audio, effectiveStartMs)
            }
            append("  </Period>\n")
            append("</MPD>\n")
        }
    }

    private fun StringBuilder.appendVideoAdaptationSet(
        video: YouTubeDashTrackSpec,
        presentationTimeOffsetMs: Long,
    ) {
        val bandwidth = video.bandwidth.takeIf { it > 0 } ?: DEFAULT_VIDEO_BANDWIDTH
        append("    <AdaptationSet id=\"0\" contentType=\"video\"")
        append(" mimeType=\"${escapeXml(video.mimeType)}\"")
        append(" subsegmentAlignment=\"true\" startWithSAP=\"1\">\n")
        append("      <Representation id=\"video\" bandwidth=\"$bandwidth\"")
        if (video.width > 0) append(" width=\"${video.width}\"")
        if (video.height > 0) append(" height=\"${video.height}\"")
        if (video.frameRate > 0) append(" frameRate=\"${video.frameRate}\"")
        if (video.codecs.isNotBlank()) append(" codecs=\"${escapeXml(video.codecs)}\"")
        append(">\n")
        append("        <BaseURL>${escapeXml(video.url)}</BaseURL>\n")
        append("        <SegmentBase timescale=\"1000\" presentationTimeOffset=\"$presentationTimeOffsetMs\"")
        append(" indexRange=\"${video.indexStart}-${video.indexEnd}\">\n")
        append("          <Initialization range=\"${video.initStart}-${video.initEnd}\"/>\n")
        append("        </SegmentBase>\n")
        append("      </Representation>\n")
        append("    </AdaptationSet>\n")
    }

    private fun StringBuilder.appendAudioAdaptationSet(
        audio: YouTubeDashTrackSpec,
        presentationTimeOffsetMs: Long,
    ) {
        val bandwidth = audio.bandwidth.takeIf { it > 0 } ?: DEFAULT_AUDIO_BANDWIDTH
        append("    <AdaptationSet id=\"1\" contentType=\"audio\"")
        append(" mimeType=\"${escapeXml(audio.mimeType)}\"")
        append(" subsegmentAlignment=\"true\" startWithSAP=\"1\">\n")
        append("      <Representation id=\"audio\" bandwidth=\"$bandwidth\"")
        if (audio.codecs.isNotBlank()) append(" codecs=\"${escapeXml(audio.codecs)}\"")
        append(">\n")
        append("        <BaseURL>${escapeXml(audio.url)}</BaseURL>\n")
        append("        <SegmentBase timescale=\"1000\" presentationTimeOffset=\"$presentationTimeOffsetMs\"")
        append(" indexRange=\"${audio.indexStart}-${audio.indexEnd}\">\n")
        append("          <Initialization range=\"${audio.initStart}-${audio.initEnd}\"/>\n")
        append("        </SegmentBase>\n")
        append("      </Representation>\n")
        append("    </AdaptationSet>\n")
    }

    fun sanitizeVideoId(videoId: String): String =
        videoId
            .trim()
            .replace(SAFE_ID_REGEX, "")
            .ifBlank { "video" }

    fun buildFileName(
        videoId: String,
        startMs: Long,
        expiresAtMs: Long,
    ): String {
        val safeId = sanitizeVideoId(videoId)
        val safeStart = startMs.coerceAtLeast(0L)
        val safeExp = expiresAtMs.coerceAtLeast(0L)
        return "${safeId}_${safeStart}_$safeExp.mpd"
    }

    fun buildContentUri(
        authority: String,
        videoId: String,
        startMs: Long,
        expiresAtMs: Long,
        fragments: String?,
    ): String {
        val fileName = buildFileName(videoId, startMs, expiresAtMs)
        val base = "content://$authority/v1/$fileName"
        val cleanFragments = fragments?.trim().orEmpty()
        return if (cleanFragments.isNotBlank()) "$base#$cleanFragments" else base
    }

    fun parseMpdFileName(fileName: String): ParsedMpdRequest? {
        if (!VALID_MPD_FILENAME_REGEX.matches(fileName)) {
            return null
        }
        val stem = fileName.removeSuffix(".mpd")
        val lastUnderscore = stem.lastIndexOf('_')
        if (lastUnderscore <= 0) return null
        val expiresAtMs = stem.substring(lastUnderscore + 1).toLongOrNull() ?: return null

        val prefix = stem.substring(0, lastUnderscore)
        val secondLastUnderscore = prefix.lastIndexOf('_')
        if (secondLastUnderscore <= 0) return null
        val startMs = prefix.substring(secondLastUnderscore + 1).toLongOrNull() ?: return null
        val videoId = prefix.substring(0, secondLastUnderscore)
        if (videoId.isBlank()) return null

        return ParsedMpdRequest(
            videoId = videoId,
            startMs = startMs,
            expiresAtMs = expiresAtMs,
        )
    }

    private fun formatXsDuration(durationMs: Long): String {
        val wholeSeconds = durationMs / 1000L
        val millis = durationMs % 1000L
        return if (millis == 0L) {
            "PT${wholeSeconds}S"
        } else {
            String.format(Locale.US, "PT%d.%03dS", wholeSeconds, millis)
        }
    }

    private fun escapeXml(value: String): String =
        buildString(value.length + 16) {
            value.forEach { ch ->
                when (ch) {
                    '&' -> append("&amp;")
                    '<' -> append("&lt;")
                    '>' -> append("&gt;")
                    '"' -> append("&quot;")
                    '\'' -> append("&apos;")
                    else -> append(ch)
                }
            }
        }
}
