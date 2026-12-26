# public_stats.py signs what it sends; the standard library has no Ed25519.
# Every package is pinned by hash (uv pip compile --generate-hashes for
# x86_64-unknown-linux-musl, Python 3.15), so a swapped wheel fails the build.
FROM python:3.15.3-alpine@sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r /tmp/requirements.txt
