package com.neilturner.aerialviews.ui.core

import android.content.Context
import com.neilturner.aerialviews.data.storage.FileHelper
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.AerialMediaType
import com.neilturner.aerialviews.models.enums.DateType
import com.neilturner.aerialviews.models.enums.LocationType
import com.neilturner.aerialviews.models.enums.MetadataType
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.ui.helpers.DateHelper
import com.neilturner.aerialviews.ui.helpers.GeocoderHelper
import com.neilturner.aerialviews.utils.filenameWithoutExtension
import java.util.Locale

internal class MetadataResolver(
    private val geocoderHelper: GeocoderHelper = GeocoderHelper,
) {
    data class ResolvedMetadata(
        val text: String,
        val poi: Map<Int, String>,
        val metadataType: MetadataType,
    )

    data class Preferences(
        val videoSelection: String,
        val videoFolderDepth: Int,
        val videoLocationType: LocationType,
        val photoSelection: String,
        val photoFolderDepth: Int,
        val photoLocationType: LocationType,
        val photoDateType: DateType,
        val photoDateCustom: String,
    )

    suspend fun resolve(
        context: Context,
        media: AerialMedia,
        preferences: Preferences,
    ): ResolvedMetadata =
        normalizeDisplayDashes(
            if (media.type == AerialMediaType.IMAGE) {
                resolvePhoto(context, media, preferences)
            } else {
                resolveVideo(context, media, preferences)
            },
        )

    private fun normalizeDisplayDashes(resolved: ResolvedMetadata): ResolvedMetadata {
        val cleanText = replaceEmDashesWithHyphens(resolved.text)
        val cleanPoi =
            if (resolved.poi.isEmpty()) {
                resolved.poi
            } else {
                resolved.poi.mapValues { (_, value) -> replaceEmDashesWithHyphens(value) }
            }
        return if (cleanText == resolved.text && cleanPoi == resolved.poi) {
            resolved
        } else {
            resolved.copy(text = cleanText, poi = cleanPoi)
        }
    }

    private fun replaceEmDashesWithHyphens(text: String): String =
        if ('—' !in text) {
            text
        } else {
            text
                .replace(EM_DASH_REGEX, " - ")
                .replace(Regex("\\s+"), " ")
                .trim(' ', '-', '—', '–')
                .ifBlank { text.replace(EM_DASH_REGEX, " - ").trim() }
        }

    private suspend fun resolveVideo(
        context: Context,
        media: AerialMedia,
        preferences: Preferences,
    ): ResolvedMetadata {
        val selection = parseSelection(preferences.videoSelection)

        for (entry in selection) {
            when (entry) {
                "POI" -> {
                    if (hasUsablePoi(media)) {
                        return ResolvedMetadata(
                            text = media.metadata.shortDescription,
                            poi = media.metadata.pointsOfInterest,
                            metadataType = MetadataType.DYNAMIC,
                        )
                    }
                    if (media.source == AerialMediaSource.YOUTUBE) {
                        val fallbackTitle =
                            media.metadata.shortDescription
                                .trim()
                                .ifBlank { media.metadata.title.trim() }
                        val cleanedTitle = cleanYouTubePoiTitle(fallbackTitle)
                        if (cleanedTitle.isNotBlank()) {
                            return ResolvedMetadata(
                                text = cleanedTitle,
                                poi = emptyMap(),
                                metadataType = MetadataType.STATIC,
                            )
                        }
                    }
                }

                "DESC" -> {
                    media.metadata.shortDescription
                        .trim()
                        .takeIf { it.isNotBlank() }
                        ?.let {
                            return ResolvedMetadata(
                                text = it,
                                poi = emptyMap(),
                                metadataType = MetadataType.STATIC,
                            )
                        }
                }

                "TITLE" -> {
                    val resolvedTitle =
                        when {
                            media.source == AerialMediaSource.YOUTUBE -> {
                                media.metadata.title
                                    .trim()
                                    .ifBlank { media.metadata.shortDescription.trim() }
                            }

                            supportsEmbeddedVideoFileMetadata(media) -> {
                                media.metadata.title.trim()
                            }

                            else -> {
                                ""
                            }
                        }
                    resolvedTitle
                        .takeIf { it.isNotBlank() }
                        ?.let {
                            return ResolvedMetadata(
                                text = it,
                                poi = emptyMap(),
                                metadataType = MetadataType.STATIC,
                            )
                        }
                }

                else -> {
                    val common = resolveSharedMetadata(context, media, entry, preferences)
                    if (common != null) {
                        return common
                    }
                }
            }
        }

        return ResolvedMetadata(
            text = "",
            poi = emptyMap(),
            metadataType = MetadataType.STATIC,
        )
    }

    private suspend fun resolvePhoto(
        context: Context,
        media: AerialMedia,
        preferences: Preferences,
    ): ResolvedMetadata {
        val selection = parseSelection(preferences.photoSelection)

        for (entry in selection) {
            when (entry) {
                else -> {
                    val common = resolveSharedMetadata(context, media, entry, preferences)
                    if (common != null) {
                        return common
                    }
                }
            }
        }

        return ResolvedMetadata(
            text = "",
            poi = emptyMap(),
            metadataType = MetadataType.STATIC,
        )
    }

    private suspend fun resolveSharedMetadata(
        context: Context,
        media: AerialMedia,
        entry: String,
        preferences: Preferences,
    ): ResolvedMetadata? {
        val locationType = if (media.type == AerialMediaType.IMAGE) preferences.photoLocationType else preferences.videoLocationType
        val folderDepth = if (media.type == AerialMediaType.IMAGE) preferences.photoFolderDepth else preferences.videoFolderDepth

        return when (entry) {
            "LOCATION" -> {
                when (val location = resolveMediaLocation(context, media, locationType)) {
                    is MediaLocationResolution.Resolved -> {
                        ResolvedMetadata(
                            text = location.text,
                            poi = emptyMap(),
                            metadataType = MetadataType.STATIC,
                        )
                    }

                    MediaLocationResolution.StopWithBlank -> {
                        ResolvedMetadata(
                            text = "",
                            poi = emptyMap(),
                            metadataType = MetadataType.STATIC,
                        )
                    }

                    is MediaLocationResolution.ContinueFallback -> {
                        null
                    }
                }
            }

            "DATE_TAKEN" -> {
                val exifDate = media.metadata.exif.date
                if (!exifDate.isNullOrBlank()) {
                    val formatted =
                        DateHelper.formatExifDate(
                            date = exifDate,
                            offset = media.metadata.exif.offset,
                            type = preferences.photoDateType,
                            custom = preferences.photoDateCustom,
                        )
                    if (!formatted.isNullOrBlank()) {
                        ResolvedMetadata(
                            text = formatted,
                            poi = emptyMap(),
                            metadataType = MetadataType.STATIC,
                        )
                    } else {
                        null
                    }
                } else {
                    null
                }
            }

            "DESCRIPTION" -> {
                val resolvedDescription =
                    if (media.source == AerialMediaSource.YOUTUBE) {
                        // exif.description stores the internal YouTube video ID for deduplication;
                        // always display the human-readable video title instead.
                        media.metadata.shortDescription
                            .trim()
                            .ifBlank { media.metadata.title.trim() }
                    } else {
                        media.metadata.exif.description
                            ?.trim()
                            .orEmpty()
                    }
                resolvedDescription
                    .takeIf { it.isNotBlank() }
                    ?.let {
                        ResolvedMetadata(
                            text = it,
                            poi = emptyMap(),
                            metadataType = MetadataType.STATIC,
                        )
                    }
            }

            "ALBUM_NAME" -> {
                media.metadata.albumName
                    .trim()
                    .takeIf {
                        it.isNotBlank() &&
                            (
                                (media.source == AerialMediaSource.IMMICH) ||
                                    (media.source == AerialMediaSource.NCMEMORIES)
                            )
                    }?.let {
                        ResolvedMetadata(
                            text = it,
                            poi = emptyMap(),
                            metadataType = MetadataType.STATIC,
                        )
                    }
            }

            "FILENAME" -> {
                when (media.source) {
                    AerialMediaSource.YOUTUBE -> {
                        media.metadata.shortDescription
                            .trim()
                            .ifBlank { media.metadata.title.trim() }
                            .ifBlank { media.uri.filenameWithoutExtension }
                    }

                    AerialMediaSource.WEBDAV -> {
                        media.metadata.title
                            .takeIf { it.isNotBlank() }
                            ?: media.uri.filenameWithoutExtension
                    }

                    AerialMediaSource.NCMEMORIES -> {
                        // original filename is stored in short description, not URI
                        FileHelper.extractFilenameFromPath(media.metadata.shortDescription)
                    }

                    else -> {
                        media.uri.filenameWithoutExtension
                    }
                }.trim()
                    .takeIf { it.isNotBlank() }
                    ?.let {
                        ResolvedMetadata(
                            text = it,
                            poi = emptyMap(),
                            metadataType = MetadataType.STATIC,
                        )
                    }
            }

            "FOLDER_FILENAME" -> {
                when (media.source) {
                    AerialMediaSource.NCMEMORIES -> {
                        // original folder and filename are stored in short description, not URI
                        FileHelper.formatFolderAndFilenameFromPath(
                            media.metadata.shortDescription,
                            includeFilename = true,
                            pathDepth = folderDepth,
                        )
                    }

                    else -> {
                        FileHelper.formatFolderAndFilenameFromUri(
                            media.uri,
                            includeFilename = true,
                            pathDepth = folderDepth,
                        )
                    }
                }.trim()
                    .takeIf { it.isNotBlank() }
                    ?.let {
                        ResolvedMetadata(
                            text = it,
                            poi = emptyMap(),
                            metadataType = MetadataType.STATIC,
                        )
                    }
            }

            "FOLDER_ONLY" -> {
                when (media.source) {
                    AerialMediaSource.NCMEMORIES -> {
                        // original folder is stored in short description, not URI
                        FileHelper.formatFolderAndFilenameFromPath(
                            media.metadata.shortDescription,
                            includeFilename = false,
                            pathDepth = folderDepth,
                        )
                    }

                    else -> {
                        FileHelper.formatFolderAndFilenameFromUri(
                            media.uri,
                            includeFilename = false,
                            pathDepth = folderDepth,
                        )
                    }
                }.trim()
                    .takeIf { it.isNotBlank() }
                    ?.let {
                        ResolvedMetadata(
                            text = it,
                            poi = emptyMap(),
                            metadataType = MetadataType.STATIC,
                        )
                    }
            }

            else -> {
                null
            }
        }
    }

    private suspend fun resolveMediaLocation(
        context: Context,
        media: AerialMedia,
        locationType: LocationType,
    ): MediaLocationResolution {
        val modelLocation =
            GeocoderHelper.GeocodedLocation(
                city = media.metadata.exif.city,
                state = media.metadata.exif.state,
                country = media.metadata.exif.country,
            )

        val fromModel = formatLocation(modelLocation, locationType)
        if (!fromModel.isNullOrBlank()) {
            return MediaLocationResolution.Resolved(fromModel)
        }

        val latitude = media.metadata.exif.latitude
        val longitude = media.metadata.exif.longitude
        if (latitude == null || longitude == null) {
            return MediaLocationResolution.ContinueFallback
        }

        val location = geocoderHelper.reverseGeocode(context, latitude, longitude) ?: return MediaLocationResolution.StopWithBlank
        val formatted = formatLocation(location, locationType)

        return if (formatted.isNullOrBlank()) {
            MediaLocationResolution.StopWithBlank
        } else {
            MediaLocationResolution.Resolved(formatted)
        }
    }

    private fun formatLocation(
        location: GeocoderHelper.GeocodedLocation,
        locationType: LocationType,
    ): String? {
        val city = location.city?.takeIf { it.isNotBlank() }
        val state = location.state?.takeIf { it.isNotBlank() }
        val country = location.country?.takeIf { it.isNotBlank() }

        return when (locationType) {
            LocationType.CITY -> {
                city ?: country
            }

            LocationType.CITY_STATE -> {
                if (!city.isNullOrBlank() && !state.isNullOrBlank()) {
                    "$city, $state"
                } else {
                    country
                }
            }

            LocationType.CITY_COUNTRY -> {
                if (!city.isNullOrBlank() && !country.isNullOrBlank()) {
                    "$city, $country"
                } else {
                    country
                }
            }

            LocationType.CITY_STATE_COUNTRY -> {
                if (!city.isNullOrBlank() && !state.isNullOrBlank() && !country.isNullOrBlank()) {
                    "$city, $state, $country"
                } else {
                    country
                }
            }

            LocationType.COUNTRY -> {
                country
            }
        }
    }

    private fun hasUsablePoi(media: AerialMedia): Boolean =
        media.metadata.pointsOfInterest.values
            .any { it.isNotBlank() }

    private fun cleanYouTubePoiTitle(raw: String): String {
        val original = raw.trim()
        if (original.isEmpty()) return ""
        var text = original
        text = text.replace(YOUTUBE_INVISIBLE_SYMBOL_REGEX, " ")
        text = text.replace(YOUTUBE_EMOJI_REGEX, " ")
        text = text.replace(YOUTUBE_HASHTAG_REGEX, " ")
        text =
            text
                .replace("™", "")
                .replace("®", "")
                .replace("：", ": ")
                .replace("｜", " | ")
        text = text.replace(YOUTUBE_SOUNDTRACK_REGEX, "")
        text = text.replace(YOUTUBE_CAMERA_REGEX, " ")
        text = text.replace(YOUTUBE_PARENS_NOISE_REGEX, " ")
        text = text.replace(YOUTUBE_LEADING_HOURS_REGEX, "")
        text = text.replace(YOUTUBE_ULTRA_HD_REGEX, " ")
        text = text.replace(YOUTUBE_RESOLUTION_FPS_REGEX, " ")
        text = text.replace(YOUTUBE_TECH_NOISE_REGEX, " ")
        text = text.replace(YOUTUBE_SLEEP_STUDY_REGEX, " ")
        text = text.replace(YOUTUBE_MUSIC_FILLER_REGEX, " ")
        text = text.replace(YOUTUBE_DURATION_REGEX, " ")
        text = text.replace(YOUTUBE_RELAX_ADJECTIVES_REGEX, " ")
        text = text.replace(YOUTUBE_TRAILING_VIDEO_REGEX, " ")
        text = text.replace(YOUTUBE_YEAR_SERIES_REGEX, " ")
        text = text.replace(YOUTUBE_DANGLING_IN_BRACKETS_REGEX, "")
        text = text.replace(Regex("\\s+([)\\]])"), "$1")
        text = text.replace(YOUTUBE_EMPTY_BRACKETS_REGEX, " ")

        val parts = text.split(YOUTUBE_CLAUSE_SPLIT_REGEX)
        val cleaned = ArrayList<String>(parts.size)
        for (part in parts) {
            val subparts = part.split(YOUTUBE_SUB_SPLIT_REGEX)
            val keptSubs = ArrayList<String>(subparts.size)
            for (sub in subparts) {
                var clause =
                    sub
                        .replace(YOUTUBE_EMPTY_BRACKETS_REGEX, " ")
                        .replace(Regex("\\s*,\\s*(?=,|$)"), " ")
                        .replace(Regex("\\s+"), " ")
                        .trim(' ', ',', '.', '-', ':', '&', '/', '!', '+')
                var prev: String? = null
                while (prev != clause) {
                    prev = clause
                    clause =
                        clause
                            .replace(YOUTUBE_DANGLING_TAIL_WORD_REGEX, "")
                            .replace(YOUTUBE_DANGLING_HEAD_WORD_REGEX, "")
                            .trim(' ', ',', '.', '-', ':', '&', '/', '!', '+')
                }
                if (clause.length > 2 && clause.lowercase(Locale.ROOT) !in GENERIC_NOISE_CLAUSES) {
                    keptSubs += clause
                }
            }
            val joinedClause = keptSubs.joinToString(" - ")
            if (joinedClause.isNotEmpty() && joinedClause.lowercase(Locale.ROOT) !in GENERIC_NOISE_CLAUSES) {
                cleaned += joinedClause
            }
        }
        val joined = if (cleaned.isNotEmpty()) cleaned.take(2).joinToString(" - ") else original
        return joined
            .replace(EM_DASH_REGEX, " - ")
            .replace(Regex("\\s+"), " ")
            .trim(' ', ',', '.', ':', '-', '–', '—', '|', '&', '/', '~', '!', '+')
            .ifBlank { replaceEmDashesWithHyphens(original) }
    }

    private companion object {
        private val YOUTUBE_INVISIBLE_SYMBOL_REGEX = Regex("[\\u200B-\\u200D\\uFEFF\\uFE0E\\uFE0F]+")
        private val YOUTUBE_EMOJI_REGEX = Regex("[\\uD83C-\\uDBFF][\\uDC00-\\uDFFF]|[\\u2600-\\u27BF]|[ᴀʙᴄᴅᴇғɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡʏᴢ]+")
        private val YOUTUBE_HASHTAG_REGEX = Regex("#\\w+\\b")
        private val YOUTUBE_SOUNDTRACK_REGEX =
            Regex(",?\\s*(?:soundtrack\\s+Mozart|music\\s+Serenade in Capri|Music\\s+Mozart).*$", RegexOption.IGNORE_CASE)
        private val YOUTUBE_CAMERA_REGEX =
            Regex(
                ",?\\s*(?:Filmed on|Shot on)\\s+[^|—–]+|\\bRED\\s+V[-\\s]?Raptor\\b|" +
                    "\\b(?:DJI\\s+(?:Mini|Mavic|Air|Avata|Inspire|Osmo|Action|Pocket)(?:\\s+\\w+){0,2}|Mavic\\s+\\d(?:\\s+Pro)?)\\b",
                RegexOption.IGNORE_CASE,
            )
        private val YOUTUBE_PARENS_NOISE_REGEX =
            Regex(
                "\\((?:dolby vision|hdr\\d*\\+?|oled test|2100 pq|no ads[^)]*|no talking|filmed on[^)]*|(?:432|528|852)\\s*hz[^)]*|loop)\\)",
                RegexOption.IGNORE_CASE,
            )
        private val YOUTUBE_LEADING_HOURS_REGEX =
            Regex(
                "^(?:One|Two|Three|Four|Five|Six|Seven|Eight|Nine|Ten|\\d+)\\s+Hours?\\s+(?:to\\s+Yourself|of)\\b\\s*[|—–\\-•~]*\\s*",
                RegexOption.IGNORE_CASE,
            )
        private val EM_DASH_REGEX = Regex("\\s*—\\s*")
        private val YOUTUBE_CLAUSE_SPLIT_REGEX = Regex("\\s*[|—–•~⎸]+\\s*")
        private val YOUTUBE_SUB_SPLIT_REGEX = Regex("\\s+-\\s+")
        private val YOUTUBE_ULTRA_HD_REGEX =
            Regex("\\b(?:in\\s+)?(?:\\d+\\s*k\\s+)?(?:video\\s+)?ultra\\s*hd\\b", RegexOption.IGNORE_CASE)
        private val YOUTUBE_RESOLUTION_FPS_REGEX =
            Regex(
                "\\b(?:16|12|8|6|5|4)\\s*k(?:\\s*hdr|\\s*uhd)?\\b|\\buhd(?:\\s*hdr)?\\b|\\bhdr\\d*\\+?\\b|\\b(?:24|30|50|60|120|240)\\s*(?:fps|p)\\b",
                RegexOption.IGNORE_CASE,
            )
        private val YOUTUBE_TECH_NOISE_REGEX =
            Regex(
                "\\b(?:dolby\\s*vision™?|oled\\s*(?:display\\s*)?(?:test|demo|showcase)?|tv\\s*demo|no\\s*ads(?:\\s*mid-video)?|no\\s*talk(?:ing)?|no\\s*ai|stock\\s*footage|remastered|extended|version|visual\\s*(?:escape|journey)|to\\s+escape\\s+daily\\s+life|cinematic\\s*experience|screen\\s*saver|hidden\\s*gems)\\b",
                RegexOption.IGNORE_CASE,
            )
        private val YOUTUBE_DURATION_REGEX =
            Regex("\\b\\d+\\s*(?:hours?|hrs?|minutes?|mins?)\\s*(?:of\\s+)?", RegexOption.IGNORE_CASE)
        private val YOUTUBE_MUSIC_FILLER_REGEX =
            Regex(
                "\\b(?:(?:w/|with|&|and)\\s+)?(?:calming|relaxing|soothing|peaceful|healing|soft\\s+ambient|ambient|gentle)\\s+" +
                    "(?:nature\\s+|forest\\s+|rainforest\\s+|ocean\\s+|water\\s+|winter\\s+|ambient\\s+|piano\\s+)?(?:music|sounds|ambience|film|escape|videos)\\b",
                RegexOption.IGNORE_CASE,
            )
        private val YOUTUBE_SLEEP_STUDY_REGEX =
            Regex(
                "\\b(?:for\\s+)?(?:deep\\s+sleep|sleep|study|focus|meditation|relaxation|stress\\s+relief|yoga|anxiety|calm|zen)\\b",
                RegexOption.IGNORE_CASE,
            )
        private val YOUTUBE_RELAX_ADJECTIVES_REGEX =
            Regex(
                "\\b(?:relaxing|calming|soothing|peaceful|healing|meditation|relax|yoga|anxiety|zen|piano|music)\\b",
                RegexOption.IGNORE_CASE,
            )
        private val YOUTUBE_TRAILING_VIDEO_REGEX =
            Regex(
                "\\b(?:real\\s+nature\\s+sounds|alpine\\s+nature\\s+sounds|forest\\s+sounds|wild\\s+sounds|" +
                    "ocean\\s+sounds|no\\s+music|several\\s+scenes|compilation|footage|reel|scenic\\s+film|film)\\b|" +
                    "\\b(?:in\\s+)?(?:4k\\s+)?video\\b",
                RegexOption.IGNORE_CASE,
            )
        private val YOUTUBE_YEAR_SERIES_REGEX =
            Regex(
                "(?:[-—–]\\s*)?(?:Africa\\s+)?#\\d+\\b|(?:[-—–]\\s*)?(?:Ep|Part|Pt)\\.?\\s*\\d+\\b|\\b(?:in\\s+)?20[12]\\d\\b",
                RegexOption.IGNORE_CASE,
            )
        private val YOUTUBE_EMPTY_BRACKETS_REGEX = Regex("\\(\\s*[,&+\\-/\\s]*\\)|\\[\\s*[,&+\\-/\\s]*\\]")
        private val YOUTUBE_DANGLING_IN_BRACKETS_REGEX =
            Regex("\\s+(?:in|with|for|of|by|and|&|to|at|on)\\s*(?=[)\\]])", RegexOption.IGNORE_CASE)
        private val YOUTUBE_DANGLING_TAIL_WORD_REGEX =
            Regex("\\s+(?:in|with|for|of|by|and|&|to|the|a|an|at|on|stunning)$", RegexOption.IGNORE_CASE)
        private val YOUTUBE_DANGLING_HEAD_WORD_REGEX =
            Regex("^(?:in|with|for|of|by|and|&)\\s+", RegexOption.IGNORE_CASE)
        private val GENERIC_NOISE_CLAUSES =
            setOf(
                "drone",
                "cinematic",
                "cinematic drone",
                "drone footage",
                "aerial",
                "aerial footage",
                "drone tour",
                "aerial tour",
                "timelapse",
                "time-lapse",
                "travel",
                "in",
                "with",
                "for",
                "and",
                "of",
                "by",
                "stunning",
                "amazing",
                "breathtaking",
                "long",
                "premiere",
                "real time",
                "loop",
                "scenic",
                "earth spirit",
                "nature",
                "fpv",
            )
    }

    private fun parseSelection(value: String): List<String> =
        value
            .split(",")
            .map { it.trim().uppercase(Locale.ROOT) }
            .filter { it.isNotBlank() }

    private sealed class MediaLocationResolution {
        data object ContinueFallback : MediaLocationResolution()

        data object StopWithBlank : MediaLocationResolution()

        data class Resolved(
            val text: String,
        ) : MediaLocationResolution()
    }
}
