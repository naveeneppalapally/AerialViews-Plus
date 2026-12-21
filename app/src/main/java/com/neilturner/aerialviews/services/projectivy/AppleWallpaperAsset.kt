package com.neilturner.aerialviews.services.projectivy

/** This private namespace represents Apple catalog movies, not URLs supplied by a ContentResolver caller. */
internal object AppleWallpaperAsset {
    private const val ORIGIN = "https://sylvan.apple.com"
    private const val LEGACY_ORIGIN = "http://sylvan.apple.com"
    private val movie = Regex("""/itunes-assets/(?:[A-Za-z0-9_-][A-Za-z0-9._-]*/)+[A-Za-z0-9_-][A-Za-z0-9._-]*\.mov""")

    fun wallpaper(
        source: String,
        authority: String,
        seekable: Boolean,
    ): String? {
        val path =
            when {
                source.startsWith("$ORIGIN/") -> source.removePrefix(ORIGIN)
                source.startsWith("$LEGACY_ORIGIN/") -> source.removePrefix(LEGACY_ORIGIN)
                else -> return null
            }
        if (!movie.matches(path)) return null
        return if (seekable) "content://$authority$path" else ORIGIN + path
    }

    fun resolve(
        uri: String,
        authority: String,
        bundled: Set<String>,
    ): String? {
        val prefix = "content://$authority"
        if (!uri.startsWith("$prefix/itunes-assets/")) return null
        val path = uri.removePrefix(prefix)
        return (ORIGIN + path).takeIf { movie.matches(path) && it in bundled }
    }
}
