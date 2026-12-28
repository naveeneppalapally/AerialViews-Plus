#!/usr/bin/env bash
# Disposable hosted emulator only. Do not invoke this on a phone or private runner.
set -euo pipefail
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
test "${GITHUB_REPOSITORY:-}" = naveeneppalapally/AerialViews-Plus
test "${GITHUB_EVENT_NAME:-}" = workflow_dispatch
test "$(git rev-parse HEAD)" = "$GITHUB_SHA"
case "$ADVISORY_API" in 26|28|34) ;; *) exit 1 ;; esac
# Reject any other serial before interacting with a device; Gradle must see exactly one.
mapfile -t devices < <(adb devices | awk 'NR>1 && NF { print $1 ":" $2 }')
test "${#devices[@]}" = 1
[[ "${devices[0]}" =~ ^(emulator-[0-9]+):device$ ]]
export ANDROID_SERIAL="${BASH_REMATCH[1]}"
test "$(adb shell getprop ro.kernel.qemu | tr -d '\r')" = 1
bash scripts/fence_tv_emulator.sh
test "$(adb shell getprop ro.build.version.sdk | tr -d '\r')" = "$ADVISORY_API"
test "$(adb shell getprop ro.product.cpu.abi | tr -d '\r')" = x86
r="$RUNNER_TEMP/tv-advisory"
mkdir "$r" "$r/reports"
results=app/build/outputs/androidTest-results/connected
test ! -e "$results"
export FINGERPRINT="$(adb shell getprop ro.build.fingerprint | tr -d '\r')"
export EMULATOR_REVISION="$(sed -n 's/^Pkg.Revision *= *//p' "$ANDROID_HOME/emulator/source.properties")"
export RUNNER_CPU="$(awk -F ': ' '/^model name/ {print $2;exit}' /proc/cpuinfo)"
python3 - "$r/context.json" <<'PY'
import json, os, sys
from pathlib import Path
e=os.environ
context=dict(api=e["ADVISORY_API"], abi="x86", fingerprint=e["FINGERPRINT"], emulator=e["EMULATOR_REVISION"],
             runner_image=e["ImageOS"], runner_revision=e["ImageVersion"], cpu_model=e["RUNNER_CPU"],
             cores="4", ram_mib="4096", gpu="swiftshader_indirect", variant="githubDebug", suite="tv-advisory-v1",
             warmup="one discarded fresh process activity launch; other fixtures instrumented process",
             profile="android-tv/x86/tv_1080p", fixture_protocol="advisory-v1")
Path(sys.argv[1]).write_text(json.dumps(context))
PY
export AVP_CAPTURE_START_NS="$(date +%s%N)"
methods="$(python3 scripts/performance_advisory.py methods)"
./gradlew --no-daemon --no-build-cache -PprojectivyGrantFixtures=true :app:connectedGithubDebugAndroidTest "-Pandroid.testInstrumentationRunnerArguments.class=$methods"
if grep -R -Fq --include='logcat-*.txt' 'NewPipeHelper.extractPlaybackStreams(' "$results"; then
  echo 'Unexpected production extractor in offline instrumentation'; exit 1
fi
mapfile -t artifacts < <(find app/build/outputs/apk/github/debug -maxdepth 1 -name '*.apk')
test "${#artifacts[@]}" = 1
apk="${artifacts[0]}"
adb install -t -r "$apk"
# Force-stop for each launch: measures the settings Activity, not first video frame.
component=com.naveen.aerialviewsplus.debug/com.neilturner.aerialviews.ui.MainActivity
for i in 0 1 2 3; do
  begin="$(date +%s%N)"
  sample="$(adb shell am start -S -W -n "$component" | tr -d '\r')"
  end="$(date +%s%N)"
  grep -Fxq 'Status: ok' <<< "$sample"
  grep -Fxq "Activity: $component" <<< "$sample"
  elapsed="$(awk '$1=="TotalTime:" {print $2}' <<< "$sample")"
  [[ "$elapsed" =~ ^[1-9][0-9]*$ ]]
  if [[ "$i" != 0 ]]; then echo "$begin $end $elapsed" >> "$r/cold.txt"; fi
done
tool=scripts/performance_advisory.py
python3 "$tool" apk "$apk" --commit "$GITHUB_SHA" --out "$r/reports/size.json" > "$r/reports/size.md"
python3 "$tool" runtime "$results" --context "$r/context.json" --cold "$r/cold.txt" --commit "$GITHUB_SHA" --out "$r/reports/runtime.json" > "$r/reports/runtime.md"
(cd "$r/reports" && sha256sum size.json runtime.json size.md runtime.md > SHA256SUMS)
cat "$r/reports/size.md" "$r/reports/runtime.md" >> "$GITHUB_STEP_SUMMARY"
