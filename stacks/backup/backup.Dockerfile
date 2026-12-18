# backup.py needs Python and restic needs only its binary, so this is the Python image (the version
# mise.toml pins) with restic copied from its own image, whose tag is the restic version.
FROM python:3.15.3-alpine@sha256:ea999940db7b53a00bca06859e4f9e029f432f6c9a30a5138ef3a6e74925d568
COPY --from=restic/restic:0.20.0@sha256:93999df80d4ac6cb148e82d2ef1fe6a81996f17ff535e772723538211b31555a /usr/bin/restic /usr/bin/restic
RUN apk add --no-cache ca-certificates
