#!/bin/sh
set -eu

source=$1
output=$2
wheel=$(mktemp)
trap 'rm -f -- "$wheel"' EXIT
if [ -n "${MING_OFFICE_PPTX_WHEEL:-}" ]; then
    cp -- "$MING_OFFICE_PPTX_WHEEL" "$wheel"
else
    curl --fail --silent --show-error --location --retry 2 --max-time 60 \
        'https://files.pythonhosted.org/packages/d9/4f/00be2196329ebbff56ce564aa94efb0fbc828d00de250b1980de1a34ab49/python_pptx-1.0.2-py3-none-any.whl' \
        -o "$wheel"
fi
digest=$(sha256sum "$wheel")
if [ "${digest%% *}" != '160838e0b8565a8b1f67947675886e9fea18aa5e795db7ae531606d68e785cba' ]; then
    echo 'Ming Assistant PowerPoint exporter checksum mismatch.' >&2
    exit 1
fi
install -d "$output/vendor"
install -m 0644 "$source/ming-export.py" "$output/"
python3 -m zipfile -e "$wheel" "$output/vendor"
