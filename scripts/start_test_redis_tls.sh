#!/usr/bin/env bash
# Start a throwaway Redis that speaks only TLS, for the TLS test (packages/queue/tests/test_tls.py).
#
# It generates a certificate authority and a certificate for the name "localhost" only, so a
# client connecting to 127.0.0.1 (a name the certificate doesn't list) must be refused once host
# name checking is on. Used by CI and by hand; prints the variables the test reads.
#
#   eval "$(scripts/start_test_redis_tls.sh)"   # then: uv run pytest -m redis_tls
#   docker rm -f depscout-test-redis-tls         # when done
set -euo pipefail

IMAGE="redis:8.10.1-alpine@sha256:ef216d85ec44f4fdf7c0e6df2d1757a4734ed32fbb278cabd3181b5a27353b79"
PORT="${DEPSCOUT_TEST_REDIS_TLS_PORT:-6391}"
DIR="$(mktemp -d)"

openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=DepScout test CA" \
  -keyout "$DIR/ca.key" -out "$DIR/ca.pem" 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj "/CN=localhost" \
  -keyout "$DIR/redis.key" -out "$DIR/redis.csr" 2>/dev/null
printf 'subjectAltName=DNS:localhost\n' > "$DIR/san.ext"
openssl x509 -req -in "$DIR/redis.csr" -CA "$DIR/ca.pem" -CAkey "$DIR/ca.key" \
  -CAcreateserial -days 1 -extfile "$DIR/san.ext" -out "$DIR/redis.pem" 2>/dev/null
# Throwaway files, read by the redis user inside the container.
chmod 755 "$DIR"
chmod 644 "$DIR"/redis.key "$DIR"/redis.pem "$DIR"/ca.pem

docker rm -f depscout-test-redis-tls >/dev/null 2>&1 || true
docker run -d --name depscout-test-redis-tls -p "127.0.0.1:$PORT:6380" -v "$DIR:/tls:ro" "$IMAGE" \
  redis-server --port 0 --tls-port 6380 --tls-cert-file /tls/redis.pem \
  --tls-key-file /tls/redis.key --tls-ca-cert-file /tls/ca.pem --tls-auth-clients no >/dev/null

for _ in $(seq 1 50); do
  if docker exec depscout-test-redis-tls redis-cli --tls --cacert /tls/ca.pem -p 6380 ping \
    >/dev/null 2>&1; then
    echo "export DEPSCOUT_TEST_REDIS_TLS_URL=rediss://localhost:$PORT/0"
    echo "export DEPSCOUT_TEST_REDIS_TLS_CA=$DIR/ca.pem"
    exit 0
  fi
  sleep 0.2
done
echo "the TLS Redis didn't start" >&2
exit 1
