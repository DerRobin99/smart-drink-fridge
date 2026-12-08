#!/bin/sh
set -eu
[ "${RENEWED_LINEAGE:-}" = /etc/letsencrypt-sdf-usage/live/usage.r-mueller.net ] || exit 1
umask 077
target=/etc/haproxy/certs/usage.r-mueller.net.pem
bundle=$(mktemp /etc/haproxy/certs/.usage-new.XXXXXX)
previous=$(mktemp /etc/haproxy/certs/.usage-old.XXXXXX)
trap 'rm -f "$bundle" "$previous"' EXIT
cp "$target" "$previous"
cat "$RENEWED_LINEAGE/fullchain.pem" "$RENEWED_LINEAGE/privkey.pem" > "$bundle"
openssl x509 -in "$bundle" -noout >/dev/null
install -o root -g root -m 600 "$bundle" "$target"
if ! haproxy -c -q -f /etc/haproxy/haproxy.cfg; then
    install -o root -g root -m 600 "$previous" "$target"
    exit 1
fi
systemctl reload haproxy
