# The shared Python image (mise.toml's version) with the Pulumi CLI from its own image, whose tag is
# the CLI version, the cloudflare group of uv.lock, and the provider plugin that group's
# pulumi-cloudflare names: the read-only container downloads nothing.
FROM python:3.15.3-alpine@sha256:ea999940db7b53a00bca06859e4f9e029f432f6c9a30a5138ef3a6e74925d568
COPY --from=pulumi/pulumi-base:3.283.0@sha256:adfbad56c99c2b5adac6ff5f29265b2d4d32c43c39320edf901a21c0591fba1b /pulumi/bin/pulumi /usr/local/bin/pulumi
COPY --from=astral/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /tmp/uv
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
