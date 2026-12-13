# AerialViews+ privacy policy

Updated 13 December 2026

## Diagnostics and usage

The GitHub release of AerialViews+ enables Google Firebase Crashlytics, Analytics and Performance Monitoring by default. These services help the maintainer find playback problems, understand which settings people use and identify slow network requests. The F-Droid build excludes the Firebase SDKs.

* **Crashlytics** can receive crash reports, app hangs and selected errors that the app recovers from. Reports can include stack traces, exception messages, app and Android versions, device information and installation identifiers. These identifiers help distinguish affected installations.
* **Playback diagnostics** add a fixed error category and, for decoder failures, a codec label. They also include counts of playback starts, errors and recoveries and the average startup time for the current app process. The app limits each category to one report per hour per process, with separate limits for each decoder codec. Restarting the process resets those limits.
* **Analytics** can receive app usage events, including the names of settings screens you open. The GitHub build removes advertising ID permissions and disables advertising storage, ad user data and ad personalization by default.
* **Performance Monitoring** can collect startup and network timing, response codes, request sizes and URL patterns. Google uses installation identifiers and can estimate the country of a performance event from its IP address.

The custom playback fields exclude media titles, URLs, file paths, video IDs, credentials and original exception text. The playback watchdog checks timing and frame counters without capturing screenshots or recording audio or video. Standard crash reports and network performance data are separate from those custom fields.

## Services and data handling

Google processes Firebase data for the project. The maintainer can review individual error events and aggregate statistics. See [Firebase privacy and retention details](https://firebase.google.com/support/privacy), [Performance Monitoring network traces](https://firebase.google.com/docs/perf-mon/network-traces) and [Google Analytics for Firebase](https://firebase.google.com/policies/analytics).

When you use online media, weather, update checks or a server you configure, the app contacts the relevant service. That service receives your network request and IP address and may receive information needed for the feature, such as a selected location for weather or a media request. Its own privacy policy applies.

## Questions and updates

For general questions, use the [AerialViews+ project page](https://github.com/naveeneppalapally/AerialViews-Plus). Public posts are visible to others. Keep credentials, private server addresses, media links and unredacted logs out of them.

Changes to this policy will appear on this page with an updated date.
