# public_stats.py signs what it sends; the standard library has no Ed25519.
# Every package is pinned by hash (uv pip compile --generate-hashes for
# x86_64-unknown-linux-musl, Python 3.15), so a swapped wheel fails the build.
FROM python:3.15.3-alpine@sha256:ea999940db7b53a00bca06859e4f9e029f432f6c9a30a5138ef3a6e74925d568
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r /tmp/requirements.txt
