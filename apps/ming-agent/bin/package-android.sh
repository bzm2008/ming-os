#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 3 || ! "$1" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ || ! "$2" =~ ^[1-9][0-9]*$ ]]; then
    echo 'Usage: package-android.sh <version> <version-code> <output-directory>' >&2
    exit 1
fi

agent_directory="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
repository_directory="$(cd "$agent_directory/../.." && pwd)"
output_directory="$3"
public_key_file="${MING_TEA_UPDATE_PUBLIC_KEY_FILE:-$repository_directory/assets/trusted-keys/ming-tea-update-public.pem}"
public_key="$(node --input-type=module - "$public_key_file" <<'JS'
import {readFileSync} from 'node:fs';
import {createPublicKey} from 'node:crypto';
const key = createPublicKey(readFileSync(process.argv[2]));
if (key.asymmetricKeyType !== 'ed25519') throw new Error('Expected the Ed25519 release public key');
process.stdout.write(key.export({type: 'spki', format: 'der'}).toString('base64'));
JS
)"
arguments=("-PmingVersionName=$1" "-PmingVersionCode=$2" "-PmingReleasePublicKey=$public_key" --console=plain)

if [[ -n "${MING_LITE_MANIFEST_URL:-}" ]]; then
    : "${MING_LITE_BUILD_DIR:?A configured Lite channel requires MING_LITE_BUILD_DIR}"
    arguments+=("-PmingLiteManifestUrl=$MING_LITE_MANIFEST_URL" "-PmingLiteJniDirectory=$MING_LITE_BUILD_DIR/jniLibs")
fi

variant=release
if [[ "${MING_TEA_ANDROID_PREVIEW:-0}" == 1 ]]; then
    variant=debug
    echo 'Building a debug-signed Android preview. This APK uses the local debug certificate.'
else
    : "${MING_TEA_ANDROID_KEYSTORE:?Release APK requires the existing Android signing configuration}"
    : "${MING_TEA_ANDROID_STORE_PASSWORD:?}"
    : "${MING_TEA_ANDROID_KEY_ALIAS:?}"
    : "${MING_TEA_ANDROID_KEY_PASSWORD:?}"
fi

mkdir -p "$output_directory"
output_directory="$(cd "$output_directory" && pwd)"
artifact="$output_directory/ming-tea-$1-android-$variant.apk"
if [[ -e "$artifact" ]]; then
    echo 'The output APK already exists. Choose a new output directory.' >&2
    exit 1
fi
cd "$agent_directory/android"
if [[ "$variant" == debug ]]; then
    ./gradlew :app:assembleDebug "${arguments[@]}"
else
    ./gradlew :app:assembleRelease "${arguments[@]}"
fi
cp "app/build/outputs/apk/$variant/app-$variant.apk" "$artifact"
python3 - "$artifact" <<'PY'
import hashlib
from pathlib import Path
import sys
path = Path(sys.argv[1])
digest = hashlib.sha256(path.read_bytes()).hexdigest()
path.with_suffix('.apk.sha256').write_text(f'{digest}  {path.name}\n')
print(f'Built {path.name}, SHA-256 {digest}')
PY
