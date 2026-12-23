# AerialViews+ privacy policy

Updated 23 December 2026

## Diagnostics and usage

Only the officially signed GitHub release of AerialViews+ can send these diagnostics to Google Firebase. Ordinary source builds, debug builds and other distributions do not. The F-Droid build excludes the Firebase SDKs.

**Your choice.** Go to **Settings → Advanced → Share crash and playback reports**. Crash reporting is normally on in the official release; a distribution configured for prior consent starts off instead. You can use the app without reporting. **Share usage and performance metrics** is a separate switch, off until you choose it. Switching crash reporting off turns off both. These choices stay on the installation across in-place updates and are not included in settings exports. There is no location or IP lookup to choose a default.

* **Automatic crashes and hangs:** Crashlytics can receive stack traces, exception messages, app and Android versions, device information and installation identifiers. These are not anonymous reports. Diagnostic build labels identify the app version, build commit, distribution and extractor version.
* **Selected playback failures:** A synthetic error contains a fixed category and only the relevant bounded fields. Examples include extraction stage and response category, network transport and rough throughput, quality and codec ranges, observed buffering, a retry or fallback action and a confirmed recovery category. Start, error and recovery totals and average startup time can accompany an error only for the current uninterrupted reporting period. Turning reporting off discards its counters and prevents partial startups or recoveries from carrying over. Toggling the setting does not reset reporting limits. A playback warning is not proof that a video was removed, an address was blocked or a device ran out of memory. Projectivy diagnostics cover only work AerialViews+ performs, not playback inside another launcher.
* **Optional usage and performance:** If enabled, Firebase Analytics can receive settings screen names and standard app-usage events; Performance Monitoring can receive app/session timing. Google may use installation IDs and infer a country from the network connection. Advertising storage, ad user data and ad personalization are disabled. The app does not instrument HTTP requests for Firebase Performance or send media/server URL traces.
* **Limits:** Each monitored failure group is limited to one nonfatal report per hour per app process (separate codec groups for decoder failures). Each process can submit at most eight. At most four can be medium priority and at most two medium-priority reports can be sent in a rolling minute. These limits apply to custom nonfatals, not automatic fatal crash/ANR reports. Nothing is sent for routine playback progress.

Custom playback reports do not include media titles, video or channel IDs, viewing history, individual media timestamps, URLs, file paths, server settings, SSIDs, IP addresses, tokens, request headers or raw exception messages. No hashing of identifiers, screenshots, recordings, speed tests or additional media downloads are used. These exclusions describe our custom fields; standard crash exception data and Firebase's connection metadata are separate.

Turning reporting off immediately stops new custom reports; restart the app to stop automatic SDK crash collection completely. The app asks Crashlytics to delete unsent reports when collection is disabled. If a previous shutdown of optional usage collection was interrupted, all reporting stays paused on a cold start rather than risk sending usage data. Disabling does not recall reports already uploaded or in flight, and cannot guarantee removal of previously queued SDK data.

## Services and data handling

Google processes Firebase data for the project. The maintainer can review individual error events and aggregate statistics. See [Firebase privacy and retention details](https://firebase.google.com/support/privacy), [Firebase Android data disclosures](https://firebase.google.com/docs/android/play-data-disclosure) and [Google Analytics for Firebase](https://firebase.google.com/policies/analytics).

When you use online media, weather, update checks or a server you configure, the app contacts the relevant service. That service receives your network request and IP address and may receive information needed for the feature, such as a selected location for weather or a media request. Its own privacy policy applies.

## Questions and updates

For general questions, use the [AerialViews+ project page](https://github.com/naveeneppalapally/AerialViews-Plus). Public posts are visible to others. Keep credentials, private server addresses, media links and unredacted logs out of them.

Changes to this policy will appear on this page with an updated date.
