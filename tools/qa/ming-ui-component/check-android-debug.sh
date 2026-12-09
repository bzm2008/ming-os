#!/usr/bin/env bash
# Run only against the hash-verified candidate on the disposable QA runner.
set -euo pipefail
project="$(realpath "${1:?Android project path required}")"
test -f "$project/app/src/main/AndroidManifest.xml"
test -f "$project/gradle/wrapper/gradle-wrapper.properties"
test -n "${RUNNER_TEMP:-}"
test "${GITHUB_ACTIONS:-}" = true
export JAVA_HOME="${JAVA_HOME_17_X64:?preinstalled Android toolchain requires Java 17}"
export PATH="$JAVA_HOME/bin:$PATH"
sdk="${ANDROID_SDK_ROOT:-${ANDROID_HOME:-}}"
test -r "$sdk/platforms/android-35/android.jar"
build_tool="$sdk/build-tools/35.0.0/aapt2"
test -x "$build_tool"
for name in MING_TEA_ANDROID_KEYSTORE MING_TEA_ANDROID_STORE_PASSWORD MING_TEA_ANDROID_KEY_ALIAS MING_TEA_ANDROID_KEY_PASSWORD; do
  test -z "${!name:-}"
done
grep -Fx 'distributionUrl=https\://services.gradle.org/distributions/gradle-8.9-bin.zip' "$project/gradle/wrapper/gradle-wrapper.properties" >/dev/null
work="$(mktemp -d "$RUNNER_TEMP/ming-android-XXXXXX")"
trap 'rm -rf -- "$work"' EXIT
# Official release checksum: https://gradle.org/release-checksums/
curl --fail --silent --show-error --location --retry 2 --proto '=https' \
  'https://services.gradle.org/distributions/gradle-8.9-bin.zip' -o "$work/gradle-8.9-bin.zip"
(cd "$work"; printf '%s  %s\n' 'd725d707bfabd4dfdc958c624003b3c80accc03f7037b5122c4b1d0ef15cecab' gradle-8.9-bin.zip | sha256sum --check --strict)
unzip -q "$work/gradle-8.9-bin.zip" -d "$work"
export GRADLE_USER_HOME="$work/cache"
cd "$project"
"$work/gradle-8.9/bin/gradle" --no-daemon --max-workers=2 --console=plain -Dorg.gradle.java.installations.auto-download=false :app:assembleDebug :app:testDebugUnitTest
apk=app/build/outputs/apk/debug/app-debug.apk
test -s "$apk"
"$build_tool" dump resources "$apk" > "$work/resources.txt"
for key in color/ming_canvas color/ming_focus_ring dimen/ming_control_touch dimen/ming_type_body layout/activity_main style/Widget.Ming.Button.Primary; do
  grep -F "$key" "$work/resources.txt" >/dev/null
done
python3 -B - "$apk" <<'PY'
import hashlib, json, pathlib, sys
from xml.etree import ElementTree
apk = pathlib.Path(sys.argv[1])
reports = sorted(pathlib.Path("app/build/test-results/testDebugUnitTest").glob("TEST-*.xml"))
assert reports, "No actual Android JVM test reports"
totals = dict.fromkeys(("tests", "skipped", "failures", "errors"), 0)
for report in reports:
    root = ElementTree.parse(report).getroot()
    assert root.tag == "testsuite"
    for k in totals:
        totals[k] += int(root.get(k, "0"))
assert totals["tests"] > totals["skipped"]
assert totals["errors"] == totals["failures"] == 0
with apk.open("rb") as handle:
    digest = hashlib.file_digest(handle, "sha256").hexdigest()
print("MING_QA_ANDROID_COMPILE " + json.dumps(
    dict(totals, compiled_ming_resources=6, debug_only=True, emulator_or_device=False, apk_sha256=digest),
    sort_keys=True))
PY
