package com.neilturner.aerialviews.models.prefs

import com.chibatching.kotpref.KotprefModel

object UpdatePrefs : KotprefModel() {
    override val kotprefName = "${context.packageName}_preferences"

    var homeUpdatePromptDismissedTag by stringPref("", "home_update_prompt_dismissed_tag")
    var activeUpdateDownloadId by longPref(-1L, "active_update_download_id")
    var activeUpdateTagName by stringPref("", "active_update_tag_name")
    var activeUpdateDownloadUrl by stringPref("", "active_update_download_url")
    var activeUpdateReleaseNotes by stringPref("", "active_update_release_notes")
    var installerLaunchedForDownloadId by longPref(-1L, "installer_launched_for_download_id")
}
