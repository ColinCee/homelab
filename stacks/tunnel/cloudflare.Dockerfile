# The shared Python image (mise.toml's version) with the Pulumi CLI from its own image, whose tag is
# the CLI version, the cloudflare group of uv.lock, and the provider plugin that group's
# pulumi-cloudflare names: the read-only container downloads nothing.
FROM python:3.15.2-alpine@sha256:0f9552bb28711333da16915ec146f5e6bb44a7fdac9ced15dc17c2e0206346dd
COPY --from=pulumi/pulumi-base:3.278.0@sha256:984932d3da986a814aeaa8868730423d6ec4ca3709626cd8bbdd69262dfe5a8b /pulumi/bin/pulumi /usr/local/bin/pulumi
COPY --from=ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f /uv /tmp/uv
COPY pyproject.toml uv.lock /tmp/project/
RUN /tmp/uv export --project /tmp/project --frozen --only-group cloudflare --no-emit-project -o /tmp/requirements.txt \
    && pip install --no-cache-dir --root-user-action ignore --require-hashes -r /tmp/requirements.txt \
    && rm -rf /tmp/uv /tmp/project /tmp/requirements.txt
# On PATH, Pulumi uses the plugin as found, so its home can be a tmpfs.
RUN PULUMI_HOME=/tmp/pulumi pulumi plugin install resource cloudflare \
    "$(python3 -c 'from importlib.metadata import version; print(version("pulumi-cloudflare"))')" \
    && mv /tmp/pulumi/plugins/resource-cloudflare-*/pulumi-resource-cloudflare /usr/local/bin/ \
    && rm -rf /tmp/pulumi
# A new state volume takes this folder's owner, the user the service runs as.
RUN mkdir -p /pulumi/state && chown 1000:1000 /pulumi/state
