# AerialViews+

[![Latest GitHub release](https://img.shields.io/github/v/release/naveeneppalapally/AerialViews-Plus.svg?logo=github&label=GitHub&cacheSeconds=3600)](https://github.com/naveeneppalapally/AerialViews-Plus/releases/latest)
[![GitHub Downloads](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2Fnaveeneppalapally%2FAerialViews-Plus%2Fstats%2Fapk-downloads.json&query=%24.apkDownloads&label=Downloads&color=blue&logo=github)](https://github.com/naveeneppalapally/AerialViews-Plus/releases/latest)
[![License](https://img.shields.io/:license-gpl%20v3-lightgrey.svg?style=flat)](https://raw.githubusercontent.com/naveeneppalapally/AerialViews-Plus/main/LICENSE)
[![API](https://img.shields.io/badge/API-24%2B-lightgrey.svg?style=flat)](https://android-arsenal.com/api?level=24)
[![Catalog Videos](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2Fnaveeneppalapally%2FAerialViews-Plus%2Fmain%2Fapp%2Fsrc%2Fmain%2Fassets%2Fyoutube_catalog%2Fcurrent.json&query=%24.videos&label=Videos&color=blue)](app/src/main/assets/youtube_catalog/catalog.json)
[![Catalog Segments](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2Fnaveeneppalapally%2FAerialViews-Plus%2Fmain%2Fapp%2Fsrc%2Fmain%2Fassets%2Fyoutube_catalog%2Fcurrent.json&query=%24.entries&label=Segments&color=brightgreen)](app/src/main/assets/youtube_catalog/catalog.json)
[![Catalog Hours](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2Fnaveeneppalapally%2FAerialViews-Plus%2Fmain%2Fapp%2Fsrc%2Fmain%2Fassets%2Fyoutube_catalog%2Fcurrent.json&query=%24.hours&suffix=%2B%20hrs&label=Hours&color=orange)](app/src/main/assets/youtube_catalog/catalog.json)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-support-FFDD00?logo=buy-me-a-coffee&logoColor=black)](https://buymeacoffee.com/naveeneppalapally)

A fork of [AerialViews](https://github.com/theothernt/AerialViews) maintained by Naveen Eppalapally that adds YouTube as a native video source. Plays <!-- CATALOG_HOURS -->994+<!-- /CATALOG_HOURS --> hours of reviewed nature, aerial, and ambient clips from YouTube directly on your Android TV. No YouTube API key, account, or server required.

## Everything from AerialViews

- 4K Dolby Vision (HDR) videos if your TV supports it
- Over 250 videos from Apple, Amazon, Jetson Creative and Robin Fourcade
- USB, Immich, Samba, WebDAV, and custom feed support
- Clock, date, location, now playing, and custom text overlays
- Burn-in protection by alternating overlay positions
- Playlist controls, shuffle, skip, and media length limits
- Refresh rate switching for 24fps and 50fps content
- Message overlay API for LAN-based integrations

## New in this fork

- Curated YouTube catalog (<!-- CATALOG_COUNTS -->`771` videos / `1,195`<!-- /CATALOG_COUNTS --> scene-tagged segments) with trimmed intros and outros (new videos and hours are added regularly)
- Verified-only playback, 9 scenery categories (plus Other), and a queue that cycles by default
- Automatic GitHub catalog updates (new catalog additions sync in-app without needing an APK update) and on-device stream resolution with NewPipeExtractor v0.27.1
- Mixed playlists with other enabled sources and Projectivy Launcher integration

## A note on YouTube video quality

The app targets 2160p on 4K displays and 1080p on 1080p displays. If a clip occasionally looks soft or lower quality, it is usually due to one of these reasons:

- **Wi-Fi speed:** Playback may step down briefly if your connection slows down, then sharpen back up.
- **YouTube compression and HDR:** Some uploads are compressed more heavily by YouTube, or only carry their sharpest 4K stream when **HDR** is turned on.
- **TV support and Projectivy mode:** Some TVs fall back to 1080p/720p on certain YouTube streams, and Projectivy wallpaper mode can occasionally get lower-bitrate streams from YouTube than the built-in screensaver.
- **Shared ISP / CGNAT limits:** Many home ISPs share one public IP across multiple customers (CGNAT). YouTube may temporarily rate-limit higher-quality streams on a shared IP or after lots of rapid skips.

**Quick tips:** On a 4K TV, check **Media Sources -> YouTube** to make sure **2160p** (and **HDR**, if your TV supports it) is enabled, press **Right** on your remote to skip any softer clip, or wait a bit / restart your router if your IP is temporarily throttled.

## Installation

Officially signed GitHub builds can send crash, app-hang and limited playback failure reports to Firebase. Change this in **Settings → Advanced → Share crash and playback reports**. Usage and performance metrics are a separate opt-in. Other builds do not send these diagnostics. See the [privacy policy](docs/privacy/index.md).

1. Download the latest APK from the [Releases tab](https://github.com/naveeneppalapally/AerialViews-Plus/releases/latest)
2. On your Android TV, enable `Install unknown apps` in Settings
3. Transfer the APK to your TV and install it with a file manager

> Play Protect may show a warning during install. Tap **Install anyway**. This is normal for all sideloaded apps. Source code is fully open above.
>
> **Upgrading from v1.0.0?** Uninstall `v1.0.0` first before installing `v1.5.0+` (`v1.0.0` used a temporary signing key, so `v1.5.0+` cannot install over it). Starting from `v1.5.0`, future releases update directly inside the app.

This fork is distributed through GitHub Releases.

## How to set AerialViews+ as the default screensaver

> These setup instructions are taken directly from the original
> [AerialViews](https://github.com/theothernt/AerialViews) by
> [Neil Turner](https://github.com/theothernt) and are reproduced
> here with credit and thanks. The steps are identical for this fork.

Since 2023, most devices running Google TV (Android TV 12 or later) have no interface to change the screensaver to a third-party app. This includes:

- Chromecast with Google TV, Google TV Streamer
- Recent MECOOL devices
- Recent TCL, Philips, and Sony TVs
- onn. Google TV devices (excluding the 2021 model)
- Fire TV (does not work with Fire OS 8.1 and above)

It can still be done using ADB commands. The steps are:

1. Enable Developer mode and USB debugging on your TV
2. Find the IP address of your TV
3. Connect from your phone, Mac, or PC
4. Run two ADB commands to set AerialViews+ as the screensaver

Full instructions are below. Click or tap each section to expand.

Another option is the [TDUK Screensaver Manager](https://play.google.com/store/apps/details?id=com.tduk.scrmgr) app, which handles this without ADB commands.

<details>
<summary>Enable Developer Mode on Android/Google TV</summary>
&nbsp;

Navigate to Settings, then the About screen. Depending on your device:

`Settings > System > About` or `Settings > Device Preferences > About`

Scroll to **Build** and select it several times until you see "You are now a developer!"

Return to Settings and find the newly enabled **Developer options** page. Enable **USB debugging**.

Then find the IP address of your device in `Settings > Network & Internet`.
</details>

<details>
<summary>Enable Developer Mode on Fire Stick/TV</summary>
&nbsp;

Open **Settings**, then go to **My Fire TV > About**.

Highlight your device name and press the action button seven times until you see "You are now a developer".

Go to **Developer Options** and enable **ADB debugging**.

Find your IP address at **About > Network**.
</details>

<details>
<summary>Allow Auto Launch on TCL TVs</summary>
&nbsp;

TCL TVs with Google TV require an extra Auto Launch permission, otherwise the screensaver cannot start automatically.

1. Open the **Safety Guard** app on your TV
2. Go to `Permission Shield > Auto Launch Permission`
3. Set **Auto manager** at the top to `Closed`
4. Find **AerialViews+** and set it to `Opened`

If Safety Guard is not on your TV, use this ADB command instead.

Android below v14:
```sh
appops set com.naveen.aerialviewsplus APP_AUTO_START allow
```

Android v14 and above:
```sh
appops set com.naveen.aerialviewsplus AUTO_START allow
```
</details>

<details>
<summary>TCL troubleshooting: screensaver not triggering automatically</summary>
&nbsp;

If AerialViews+ does not trigger automatically on a TCL Android TV, first re-enable the app package. In tested cases, this alone restored normal screensaver behavior.

```sh
adb shell pm enable com.naveen.aerialviewsplus
```

Optional checks if you still have issues:

```sh
adb shell pm list packages -d | grep naveen
adb shell settings get secure screensaver_components
```

If the issue persists, apply the Auto Launch permission steps in the TCL section above.
</details>

<details>
<summary>Connect using an iPhone</summary>
&nbsp;

Download [iSH Shell](https://ish.app/) from the App Store (free), then install ADB:

```sh
apk update
apk add android-tools
```

Verify it works:
```sh
adb version
```
</details>

<details>
<summary>Connect using an Android phone</summary>
&nbsp;

Download [Termux](https://play.google.com/store/apps/details?id=com.termux) from the Play Store (free), then install ADB:

```sh
pkg update
pkg install android-tools
```

Verify it works:
```sh
adb version
```
</details>

<details>
<summary>Connect using a Mac</summary>
&nbsp;

Download [SDK Platform Tools](https://developer.android.com/studio/releases/platform-tools) for Mac, extract the ZIP, then open Terminal in that folder.

Verify it works:
```sh
adb version
```
</details>

<details>
<summary>Connect using a PC</summary>
&nbsp;

Download [SDK Platform Tools](https://developer.android.com/studio/releases/platform-tools) for Windows, extract the ZIP, then open Command Prompt in that folder.

Verify it works:
```sh
adb version
```
</details>

<details>
<summary>ADB command - set AerialViews+ as the screensaver</summary>
&nbsp;

Connect to your TV over the network:
```sh
adb connect [your TV IP address]
```

Then run:
```sh
settings put secure screensaver_components com.naveen.aerialviewsplus/.ui.screensaver.DreamActivity
settings put secure screensaver_enabled 1
```

To confirm it worked:
```sh
settings get secure screensaver_components
```

You should see:
```
com.naveen.aerialviewsplus/.ui.screensaver.DreamActivity
```
</details>

<details>
<summary>ADB command - extra steps for Fire TV and Fire OS 7.6.x</summary>
&nbsp;

```sh
settings put secure screensaver_default_component com.naveen.aerialviewsplus/.ui.screensaver.DreamActivity
settings put secure contextual_screen_off_timeout 300000
settings put secure screensaver_enabled 1
```
</details>

<details>
<summary>ADB command - extra steps for Fire TV and Fire OS 8.1.x</summary>
&nbsp;

Fire OS 8.x has a built-in Ambient Experience that must be disabled first:

```sh
settings put secure amazon_ambient_enabled 0
```

Reboot your Fire TV, then set AerialViews+ as the screensaver using the commands above.
</details>

<details>
<summary>ADB command - change the screensaver timeout</summary>
&nbsp;

The value is in milliseconds. 5 minutes is 300000, 10 minutes is 600000.

```sh
settings put system screen_off_timeout 600000
```

:information_source: On Google TV devices running Android TV 12 or later, the minimum is 6 minutes (360000). Lower values will not work.

:information_source: If you use Projectivy Launcher, disable `Projectivy Launcher > Power > Enable internal idle detection`.
</details>

<details>
<summary>How to revert to the default screensaver</summary>
&nbsp;

To restore the default Google TV screensaver:
```sh
settings put secure screensaver_components com.google.android.apps.tv.dreamx/.service.Backdrop
```

To restore the default Fire TV screensaver:
```sh
settings put secure screensaver_components com.amazon.bueller.photos/.daydream.ScreenSaverService
```

To restore the older Android TV backdrop screensaver:
```sh
settings put secure screensaver_components com.google.android.backdrop/.Backdrop
```
</details>

<details>
<summary>Use the TDUK Screensaver Manager app</summary>
&nbsp;

The [TDUK Screensaver Manager](https://play.google.com/store/apps/details?id=com.tduk.scrmgr) is a paid app (around $2) that lets you change the screensaver using a simple on-screen interface instead of ADB commands.

Enable Developer Mode and USB/Network Debugging first. Instructions are above.

:information_source: This app does not work on recent Fire TV devices.
</details>

## How YouTube works

The app includes a catalog of curated YouTube clips. Enable **Verified segments only** to limit playback to reviewed or audit-approved footage. The default queue starts another cycle after the eligible segments have played. Enable **Strict no-repeat mode** to keep watched segments excluded.

New reviewed YouTube videos and hours are added to the catalog regularly. The app checks GitHub for catalog updates automatically (and **Refresh Now** checks on demand) so new clips appear without needing an APK update. Each update includes a manifest, segment bounds, and review evidence, and the app verifies hashes before replacing its local catalog (a failed update leaves the current catalog intact).

NewPipeExtractor resolves streams when needed. Temporary extraction failures are retried. Repeated failures trigger a cooldown, and mixed playlists can continue with other enabled sources.

## Maintaining the catalog

For local review, install FFmpeg and the Python packages `yt-dlp`, `numpy`, and `Pillow`. Run `python3 scripts/local_cpu_audit.py` to capture previews and source-level checks. Then run `python3 scripts/refine_clean_catalog.py` to refine the windows for visually selected sources. Both helpers accept `--catalog` and write their results under `curation_output/local_audit/`. Review the output before publishing a catalog generation.

## FAQ

<details>
<summary>YouTube stopped working suddenly</summary>
&nbsp;

NewPipe Extractor occasionally breaks when YouTube updates its internal API. Open an issue on this repo with your device model and Android version.

YouTube can also temporarily block or throttle streams on shared ISP (CGNAT) or VPN IP addresses. Waiting a short while, restarting your router, or turning off a VPN usually clears it, while Apple and Amazon sources keep playing in the meantime.

Check [NewPipe Extractor releases](https://github.com/TeamNewPipe/NewPipeExtractor/releases) to see if a newer version is available.
</details>

<details>
<summary>Some videos are skipped</summary>
&nbsp;

Videos may be skipped because of age restrictions, regional blocks, deleted uploads, or unavailable stream quality. The app moves on to the next video automatically.
</details>

<details>
<summary>Weather and location overlays are not working</summary>
&nbsp;

Weather overlays use OpenWeather data and require the overlay to be assigned to a visible slot in Settings. If the slot is not assigned, weather data fetches correctly but nothing appears on screen.

Location lookup falls back to Android Geocoder when network lookups fail. If location naming fails entirely, the overlay slot will be blank rather than showing an error.
</details>

<details>
<summary>Can I use this on Nvidia Shield?</summary>
&nbsp;

Yes. Go to `Settings > Device Preferences > Screen saver` and select AerialViews+.
</details>

<details>
<summary>Why is this not on the Play Store?</summary>
&nbsp;

The original AerialViews license prohibits any fork from being uploaded to the Play Store. Sideloading is the only option.
</details>

<details>
<summary>Does this replace AerialViews or work alongside it?</summary>
&nbsp;

It installs alongside the original AerialViews app (`com.naveen.aerialviewsplus` uses its own package ID and Projectivy plugin ID), so both can stay installed at the same time. All original AerialViews features are included in this fork.
</details>

<details>
<summary>Play Protect shows a warning during install</summary>
&nbsp;

This is normal for any app not distributed through the Play Store. Tap **Install anyway**. The source code is fully open on this page if you want to review it.
</details>

## Message API

Aerial Views includes a built-in HTTP API that allows you to display custom messages on your TV from any device on your network. This is useful for showing notifications, status updates, or integrating with home automation systems.

<details>
<summary>Enabling the Message API</summary>
&nbsp;

1. Navigate to `Settings > Overlays > Message Overlay`
2. Enable **Message API** and configure the port (default: `8081`)
3. Take note of the IP address listed on the screen

</details>

<details>
<summary>API Endpoints</summary>

#### Check API Status

Verify the API is running:

```bash
curl http://<tv-ip-address>:8081/status
```

**Response:**
```
Aerial Views message API is running
```

#### Send a Message

Display a message on the screen:

```bash
curl -X POST http://<tv-ip-address>:8081/message/1 \
  -H "Content-Type: application/json" \
  -d '{
    "text": "Hello World!",
    "duration": 5,
    "textSize": 18,
    "textWeight": 300
  }'
```

**Request Parameters:**

| Parameter    | Type    | Required | Description                                                   |
|--------------|---------|----------|---------------------------------------------------------------|
| `text`       | string  | Yes      | The message text to display (empty string clears the message) |
| `duration`   | integer | No       | Auto-clear message after N seconds                            |
| `textSize`   | integer | No       | Font size in sp (default: 18)                                 |
| `textWeight` | integer | No       | Font weight 100-900 (default: 300)                            |

**Response (Success):**
```json
{
  "success": true,
  "message": "Message 1 processed successfully"
}
```

**Response (Error):**
```json
{
  "success": false,
  "error": "Invalid textSize value: 50. Valid values are: [12, 14, 16, 18, 20, 22, 24]"
}
```

#### Clear a Message

Clear the message by sending an empty text:

```bash
curl -X POST http://<tv-ip-address>:8081/message/1 \
  -H "Content-Type: application/json" \
  -d '{"text": ""}'
```

</details>

<details>
<summary>Examples</summary>
&nbsp;

**Python:**
```python
import urllib.request
import json

url = "http://192.168.1.100:8081/message/1"
data = {
    "text": "Welcome Home!",
    "duration": 10
}
req = urllib.request.Request(
    url,
    data=json.dumps(data).encode("utf-8"),
    method="POST",
    headers={"Content-Type": "application/json"}
)
with urllib.request.urlopen(req) as response:
    print(response.read().decode("utf-8"))
```

**Node.js:**
```javascript
fetch('http://192.168.1.100:8081/message/1', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
        text: 'Doorbell pressed!',
        duration: 5
    })
})
.then(res => res.json())
.then(console.log);
```

**Home Assistant (REST Command):**
```yaml
rest_command:
  aerial_views_message:
    url: "http://192.168.1.100:8081/message/1"
    method: "post"
    content_type: "application/json"
    payload: '{"text": "{{ message }}", "duration": {{ duration | default(5) }} }'
```

**Bash/Shell:**
```bash
#!/bin/bash
TV_IP="192.168.1.100"
MESSAGE="Meeting starts in 5 minutes"

curl -X POST "http://$TV_IP:8081/message/1" \
  -H "Content-Type: application/json" \
  -d "{\"text\": \"$MESSAGE\", \"duration\": 10}"
```

</details>

<details>
<summary>Notes</summary>
&nbsp;

- Message number (`1` in `/message/1`) refers to the overlay slot (1-4 available)
- If `duration` is specified, the message auto-clears after that many seconds
- Valid `textSize` values: `[12, 14, 16, 18, 20, 22, 24]`
- Valid `textWeight` values: `[100, 200, 300, 400, 500, 600, 700, 800, 900]`

</details>

## Custom feeds

Aerial Views supports adding custom media feeds, allowing you to stream your own videos, expansion packs, or simple media lists from third-party providers.

<details>
<summary>JSON Feed (entries.json)</summary>
&nbsp;

The app supports the "community" video format, which is a JSON file (typically named `entries.json`) containing metadata and URLs for different video qualities.

**Example `entries.json`:**

```json
{
  "assets": [
    {
      "id": "sunset_beach",
      "accessibilityLabel": "Beautiful sunset over a tropical beach",
      "type": "aerial",
      "timeOfDay": "sunset",
      "url-1080-SDR": "https://example.com/videos/sunset_1080p.mp4",
      "url-4K-SDR": "https://example.com/videos/sunset_4k.mp4",
      "url-4K-HDR": "https://example.com/videos/sunset_4k_hdr.mp4",
      "url-audio": "https://example.com/videos/sunset_audio.m4a",
      "pointsOfInterest": {
        "0": "The setting sun",
        "30": "Palm trees swaying in the breeze"
      }
    }
  ]
}
```

**Video URL fields**

Each entry can provide one or more video URLs. The **Video quality** setting for custom feeds decides which one is played:

| Video quality setting | Field used      | Fallback if field is missing or empty |
|-----------------------|-----------------|---------------------------------------|
| 1080p H.264           | `url-1080-H264` | -                                     |
| 1080p HEVC            | `url-1080-SDR`  | -                                     |
| 1080p HDR             | `url-1080-HDR`  | `url-1080-SDR`                        |
| 4K HEVC               | `url-4K-SDR`    | -                                     |
| 4K HDR                | `url-4K-HDR`    | `url-4K-SDR`                          |

Not every video in a feed needs an HDR version. When an HDR quality is selected, entries without an HDR URL play their SDR version at the same resolution. HDR playback depends on your TV and device supporting the video's HDR format (see the FAQ about HDR videos).

**Separate audio track (`url-audio`)**

The optional `url-audio` field is for videos where the picture and sound are stored as separate files (DASH-style streams from some providers). Aerial Views plays the audio file in sync with whichever video URL was chosen, at any quality.

* The audio file is only downloaded when **Audio mode** is set to **Play audio from videos**. When videos are muted or background music is playing, it is skipped.
* If the associated audio track fails to load, the video is played without it.

Another example [can be found on GitHub](https://github.com/AerialScreensaver/AerialCommunity/blob/master/entries.json).

</details>

<details>
<summary>CSV Media List (.csv)</summary>
&nbsp;

For simple collections of images and videos, you can use a plain CSV file. Each line should contain a URL and an optional description, separated by a comma.

The app automatically determines if an item is a video or a photo based on the file extension.

**Example `media_list.csv`:**

```csv
url,description
"https://example.com/photos/landscape.jpg","Mountains at sunset"
"https://example.com/videos/ocean_waves.mp4","Relaxing ocean waves"
https://example.com/photos/forest.webp,"A dense green forest"
```

*Note: Wrapping quotes are optional but recommended for descriptions containing commas.*

</details>

<details>
<summary>Direct Video Streams</summary>
&nbsp;

You can also add direct links to video streams. Separate multiple URLs with a comma in the **Custom Media URLs** setting.

Supported formats:
* **HLS (.m3u8)**: Commonly used for live streams and IPTV.
* **RTSP**: Used for security cameras and low-latency streaming.

</details>

## Immich Server Setup

Aerial Views supports streaming photos and videos from your self-hosted [Immich](https://immich.app/) server. When setting up API Key authentication, you will need to generate an API key first via the Immich web interface. Look in **Account Settings** then **API Keys** for this option.

<details>
<summary>Required API Permissions</summary>

To ensure Aerial Views can successfully query your albums, retrieve media list metadata (for
favorites, recent, or random filters), and stream your video and photo files, your API key must have
the following permissions selected:

* **Album:** `album.read` (required to list and retrieve album metadata)
* **Asset:** `asset.read`, `asset.view`, `asset.download` (required to search and read metadata,
  load thumbnails/previews, and stream/download original files)

:information_source: If you encounter `403 Forbidden` errors, verification failures, or blank
screens during playback, double-check that the generated API key has all of these permissions
active.
</details>

## Nextcloud Memories Setup

You can use either user password or app password in Aerial Views. We strongly suggest app password
for enhanced security.

You can generate an app password via your Nextcloud web interface under **User Menu > Personal
Settings > Security (tab) > Devices & Sessions (section)**. Just enter any app name (e.g. "Aerial
Views") and press "Create new app password" button.
  
## Weather data

Thanks to [OpenWeather](https://openweathermap.org/) for providing weather data to this and other open-source projects. When building from source, set `openWeather` in `secrets.properties` (or `OPEN_WEATHER` in CI secrets) to enable the Weather overlay.

[![OpenWeather logo](docs/images/openweather_logo.png)](https://openweathermap.org/)

## Building from source

Install the Android SDK, set `JAVA_HOME` to a JDK 21 installation, and run the unit tests and debug build from the repository root.

```sh
./gradlew testGithubDebugUnitTest assembleGithubDebug
```

The debug APK is written to `app/build/outputs/apk/github/debug/app-github-debug.apk`. For the non-minified release APK, use `./gradlew :app:assembleGithubNonMinifiedRelease`. Its output is under `app/build/outputs/apk/github/nonMinifiedRelease/`.

## Offline maintenance and review (developer tools)

These read-only local tools complement the existing [monitoring and operations guide](docs/YOUTUBE_MONITORING_AND_OPS.md):

- [Catalog coverage, quality and proposal previews](docs/CATALOG_MAINTENANCE.md)
- [Dependency, extractor, upstream and repair proposals](docs/OFFLINE_MAINTENANCE_PROPOSALS.md)
- [CI failure and resource reporting](docs/OFFLINE_CI_RESOURCE_REPORTING.md)

Offline and simulated evidence is not live playback, provider receipt or physical TV
verification. Catalog publication and releases remain owner-controlled.

## Contributing

Pull requests are welcome. For NewPipe breakage, open an issue with your device model and Android version.

Please open an issue before submitting a pull request for larger changes.

## Support

AerialViews+ is completely free and open source, with new YouTube videos and hours reviewed and added regularly. If you enjoy using it on your TV and want to support ongoing maintenance and catalog curation:

[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-support%20AerialViews%2B-FFDD00?style=for-the-badge&logo=buy-me-a-coffee&logoColor=black)](https://buymeacoffee.com/naveeneppalapally)

You can also support Neil Turner (`theothernt`), creator of the original [AerialViews](https://github.com/theothernt/AerialViews), via [Ko-fi](https://ko-fi.com/theothernt).

## About

AerialViews+ is maintained by Naveen Eppalapally (`naveeneppalapally`) and is based on [AerialViews](https://github.com/theothernt/AerialViews) by Neil Turner (`theothernt`), which is based on [Aerial Dream](https://github.com/cachapa/AerialDream) by Daniel Cachapa. This fork adds YouTube as a video source without requiring a YouTube account or YouTube API key.

## Credits

Thank you to all the YouTube filmmakers, drone pilots, and nature creators whose 4K footage powers the YouTube screensaver library. If a scene catches your eye, look up the creator on YouTube to subscribe and support their work.

See [CREDITS.md](./CREDITS.md) for full attribution.

## License

GPL v3 with the upstream distribution term in section 18. See [LICENSE](./LICENSE).

## Disclaimer

This fork is not affiliated with YouTube, Google, or Apple. It uses NewPipe Extractor for on-device stream extraction and is distributed through GitHub Releases.

**Content Notice:** All YouTube streams come directly from third-party creators on YouTube. While the catalog is curated and checked before publishing, it is not possible to watch every minute of over 1,000+ growing hours end-to-end. No offense or disrespect to anyone is ever intended; if you come across any clip or scene that feels objectionable or out of place, please open a GitHub issue with the video title and it will be reviewed and removed promptly.
