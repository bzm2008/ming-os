#!/usr/bin/env bash
# Ming OS OTA test CA + server certificate generator.
# Output: tests/ota/fixtures/certs/
#   ming-test-ca.key / ming-test-ca.crt   (self-signed test CA, CN=Ming OS Test CA)
#   ming-sca-hub.key / ming-sca-hub.crt   (server cert, CN=ming.sca-hub.cn,
#                                          SAN DNS:ming.sca-hub.cn)
# Private keys are protected by the .gitignore in the same directory.
# CA and key files are overwritten on each run (test fixtures only).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="${SCRIPT_DIR}/fixtures/certs"
CA_KEY="${OUT}/ming-test-ca.key"
CA_CRT="${OUT}/ming-test-ca.crt"
SRV_KEY="${OUT}/ming-sca-hub.key"
SRV_CRT="${OUT}/ming-sca-hub.crt"
SRV_CSR="${OUT}/ming-sca-hub.csr"
SRV_EXT="${OUT}/ming-sca-hub.ext"
VALID_DAYS=825

mkdir -p "${OUT}"

echo "==> generating test CA (CN=Ming OS Test CA)"
openssl req -x509 -newkey rsa:2048 -nodes \
    -keyout "${CA_KEY}" -out "${CA_CRT}" \
    -days "${VALID_DAYS}" -subj "/CN=Ming OS Test CA/O=Ming OS Test" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash" 2>/dev/null

echo "==> generating server key + CSR (CN=ming.sca-hub.cn)"
openssl req -newkey rsa:2048 -nodes \
    -keyout "${SRV_KEY}" -out "${SRV_CSR}" \
    -subj "/CN=ming.sca-hub.cn/O=Ming OS Test" 2>/dev/null

cat > "${SRV_EXT}" <<'EOF'
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=DNS:ming.sca-hub.cn
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid,issuer
EOF

echo "==> signing server cert with the test CA (SAN: DNS:ming.sca-hub.cn)"
openssl x509 -req -in "${SRV_CSR}" -CA "${CA_CRT}" -CAkey "${CA_KEY}" \
    -CAcreateserial -days "${VALID_DAYS}" -extfile "${SRV_EXT}" \
    -out "${SRV_CRT}" 2>/dev/null

chmod 600 "${CA_KEY}" "${SRV_KEY}"

echo "==> verification"
openssl verify -CAfile "${CA_CRT}" "${SRV_CRT}"
openssl x509 -in "${SRV_CRT}" -noout -subject
openssl x509 -in "${SRV_CRT}" -noout -text | grep -A1 "Subject Alternative Name"

echo "==> done. Files in ${OUT}:"
ls -l "${OUT}" | awk 'NR>1 {print "   " $NF}'
