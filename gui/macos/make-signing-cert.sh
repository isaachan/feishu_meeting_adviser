#!/bin/sh
# Generate a stable self-signed code-signing certificate for the macOS GUI and
# export a p12 for CI. Artifacts stay outside the repository.
#
# Usage: ./make-signing-cert.sh [output-dir]
# Default output: ~/meetingadvisor-signing
set -eu

out=${1:-"$HOME/meetingadvisor-signing"}
identity="MeetingAdvisor Self-Signed"
password="${MACOS_SIGNING_PASSWORD:-}"

mkdir -p "$out"
key="$out/meetingadvisor.key"
cert="$out/meetingadvisor.crt"
p12="$out/meetingadvisor.p12"
b64="$out/meetingadvisor.p12.base64"

if [ -e "$p12" ]; then
    echo "refusing to overwrite $p12" >&2
    exit 1
fi

openssl req -x509 -newkey rsa:2048 -sha256 -days 3650 -nodes \
    -keyout "$key" -out "$cert" \
    -subj "/CN=$identity/O=NIO/C=CN" \
    -addext "keyUsage=critical,digitalSignature" \
    -addext "extendedKeyUsage=critical,codeSigning" \
    -addext "basicConstraints=critical,CA:false"

if [ -z "$password" ]; then
    password="$(openssl rand -base64 24 | tr -d '\n')"
fi

openssl pkcs12 -export -inkey "$key" -in "$cert" -out "$p12" \
    -name "$identity" -passout "pass:$password"
base64 <"$p12" | tr -d '\n' >"$b64"

chmod 600 "$key" "$p12"
cat <<EOF
certificate: $cert
private key: $key
p12:         $p12
base64:      $b64

Upload these GitHub Actions secrets:
  MACOS_SIGNING_P12_BASE64 = contents of $b64
  MACOS_SIGNING_PASSWORD   = $password
  MACOS_SIGNING_IDENTITY   = $identity

Keep the private key and p12 outside the repository.
EOF
