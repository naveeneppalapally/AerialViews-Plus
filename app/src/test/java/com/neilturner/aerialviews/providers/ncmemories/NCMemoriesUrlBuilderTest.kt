package com.neilturner.aerialviews.providers.ncmemories

import com.neilturner.aerialviews.models.enums.NCMemoriesImageType
import com.neilturner.aerialviews.models.enums.NCMemoriesVideoType
import com.neilturner.aerialviews.models.prefs.NCMemoriesUrlPrefs
import okhttp3.HttpUrl
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Test

internal class NCMemoriesUrlBuilderTest {
    private fun request(
        base: String = "https://cloud.example/nc",
        video: Boolean = false,
        images: NCMemoriesImageType = NCMemoriesImageType.PREVIEW,
        videos: NCMemoriesVideoType = NCMemoriesVideoType.TRANSCODED,
        width: Int = 1920,
        height: Int = 1080,
        etag: String = "image-tag",
    ): HttpUrl {
        val prefs =
            object : NCMemoriesUrlPrefs {
                override val username: String
                    get() = error("Media URLs must not use login credentials")
                override val password: String
                    get() = error("Media URLs must not use login credentials")
                override val imageType = images
                override val videoType = videos
            }
        return NCMemoriesUrlBuilder(base, prefs, width, height).mediaUrl(42, video, etag)
    }

    @Test
    fun `thumbnail preserves the full image for different display sizes`() {
        for ((w, h) in listOf(1920 to 1080, 1080 to 1920, 3840 to 2160)) {
            assertEquals(
                "https://cloud.example/nc/apps/memories/api/image/preview/42?x=$w&y=$h&a=1",
                request(width = w, height = h).toString(),
            )
        }
    }

    @Test
    fun `server path and other query values survive without duplicate crop arguments`() {
        val url = request("https://user:secret@cloud.example/my%20cloud/?tenant=a%26b&x=4&a=0&a=0#unused")
        assertEquals("/my%20cloud/apps/memories/api/image/preview/42", url.encodedPath)
        assertEquals("a&b", url.queryParameter("tenant"))
        assertEquals(listOf("1"), url.queryParameterValues("a"))
        assertEquals(listOf("1920"), url.queryParameterValues("x"))
        assertNull(url.fragment)
        assertEquals("", url.username)
        assertEquals("", url.password)
    }

    @Test
    fun `original uses the full image endpoint and encodes the etag as one value`() {
        val etag = "v1 +#&x=bad/雪"
        val url = request(images = NCMemoriesImageType.ORIGINAL, etag = etag)
        assertEquals("/nc/apps/memories/api/image/decodable/42", url.encodedPath)
        assertEquals(setOf("etag"), url.queryParameterNames)
        assertEquals(etag, url.queryParameter("etag"))
    }

    @Test
    fun `image options never reach transcoded or direct video URLs`() {
        assertEquals(
            "https://cloud.example/nc/apps/memories/api/video/transcode/aerialviews/42/index.m3u8",
            request(video = true).toString(),
        )
        assertEquals(
            "https://cloud.example/nc/apps/memories/api/stream/42",
            request(video = true, videos = NCMemoriesVideoType.ORIGINAL).toString(),
        )
    }
}
