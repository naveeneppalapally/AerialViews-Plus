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
