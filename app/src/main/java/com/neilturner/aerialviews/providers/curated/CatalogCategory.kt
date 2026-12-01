package com.neilturner.aerialviews.providers.curated

enum class CatalogCategory(
    val preferenceKey: String,
    val tags: Set<String>,
) {
    NATURE("yt_category_nature", setOf("NATURE", "FOREST")),
    ANIMALS("yt_category_animals", setOf("ANIMALS")),
    DRONE("yt_category_drone", setOf("DRONE")),
    OCEAN("yt_category_ocean", setOf("OCEAN_BEACH")),
    SPACE("yt_category_space", setOf("SPACE")),
    CITIES("yt_category_cities", setOf("CITIES")),
    WEATHER("yt_category_weather", setOf("WEATHER")),
    WINTER("yt_category_winter", setOf("SNOW_MOUNTAINS")),
}
