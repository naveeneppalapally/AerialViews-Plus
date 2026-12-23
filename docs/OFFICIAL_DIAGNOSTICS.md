# Official GitHub diagnostics

Ordinary builds need no Firebase configuration. The Google Services and Crashlytics
build plugins are applied only when the candidate build supplies a commit.
Keep every google-services.json out of Git, including the old app-level file.

## Before the first candidate with this change

In the protected release-signing environment, provide AVP_FIREBASE_JSON as
the raw JSON for the aerialviews-plus project and com.naveen.aerialviewsplus
Android registration. Use the existing Firebase client configuration. This is
separate from the signing key. Leave signing materials unchanged.

The candidate workflow checks the project and Android client before planning a
version and writes the file only to app/src/githubRelease/google-services.json
on the runner. If the input is missing or invalid, fix the configuration before
continuing. Ordinary CI needs no environment secrets. The release build uses
the checked-out GitHub SHA and retains Crashlytics mapping generation.

## Runtime checks

The manifest removes Firebase auto-initialization. The application checks for
a non-test GitHub release, the production package, a full build commit and one
current signing certificate matching expectedSignerSha256 in version.properties.
Only then can it initialize the expected Firebase project and enable collection.
Debug playback diagnostics stay in local logs. Other distribution channels,
including beta and Google Play, do not send diagnostics with this policy.

On the next authorized candidate, verify the APK certificate and check that the
first natural Crashlytics event carries official_version, official_code,
source_commit and distribution. A startup crash before initialization may lack
metadata or go unreported. No synthetic production event is required.

Client configuration is distributed inside official APKs and exists in old
source history. These checks prevent accidental submissions by ordinary source
builds. They cannot authenticate events on the server, stop modified clients
that bypass the checks, or change the behavior of existing installations.

## Distribution decisions before release

Crash/ANR and bounded playback failure reports share the crash control. The existing official GitHub default is enabled; pass `-PofficialCrashDefaultOn=false` when prior opt-in is required. Both policies respect an explicit saved choice and neither interrupts startup or guesses jurisdiction from locale, IP or an identifier. Usage/Performance is separately opt-in for every build; advertising remains disabled. If the appropriate rule for a distribution is unresolved, use opt-in or hold that distribution pending review. Do not assume crash SDK identifiers, analytics storage, or optional diagnostics are automatically exempt. See the [CNIL mobile application recommendations](https://www.cnil.fr/sites/cnil/files/2025-05/recommendation-mobiles-app.pdf) and [ICO storage/access rules and exceptions](https://ico.org.uk/for-organisations/direct-marketing-and-privacy-and-electronic-communications/guidance-on-the-use-of-storage-and-access-technologies/what-are-the-exceptions/). Which rules apply is a publisher decision, not a conclusion based on a device location. The existing protected candidate workflow does not expose the `officialCrashDefaultOn` property as an input; absent that property, the existing default is enabled. If prior consent is required or the global distribution basis is uncertain, review an explicit candidate-workflow policy change before any release. Do not assume a per-market setting can be selected after a single global APK is published.

Automatic HTTP bytecode instrumentation is not applied. No raw throwables, messages or arbitrary keys from playback enter the custom reporter. The reporter uses distinct bounded exception creation sites; the Firebase console ultimately determines issue/variant grouping. Context is scoped to one event; only fixed build metadata is global. The finite per-process budget leaves space for severe failures under [Crashlytics nonfatal and custom-key limits](https://firebase.google.com/docs/crashlytics/android/customize-crash-reports). A restart resets the budget; there is no persistent playback-event history. The [SDK opt-out API](https://firebase.google.com/docs/reference/android/com/google/firebase/crashlytics/FirebaseCrashlytics) does not retract reports already submitted.

Before opening Firebase after an opt-out, the app checks a private, one-bit fence set with the user's explicit usage opt-in. If a prior optional SDK shutdown failed or was interrupted, its persistent override might predate application initialization. On a cold start it is safer not to open Firebase (even for crash-only reports) than to risk sending usage data without permission. Clearing that fence records only that all local SDK setters returned, not that a provider acknowledged deletion or cancelled an in-flight request. If the user later explicitly opts in again, normal configuration can resume. Public v1.5.2 did not set runtime Analytics/Performance collection overrides; the app cannot establish state written by an unknown build or guarantee cancellation of in-flight SDK requests.

## Evidence boundaries

A resolution bucket describes the measured input format, not perceptual picture quality. Severe quality reports require actual playback, a known compatible adaptive group, a sustained deficit and repeated fresh, attributable video-segment load evidence with headroom; a fixed or unknown stream cannot establish an adaptive defect. The BANDWIDTH bucket now describes completed video-only HTTP segment bytes divided by end-to-end load duration, not the shared Media3 bandwidth meter, line speed or an ISP/CDN/upstream diagnosis. Unclassified/progressive, audio, manifest, muxed, stale or overlapping transfers cannot establish a degradation claim. Missing attributable evidence is UNKNOWN. A bare HTTP 403 stays HTTP_403, a cached restriction cooldown is not a new HTTP response, and suspected API-response changes are parser symptoms, not proof of a platform change. Recovery counters require observed first-frame and progress evidence and do not establish rendering inside Projectivy. Rejected catalog rollbacks are deliberately local-only when the existing generation remains valid; no catalog removal is triggered by diagnostics. No memory callback alone proves OOM or a leak.


A rejected YouTube rendition is marked `EXPIRED_STREAM_URL` only for a typed 403/410 on the exact selected audio or video request, with a single declared expiry in the HTTPS Googlevideo playback URL's signed fields and an HTTP response date consistent with the device clock (within five minutes). Both clocks must be past the deadline. This means that the selected link was past its advertised deadline, not that expiry caused the rejection or that a signature was independently authenticated. The app does not use the cache's fixed reuse lifetime, a player retry, or a successful refresh as expiry proof. Missing evidence, unrecognized URL formats, manifest segments and ambiguous responses retain their ordinary classification. No URL, signature, header or expiry timestamp is reported.

Only a canonical HTTP response date (IMF-fixdate) qualifies. Media3 identifies its requested rendition here, not the final endpoint after redirects.
