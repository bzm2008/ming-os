#!/usr/bin/env bash
set -uo pipefail

android_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
sdk=${ANDROID_SDK_ROOT:-${ANDROID_HOME:-}}
if [[ -z "${JAVA_HOME:-}" ]]; then
    for candidate in "$HOME/tools/jdk/Contents/Home" "$HOME/tools/jdk"; do
        if [[ -x "$candidate/bin/java" ]]; then
            JAVA_HOME=$candidate
            break
        fi
    done
fi
if [[ -n "${JAVA_HOME:-}" ]]; then
    PATH="$JAVA_HOME/bin:$PATH"
    export JAVA_HOME PATH
fi
if [[ -z "$sdk" ]]; then
    if [[ "${OSTYPE:-}" == darwin* ]]; then
        sdk="$HOME/Library/Android/sdk"
    else
        sdk="$HOME/Android/Sdk"
    fi
fi

agp_version=$(sed -nE 's/.*id\("com\.android\.application"\) version "([^"]+)".*/\1/p' \
    "$android_dir/build.gradle.kts" | head -n 1)
gradle_version=$(sed -nE 's/.*distributionUrl=.*gradle-([0-9.]+)-.*/\1/p' \
    "$android_dir/gradle/wrapper/gradle-wrapper.properties" | head -n 1)
missing=0

check_path() {
    local label=$1
    local path=$2
    if [[ -e "$path" ]]; then
        printf 'OK      %s: %s\n' "$label" "$path"
    else
        printf 'MISSING %s: %s\n' "$label" "$path"
        missing=$((missing + 1))
    fi
}

printf 'Android project: %s\n' "$android_dir"
printf 'Android SDK: %s\n' "$sdk"
printf 'AGP: %s\n' "${agp_version:-unknown}"
printf 'Gradle wrapper: %s\n' "${gradle_version:-unknown}"

if command -v java >/dev/null 2>&1; then
    if java_output=$(java -version 2>&1); then
        java_version=$(printf '%s\n' "$java_output" | sed -n '1p')
        printf 'OK      Java: %s\n' "$java_version"
    else
        printf 'MISSING Java runtime: %s\n' "$(printf '%s\n' "$java_output" | sed -n '1p')"
        missing=$((missing + 1))
    fi
else
    printf 'MISSING Java executable on PATH\n'
    missing=$((missing + 1))
fi

check_path 'Gradle wrapper' "$android_dir/gradlew"
check_path 'Android SDK platform 35' "$sdk/platforms/android-35"
check_path 'Android SDK build-tools 34.0.0 (AGP default)' "$sdk/build-tools/34.0.0"

if (( missing > 0 )); then
    printf '\n%d prerequisite(s) are missing. Install them without changing project credentials.\n' "$missing"
    exit 1
fi

printf '\nPrerequisite paths are present. Run the L0, L1, or L2 command in README.md to validate Gradle.\n'
