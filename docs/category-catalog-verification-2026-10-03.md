# Category filters and live catalog capacity: 2026-10-03

The eight settings switches now filter explicit catalog themes/tags, using OR semantics without duplicating segments. The original preference keys, default enabled values, titles and descriptions are retained. Nature/Forest matches Nature, Ocean/Beach matches Ocean, and Snow/Mountains matches Winter. ANIMALS, DRONE and WEATHER are supported consistently by the cloud contracts, audit schema and Android parser. Existing entries have not been assigned new visual tags.

The old category-change flow deleted/refilled a device search cache and displayed its row count. Settings now reads the checksum-validated catalog and calculates total interval duration, segment count and category-enabled duration. Total/category capacity is independent of watch reservations and the narrower theme selector. Playback still enforces both those additional filters. Catalog admission is rechecked when reserving a segment, so a previously selected city clip cannot bypass a subsequently disabled Cities switch.

The currently bundled 48 legacy windows total 655,265,000 ms, or 182.0180556 nominal hours. The default summary displays `Total: 182.0 hours (48 segments) • 182.0 hours enabled`. These are catalog duration measurements, not new exceptional-footage approvals. Legacy provisional/review evidence remains intact. OTHER is included with all switches enabled; partial selection requires an explicit category match. Categories without tagged footage can have zero available hours.

Settings observes committed category preferences and catalog manifest changes only while visible. Initial directory installation, atomic manifest promotion, whole-directory replacement, screen recreation and checksum-failure recovery were exercised. Invalid generations produce an unavailable state and recover when a valid manifest arrives. Refresh Now reloads local catalog data. Startup/periodic search workers are retired, old queued workers use the local catalog implementation, and production legacy refresh paths cannot search or erase/refill their cache. NewPipe remains available for on-demand playback stream extraction.

## Verification results

- `testGithubDebugUnitTest`: 408 tests passed, zero failures/errors/skips. New checks cover each of the eight categories, all/none selection, Cities exclusion, co-primary OR matching, interval-based hours, multiple islands of one source and production refresh preservation without extraction.
- `assembleGithubDebug`: passed.
- `assembleGithubDebugAndroidTest`: passed.
- Disposable Android 34 TV emulator: 8 instrumentation tests passed in 14.223 seconds. The two new settings tests cover all labels/descriptions, persisted toggles, immediate playlist exclusion, live hours during installation/replacement, corrupted-checksum recovery, recreation, all-disabled exhaustion and history-independent capacity. Six retained catalog/history tests also passed.
- Python metadata factory: 17 tests passed. This includes category-tag publication round trips and both audit theme enums matching the shared contract.
- Python curation v2: 34 tests passed.
- Built APK catalog: 48 entries; exact JSON/gzip/evidence SHA-256 and decompression parity verified; root interchange JSON matches authoritative generation; no raw MP4 assets.
- CPU factory bundle prepared with `scripts/push_kaggle_curation.py --dry-run`. No dispatch, Gemini request, live publication or account change.
- `git diff --check`: passed. Pre-existing uncommitted work retained; turn-start relevant files also copied into the ignored release-review directory.

The new production-refresh test initially used a virtual-time timeout while real I/O ran on another dispatcher. It was corrected to use a real-time deadline; the complete final suite passed. The failure log is retained under release-review.

## Local review artifacts

- `release-review/AerialViewsPlus-catalog-categories-1.3-debug.apk`
- `release-review/AerialViewsPlus-catalog-categories-androidTest.apk`
- `release-review/aerialviews-category-catalog-cpu-next.zip`
- `release-review/category-counter-final-build.log`
- `release-review/category-counter-android-tv-tests.log`
- `docs/category-catalog-verification-2026-10-03.json`: counts, APK checksum and bundled generation identity.

Install the reviewed app APK on the intended TV only as a separate authorized deployment step. Open Sources, then Curated YouTube videos, and check the eight switches and capacity summary. New catalogs still arrive by APK updates or complete checksum-valid generation installation into `filesDir/youtube_catalog`; no production remote catalog endpoint is configured. Stage generation/evidence files before atomic `current.json` promotion. Settings updates without reopening after that installation. The operating guide describes category semantics and the remaining real-footage/physical-TV release gates.

These software and synthetic emulator checks establish filtering, accounting and refresh behavior. They do not establish newly discovered pristine hours or real TV/Projectivy rendering quality.
