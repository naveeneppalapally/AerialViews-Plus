#!/usr/bin/env bash
# Disposable hosted emulator only. Do not invoke this on a phone or private runner.
set -euo pipefail

# Reporting is independent of device commands; tests may source this function only.
report_advisory() {
  local r="$1" results="$2" apk="$3"
  local tool status=0
  tool="$(dirname "${BASH_SOURCE[0]}")/performance_advisory.py"
  local -a files=() cold=()
  if [[ -n "$apk" ]] && python3 "$tool" apk "$apk" --commit "$GITHUB_SHA" --out "$r/size.json" > "$r/size.md"; then
    mv "$r/size.json" "$r/size.md" "$r/reports/"
    files+=(size.json size.md)
    cat "$r/reports/size.md" >> "$GITHUB_STEP_SUMMARY"
  else
    echo "APK size evidence incomplete"
    status=1
  fi
  if [[ -f "$r/cold.txt" ]]; then cold=(--cold "$r/cold.txt"); fi
  if python3 "$tool" runtime "$results" --context "$r/context.json" "${cold[@]}" --commit "$GITHUB_SHA" --out "$r/runtime.json" > "$r/runtime.md"; then
    mv "$r/runtime.json" "$r/runtime.md" "$r/reports/"
    files+=(runtime.json runtime.md)
    cat "$r/reports/runtime.md" >> "$GITHUB_STEP_SUMMARY"
    # Preserve partial measurements, but do not turn missing metrics into a green job.
    if ! python3 -c 'import json,sys; sys.exit(json.load(open(sys.argv[1]))["measurement_status"] != "complete")' "$r/reports/runtime.json"; then
      status=1
    fi
  else
    echo "Runtime evidence incomplete"
    status=1
  fi
  if (( ${#files[@]} )); then
    (cd "$r/reports" && sha256sum "${files[@]}" > SHA256SUMS)
  fi
  return "$status"
}
[[ "${BASH_SOURCE[0]}" == "$0" ]] || return 0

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
             cores="4", ram_mib="4096", gpu="swiftshader_indirect", variant="githubDebug", suite="tv-advisory-v2",
             warmup="one discarded fresh process activity launch; other fixtures instrumented process",
             profile="android-tv/x86/tv_1080p", fixture_protocol="advisory-v2")
Path(sys.argv[1]).write_text(json.dumps(context))
PY
export AVP_CAPTURE_START_NS="$(date +%s%N)"
methods="$(python3 scripts/performance_advisory.py methods)"
./gradlew --no-daemon --no-build-cache -PprojectivyGrantFixtures=true :app:connectedGithubDebugAndroidTest "-Pandroid.testInstrumentationRunnerArguments.class=$methods"
if grep -R -Fq --include='logcat-*.txt' 'NewPipeHelper.extractPlaybackStreams(' "$results"; then
  echo 'Unexpected production extractor in offline instrumentation'; exit 1
fi
mapfile -t artifacts < <(find app/build/outputs/apk/github/debug -maxdepth 1 -name '*.apk')
apk=""
# Cold launch is independent of instrumentation and must not suppress other
# evidence if installation or a probe fails. Incomplete samples are not promoted.
collect_cold() {
  local apk="$1" out="$2" component="com.naveen.aerialviewsplus.debug/com.neilturner.aerialviews.ui.MainActivity"
  local i begin sample end elapsed
  adb install -t -r "$apk" || return 1
  for i in 0 1 2 3; do
    begin="$(date +%s%N)" || return 1
    sample="$(adb shell am start -S -W -n "$component" | tr -d '\r')" || return 1
    end="$(date +%s%N)" || return 1
    grep -Fxq 'Status: ok' <<< "$sample" || return 1
    grep -Fxq "Activity: $component" <<< "$sample" || return 1
    elapsed="$(awk '$1=="TotalTime:" {print $2}' <<< "$sample")" || return 1
    [[ "$elapsed" =~ ^[1-9][0-9]*$ ]] || return 1
    if [[ "$i" != 0 ]]; then echo "$begin $end $elapsed" >> "$out" || return 1; fi
  done
}
if [[ "${#artifacts[@]}" == 1 ]]; then
  apk="${artifacts[0]}"
  if collect_cold "$apk" "$r/cold.pending"; then
    mv "$r/cold.pending" "$r/cold.txt"
  else
    echo "Cold launch evidence incomplete"
  fi
fi
report_advisory "$r" "$results" "$apk"
