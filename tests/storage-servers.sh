#!/usr/bin/env bash
# Start two disposable TLS test servers with no published ports. The app joins
# the first server's network namespace and connects exclusively via loopback.
set -euo pipefail
out=${1:?Pass a new test certificate directory}
prefix=${SDF_TEST_PREFIX:-sdf-ci}
umask 077
mkdir "$out"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=SDF test CA' \
    -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' \
    -keyout "$out/ca.key" -out "$out/ca.crt" 2>/dev/null
openssl req -new -newkey rsa:2048 -nodes -subj '/CN=sdf-test.invalid' \
    -keyout "$out/server.key" -out "$out/server.csr" 2>/dev/null
printf '%s\n' 'subjectAltName=IP:127.0.0.1,DNS:sdf-test.invalid' 'extendedKeyUsage=serverAuth' \
    'keyUsage=critical,digitalSignature,keyEncipherment' 'basicConstraints=critical,CA:FALSE' > "$out/extensions"
openssl x509 -req -days 1 -in "$out/server.csr" -CA "$out/ca.crt" -CAkey "$out/ca.key" \
    -CAcreateserial -out "$out/server.crt" -extfile "$out/extensions"
rm "$out/ca.key"
chmod 644 "$out/ca.crt" "$out/server.crt"
tls=(--volume "$out/server.key:/test.key:ro" --volume "$out/server.crt:/test.crt:ro")
docker run -d --name "$prefix-pg" --network "${SDF_TEST_NETWORK:-bridge}" \
    "${tls[@]}" -e POSTGRES_PASSWORD=local-test-only -e POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256 postgres:16 sh -ec '
        cp /test.key /tmp/server.key
        chmod 600 /tmp/server.key
        chown postgres /tmp/server.key
        exec docker-entrypoint.sh postgres -c ssl=on -c ssl_key_file=/tmp/server.key -c ssl_cert_file=/test.crt'
docker run -d --name "$prefix-ma" --network "container:$prefix-pg" \
    "${tls[@]}" -e MARIADB_RANDOM_ROOT_PASSWORD=1 -e MARIADB_DATABASE=fridge \
    -e MARIADB_USER=fridge -e MARIADB_PASSWORD=matestpass mariadb:11.4 sh -ec '
        cp /test.key /tmp/server.key
        chmod 600 /tmp/server.key
        chown mysql /tmp/server.key
        exec docker-entrypoint.sh mariadbd --ssl-key=/tmp/server.key --ssl-cert=/test.crt'
for attempt in {1..60}; do
    if docker exec "$prefix-pg" pg_isready -h 127.0.0.1 -U postgres >/dev/null &&
       docker exec "$prefix-ma" healthcheck.sh --connect --innodb_initialized >/dev/null 2>&1; then
        docker exec "$prefix-pg" psql -v ON_ERROR_STOP=1 -U postgres \
            -c "CREATE ROLE fridge LOGIN PASSWORD 'pgtestpass'" -c 'CREATE DATABASE fridge OWNER fridge'
        exit 0
    fi
    sleep 1
done
echo "Test databases did not start in time." >&2
exit 1
