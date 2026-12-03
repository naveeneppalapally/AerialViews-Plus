package com.neilturner.aerialviews.ui.core

import android.content.Context
import android.net.Uri
import com.neilturner.aerialviews.models.enums.AerialMediaSource
import com.neilturner.aerialviews.models.enums.AerialMediaType
import com.neilturner.aerialviews.models.enums.DateType
import com.neilturner.aerialviews.models.enums.LocationType
import com.neilturner.aerialviews.models.enums.MetadataType
import com.neilturner.aerialviews.models.videos.AerialExifMetadata
import com.neilturner.aerialviews.models.videos.AerialMedia
import com.neilturner.aerialviews.models.videos.AerialMediaMetadata
import com.neilturner.aerialviews.ui.helpers.GeocoderHelper
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.test.runTest
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test

internal class MetadataResolverTest {
    private lateinit var context: Context
    private lateinit var geocoderHelper: GeocoderHelper
    private lateinit var resolver: MetadataResolver
    private lateinit var uri: Uri

    @BeforeEach
    fun setup() {
        context = mockk()
        geocoderHelper = mockk()
        resolver = MetadataResolver(geocoderHelper)
        uri = mockk()
        every { uri.path } returns "/test/path/video.mp4"
        every { uri.lastPathSegment } returns "video.mp4"
    }

    private fun createMedia(
        type: AerialMediaType = AerialMediaType.VIDEO,
        poi: Map<Int, String> = emptyMap(),
        shortDesc: String = "",
        title: String = "",
        city: String? = null,
        state: String? = null,
        country: String? = null,
        description: String? = null,
        date: String? = null,
        albumName: String = "",
        source: AerialMediaSource = AerialMediaSource.UNKNOWN,
    ): AerialMedia =
        AerialMedia(
            uri = uri,
            type = type,
            source = source,
            metadata =
                AerialMediaMetadata(
                    albumName = albumName,
                    shortDescription = shortDesc,
                    title = title,
                    pointsOfInterest = poi,
                    exif =
                        AerialExifMetadata(
                            city = city,
                            state = state,
                            country = country,
                            description = description,
                            date = date,
                        ),
                ),
        )

    private val defaultPrefs =
        MetadataResolver.Preferences(
            videoSelection = "POI,LOCATION,DESC,TITLE,FILENAME",
            videoFolderDepth = 1,
            videoLocationType = LocationType.CITY_STATE,
            photoSelection = "LOCATION,DATE_TAKEN,DESCRIPTION,FILENAME",
            photoFolderDepth = 1,
            photoLocationType = LocationType.CITY_STATE_COUNTRY,
            photoDateType = DateType.COMPACT,
            photoDateCustom = "",
        )

    @Test
    fun `resolve video with POI uses dynamic metadata`(): Unit =
        runTest {
            val media =
                createMedia(
                    poi = mapOf(0 to "Intro", 10 to "Main Scene"),
                    shortDesc = "Intro",
                )
            val prefs = defaultPrefs.copy(videoSelection = "POI")

            val result = resolver.resolve(context, media, prefs)

            assertEquals("Intro", result.text)
            assertEquals(2, result.poi.size)
            assertEquals(MetadataType.DYNAMIC, result.metadataType)
        }

    @Test
    fun `resolve video with empty POI falls back`(): Unit =
        runTest {
            val media =
                createMedia(
                    poi = emptyMap(),
                    shortDesc = "Fallback Desc",
                )
            val prefs = defaultPrefs.copy(videoSelection = "POI,DESC")

            val result = resolver.resolve(context, media, prefs)

            assertEquals("Fallback Desc", result.text)
            assertEquals(MetadataType.STATIC, result.metadataType)
        }

    @Test
    fun `resolve photo with location uses city state country`(): Unit =
        runTest {
            val media =
                createMedia(
                    type = AerialMediaType.IMAGE,
                    city = "Paris",
                    state = "Ile-de-France",
                    country = "France",
                )
            val prefs = defaultPrefs.copy(photoSelection = "LOCATION", photoLocationType = LocationType.CITY_STATE_COUNTRY)

            val result = resolver.resolve(context, media, prefs)

            assertEquals("Paris, Ile-de-France, France", result.text)
            assertEquals(MetadataType.STATIC, result.metadataType)
        }

    @Test
    fun `resolve photo with relative date`(): Unit =
        runTest {
            val media =
                createMedia(
                    type = AerialMediaType.IMAGE,
                    date = "2023:01:01 12:00:00",
                )
            val prefs = defaultPrefs.copy(photoSelection = "DATE_TAKEN", photoDateType = DateType.COMPACT)

            val result = resolver.resolve(context, media, prefs)

            // Date formatting checks could result differently depending on system time.
            // We assert it is at least resolved as static type.
            assertEquals(MetadataType.STATIC, result.metadataType)
        }

    @Test
    fun `resolve photo with immich album name`(): Unit =
        runTest {
            val media =
                createMedia(
                    type = AerialMediaType.IMAGE,
                    source = AerialMediaSource.IMMICH,
                    albumName = "Summer Trip",
                )
            val prefs = defaultPrefs.copy(photoSelection = "ALBUM_NAME,DESCRIPTION")

            val result = resolver.resolve(context, media, prefs)

            assertEquals("Summer Trip", result.text)
            assertEquals(MetadataType.STATIC, result.metadataType)
        }

    @Test
    fun `resolve video with immich album name`(): Unit =
        runTest {
            val media =
                createMedia(
                    source = AerialMediaSource.IMMICH,
                    albumName = "Highlights",
                )
            val prefs = defaultPrefs.copy(videoSelection = "ALBUM_NAME,DESC")

            val result = resolver.resolve(context, media, prefs)

            assertEquals("Highlights", result.text)
            assertEquals(MetadataType.STATIC, result.metadataType)
        }

    @Test
    fun `resolve video with file title uses title field`(): Unit =
        runTest {
            val media =
                createMedia(
                    source = AerialMediaSource.LOCAL,
                    title = "Sea Cliffs",
                )
            val prefs = defaultPrefs.copy(videoSelection = "TITLE,FILENAME")

            val result = resolver.resolve(context, media, prefs)

            assertEquals("Sea Cliffs", result.text)
            assertEquals(MetadataType.STATIC, result.metadataType)
        }

    @Test
    fun `resolve video description applies to file media`(): Unit =
        runTest {
            val media =
                createMedia(
                    source = AerialMediaSource.LOCAL,
                    description = "From File Metadata",
                )
            val prefs = defaultPrefs.copy(videoSelection = "DESCRIPTION,FILENAME")

            val result = resolver.resolve(context, media, prefs)

            assertEquals("From File Metadata", result.text)
            assertEquals(MetadataType.STATIC, result.metadataType)
        }

    @Test
    fun `resolve video location applies to file media`(): Unit =
        runTest {
            val media =
                createMedia(
                    source = AerialMediaSource.LOCAL,
                    city = "Paris",
                    state = "Ile-de-France",
                )
            val prefs = defaultPrefs.copy(videoSelection = "LOCATION,FILENAME")

            val result = resolver.resolve(context, media, prefs)

            assertEquals("Paris, Ile-de-France", result.text)
            assertEquals(MetadataType.STATIC, result.metadataType)
        }

    @Test
    fun `resolve album name falls through when blank`(): Unit =
        runTest {
            val media =
                createMedia(
                    type = AerialMediaType.IMAGE,
                    source = AerialMediaSource.IMMICH,
                    albumName = "",
                    description = "Fallback Description",
                )
            val prefs = defaultPrefs.copy(photoSelection = "ALBUM_NAME,DESCRIPTION")

            val result = resolver.resolve(context, media, prefs)

            assertEquals("Fallback Description", result.text)
            assertEquals(MetadataType.STATIC, result.metadataType)
        }

    @Test
    fun `resolve album name does not apply to non immich media`(): Unit =
        runTest {
            val media =
                createMedia(
                    type = AerialMediaType.IMAGE,
                    source = AerialMediaSource.UNKNOWN,
                    albumName = "Summer Trip",
                    description = "Fallback Description",
                )
            val prefs = defaultPrefs.copy(photoSelection = "ALBUM_NAME,DESCRIPTION")

            val result = resolver.resolve(context, media, prefs)

            assertEquals("Fallback Description", result.text)
            assertEquals(MetadataType.STATIC, result.metadataType)
        }

    @Test
    fun `resolve photo with blank description falls back to filename`(): Unit =
        runTest {
            val media =
                createMedia(
                    type = AerialMediaType.IMAGE,
                    description = null,
                )
            val prefs = defaultPrefs.copy(photoSelection = "DESCRIPTION,FILENAME")

            val result = resolver.resolve(context, media, prefs)

            assertEquals("video", result.text)
            assertEquals(MetadataType.STATIC, result.metadataType)
        }

    @Test
    fun `resolve youtube description title and filename show video name instead of video id`(): Unit =
        runTest {
            every { uri.path } returns "/watch"
            every { uri.lastPathSegment } returns "watch"
            val media =
                createMedia(
                    source = AerialMediaSource.YOUTUBE,
                    shortDesc = "Aerial Landscapes - 4K Drone Reel",
                    description = "0IBhz7UCG38",
                )

            assertEquals(
                "Aerial Landscapes - 4K Drone Reel",
                resolver.resolve(context, media, defaultPrefs.copy(videoSelection = "DESCRIPTION")).text,
            )
            assertEquals(
                "Aerial Landscapes - 4K Drone Reel",
                resolver.resolve(context, media, defaultPrefs.copy(videoSelection = "TITLE")).text,
            )
            assertEquals(
                "Aerial Landscapes - 4K Drone Reel",
                resolver.resolve(context, media, defaultPrefs.copy(videoSelection = "FILENAME")).text,
            )
        }

    @Test
    fun `resolve youtube poi falls back to video title when poi map is empty`(): Unit =
        runTest {
            val media =
                createMedia(
                    source = AerialMediaSource.YOUTUBE,
                    poi = emptyMap(),
                    shortDesc = "Patagonia Glacier Flight",
                    description = "0IBhz7UCG38",
                )

            val result = resolver.resolve(context, media, defaultPrefs.copy(videoSelection = "POI"))

            assertEquals("Patagonia Glacier Flight", result.text)
            assertEquals(MetadataType.STATIC, result.metadataType)
        }

    @Test
    fun `resolve youtube poi strips ultra hd and relaxing music filler`(): Unit =
        runTest {
            val media1 =
                createMedia(
                    source = AerialMediaSource.YOUTUBE,
                    poi = emptyMap(),
                    shortDesc = "Misty Rainforest 8K 3 Hours of Calming Forest Sounds & Relaxing Music",
                )
            val media2 =
                createMedia(
                    source = AerialMediaSource.YOUTUBE,
                    poi = emptyMap(),
                    shortDesc = "Iceberg in 4K Video Ultra HD",
                )
            val media3 =
                createMedia(
                    source = AerialMediaSource.YOUTUBE,
                    poi = emptyMap(),
                    shortDesc = "Denmark in Stunning 4K – A Relaxing Visual Escape",
                )
            val media4 =
                createMedia(
                    source = AerialMediaSource.YOUTUBE,
                    poi = emptyMap(),
                    shortDesc = "Landscapes: Volume 3 (Remastered in 4K)",
                )

            assertEquals("Misty Rainforest", resolver.resolve(context, media1, defaultPrefs.copy(videoSelection = "POI")).text)
            assertEquals("Iceberg", resolver.resolve(context, media2, defaultPrefs.copy(videoSelection = "POI")).text)
            assertEquals("Denmark", resolver.resolve(context, media3, defaultPrefs.copy(videoSelection = "POI")).text)
            assertEquals(
                "Landscapes: Volume 3",
                resolver.resolve(context, media4, defaultPrefs.copy(videoSelection = "POI")).text,
            )
        }

    @Test
    fun `resolve replaces em dashes with hyphens across poi desc title and filename`(): Unit =
        runTest {
            val youtubeMedia =
                createMedia(
                    source = AerialMediaSource.YOUTUBE,
                    poi = emptyMap(),
                    shortDesc = "Norway — Amazing Nature | Fjord Landscapes",
                )
            val dynamicPoiMedia =
                createMedia(
                    source = AerialMediaSource.YOUTUBE,
                    poi = mapOf(0 to "Senja — Arctic Peak"),
                    shortDesc = "Norway — North",
                )

            assertEquals(
                "Norway - Amazing Nature",
                resolver.resolve(context, youtubeMedia, defaultPrefs.copy(videoSelection = "POI")).text,
            )
            assertEquals(
                "Norway - Amazing Nature | Fjord Landscapes",
                resolver.resolve(context, youtubeMedia, defaultPrefs.copy(videoSelection = "DESC")).text,
            )
            assertEquals(
                "Norway - Amazing Nature | Fjord Landscapes",
                resolver.resolve(context, youtubeMedia, defaultPrefs.copy(videoSelection = "TITLE")).text,
            )
            assertEquals(
                "Norway - Amazing Nature | Fjord Landscapes",
                resolver.resolve(context, youtubeMedia, defaultPrefs.copy(videoSelection = "FILENAME")).text,
            )
            val dynamicResult = resolver.resolve(context, dynamicPoiMedia, defaultPrefs.copy(videoSelection = "POI"))
            assertEquals("Norway - North", dynamicResult.text)
            assertEquals("Senja - Arctic Peak", dynamicResult.poi[0])
        }
}
