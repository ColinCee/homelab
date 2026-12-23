"""Every Docker image outside Docker Hub that Renovate tracks has a rule dropping the 3-day
release-age wait (.github/renovate.json): Renovate reads release timestamps only from Docker Hub,
so any other registry sits under Pending Status Checks forever without one."""

from __future__ import annotations

import json
import re
from typing import Any

import yaml

from conftest import ROOT, services, tracked

DOCKER_HUB_REGISTRIES = {"docker.io", "index.docker.io", "registry-1.docker.io"}
# Rules we model; any other match* key on an unblocking rule is treated conservatively so a
# narrower condition (such as matchCurrentVersion) is not mistaken for unblocking every update.
KNOWN_MATCH_KEYS = {
    "matchCategories",
    "matchDatasources",
    "matchDepNames",
    "matchFileNames",
    "matchManagers",
    "matchPackageNames",
    "matchUpdateTypes",
}
ZERO_AGE = re.compile(r"^0(?:\s*[a-z]+)?$", re.IGNORECASE)
ARG_DECL = re.compile(r"^ARG\s+([A-Za-z_][A-Za-z0-9_]*)(?:=(.*))?$", re.IGNORECASE)
FROM_LINE = re.compile(
    r"^FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+([A-Za-z_][A-Za-z0-9_.-]*))?", re.IGNORECASE
)
COPY_FROM = re.compile(r"^(?:COPY|ADD)\s+.*--from=(\S+)", re.IGNORECASE)
MOUNT_FROM = re.compile(r"--mount=[^\s]*\bfrom=([^,\s]+)", re.IGNORECASE)
VAR_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}|\$([A-Za-z_][A-Za-z0-9_]*)")
VERSIONS_DOCKER = re.compile(
    r"^# renovate: datasource=docker depName=(\S+)\s*\n[A-Z_]+_VERSION=(\S+)", re.MULTILINE
)


def _expand_args(text: str, args: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(3)
        if name in args and args[name] != "":
            return args[name]
        default = match.group(2)
        return str(default) if default is not None else match.group(0)

    return VAR_REF.sub(replace, text)


def split_image(ref: str) -> tuple[str, str]:
    """Return (repository, tag) for a Docker image reference, stripping any digest or docker://."""
    cleaned = ref.strip().strip("\"'")
    if cleaned.startswith("docker://"):
        cleaned = cleaned.removeprefix("docker://")
    no_digest = cleaned.split("@", 1)[0]
    head, sep, tail = no_digest.rpartition("/")
    if ":" in tail:
        name_tail, tag = tail.rsplit(":", 1)
        repo = f"{head}/{name_tail}" if sep else name_tail
        return repo, tag
    return no_digest, ""


def is_outside_docker_hub(repo: str) -> bool:
    """True when a Docker image repository points to a registry other than Docker Hub."""
    host, sep, _ = repo.partition("/")
    if not sep:
        return False
    if "." not in host and ":" not in host and host.lower() != "localhost":
        return False
    return host.lower() not in DOCKER_HUB_REGISTRIES


DOCKERFILE_NAME = re.compile(
    r"^(?:(?:.+\.)?(?:[Dd]ocker|[Cc]ontainer)file|(?:[Dd]ocker|[Cc]ontainer)file[^/]*)$"
)


def is_dockerfile_name(name: str) -> bool:
    """True for filenames Renovate's default dockerfile manager matches."""
    return bool(DOCKERFILE_NAME.fullmatch(name))


def dockerfile_images(text: str) -> list[str]:
    """Every external image named in a Dockerfile's FROM, COPY/ADD --from, or RUN --mount=from."""
    logical: list[str] = []
    buf = ""
    for raw in text.splitlines():
        stripped = raw.strip()
        if not buf and (not stripped or stripped.startswith("#")):
            continue
        if stripped.startswith("#"):
            continue
        if stripped.endswith("\\"):
            buf += stripped[:-1] + " "
        else:
            logical.append((buf + stripped).strip())
            buf = ""
    if buf:
        logical.append(buf.strip())

    args: dict[str, str] = {}
    stages: set[str] = set()
    found: list[str] = []
    for line in logical:
        if arg := ARG_DECL.match(line):
            value = (arg.group(2) or "").strip().strip("\"'")
            args[arg.group(1)] = _expand_args(value, args)
            continue
        if frm := FROM_LINE.match(line):
            image = _expand_args(frm.group(1), args)
            if image.lower() != "scratch" and image.lower() not in stages:
                found.append(image)
            if frm.group(2):
                stages.add(frm.group(2).lower())
            continue
        if copy := COPY_FROM.match(line):
            src = _expand_args(copy.group(1), args)
            if not src.isdigit() and src.lower() not in stages:
                found.append(src)
            continue
        if line.upper().startswith("RUN "):
            for mount in MOUNT_FROM.finditer(line):
                src = _expand_args(mount.group(1), args)
                if not src.isdigit() and src.lower() not in stages and ("/" in src or ":" in src):
                    found.append(src)
    return found


def versions_env_images(text: str) -> list[str]:
    """Every datasource=docker entry in ci-runner/versions.env."""
    return [f"{m.group(1)}:{m.group(2)}" for m in VERSIONS_DOCKER.finditer(text)]


def workflow_images(doc: object) -> list[str]:
    """Every external image in a GitHub Actions workflow or action YAML."""
    if not isinstance(doc, dict):
        return []
    found: list[str] = []
    jobs = doc.get("jobs")
    if isinstance(jobs, dict):
        for job in jobs.values():
            if not isinstance(job, dict):
                continue
            container = job.get("container")
            if isinstance(container, str):
                found.append(container)
            elif isinstance(container, dict) and isinstance(container.get("image"), str):
                found.append(container["image"])
            svcs = job.get("services")
            if isinstance(svcs, dict):
                for svc in svcs.values():
                    if isinstance(svc, dict) and isinstance(svc.get("image"), str):
                        found.append(svc["image"])
            for step in job.get("steps") or []:
                if (
                    isinstance(step, dict)
                    and isinstance(uses := step.get("uses"), str)
                    and uses.startswith("docker://")
                ):
                    found.append(uses)
    runs = doc.get("runs")
    if isinstance(runs, dict):
        if (
            runs.get("using") == "docker"
            and isinstance(image := runs.get("image"), str)
            and image.startswith("docker://")
        ):
            found.append(image)
        for step in runs.get("steps") or []:
            if (
                isinstance(step, dict)
                and isinstance(uses := step.get("uses"), str)
                and uses.startswith("docker://")
            ):
                found.append(uses)
    return found


def repo_images() -> list[tuple[str, str, str]]:
    """Every (manager, relative_posix_path, image_ref) Renovate tracks as a Docker image."""
    found: list[tuple[str, str, str]] = []
    for stack, _, service in services():
        if "build" not in service and isinstance(image := service.get("image"), str):
            rel = (stack / "compose.yaml").relative_to(ROOT).as_posix()
            found.append(("docker-compose", rel, image))
    for path in tracked():
        rel = path.relative_to(ROOT).as_posix()
        if is_dockerfile_name(path.name):
            for image in dockerfile_images(path.read_text(encoding="utf-8")):
                found.append(("dockerfile", rel, image))
        elif rel == "ci-runner/versions.env":
            for image in versions_env_images(path.read_text(encoding="utf-8")):
                found.append(("custom.regex", rel, image))
        elif path.suffix in (".yaml", ".yml") and rel.startswith(
            (".github/workflows/", ".github/actions/")
        ):
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
            for image in workflow_images(doc):
                found.append(("github-actions", rel, image))
    return found


def _glob_to_regex(pattern: str) -> str:
    """Minimatch-style glob where `*` and `?` stay inside one path segment and `**` crosses `/`."""
    if pattern == "*":
        return "^.*$"
    out: list[str] = ["^"]
    i = 0
    while i < len(pattern):
        if pattern[i : i + 2] == "**":
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    out.append("$")
    return "".join(out)


def _matches_pattern(value: str, pattern: str, *, case_insensitive: bool = False) -> bool:
    if pattern.startswith("/") and len(pattern) > 1:
        end = pattern.rfind("/")
        if end > 0:
            body, flags_str = pattern[1:end], pattern[end + 1 :]
            flags = re.IGNORECASE if ("i" in flags_str or case_insensitive) else 0
            return bool(re.search(body, value, flags))
    flags = re.IGNORECASE if case_insensitive else 0
    return bool(re.match(_glob_to_regex(pattern), value, flags))


def _matches_list(value: str, patterns: list[str], *, case_insensitive: bool = False) -> bool:
    positives = [p for p in patterns if not p.startswith("!")]
    negatives = [p[1:] for p in patterns if p.startswith("!")]
    if any(_matches_pattern(value, p, case_insensitive=case_insensitive) for p in negatives):
        return False
    if not positives:
        return True
    return any(_matches_pattern(value, p, case_insensitive=case_insensitive) for p in positives)


def _is_zero_age(value: object) -> bool:
    if value is None or value == 0:
        return True
    return isinstance(value, str) and bool(ZERO_AGE.fullmatch(value.strip()))


def rule_matches_image(
    rule: dict[str, Any], manager: str, rel_path: str, repo: str, update_type: str
) -> bool:
    """True when a Renovate packageRule applies to this Docker image and update type."""
    for key in rule:
        if key.startswith("match") and key not in KNOWN_MATCH_KEYS:
            return False
    if "matchManagers" in rule and not _matches_list(manager, rule["matchManagers"]):
        return False
    if "matchDatasources" in rule and not _matches_list("docker", rule["matchDatasources"]):
        return False
    if "matchCategories" in rule and not _matches_list("docker", rule["matchCategories"]):
        return False
    if "matchFileNames" in rule and not _matches_list(rel_path, rule["matchFileNames"]):
        return False
    for name_key in ("matchPackageNames", "matchDepNames"):
        if name_key in rule and not _matches_list(repo, rule[name_key], case_insensitive=True):
            return False
    return "matchUpdateTypes" not in rule or _matches_list(update_type, rule["matchUpdateTypes"])


def waits_for_release_age(config: dict[str, Any], manager: str, rel_path: str, image: str) -> bool:
    """True when Renovate's release-age wait holds any routine update of this image pending."""
    repo, tag = split_image(image)
    # Non-version tags (latest, main, or untagged) only get digest updates; versioned tags get
    # major (docker:enableMajor), minor, patch and digest updates.
    required = (
        ("major", "minor", "patch", "digest") if any(c.isdigit() for c in tag) else ("digest",)
    )
    # ColinCee/renovate-config sets minimumReleaseAge: "3 days" with timestamp-required.
    base_waits = True
    if "minimumReleaseAge" in config:
        base_waits = not _is_zero_age(config["minimumReleaseAge"])
    if config.get("minimumReleaseAgeBehaviour") == "timestamp-optional":
        base_waits = False
    for update_type in required:
        waits = base_waits
        for rule in config.get("packageRules", []):
            if not isinstance(rule, dict):
                continue
            if not rule_matches_image(rule, manager, rel_path, repo, update_type):
                continue
            if "minimumReleaseAge" in rule:
                waits = not _is_zero_age(rule["minimumReleaseAge"])
            if rule.get("minimumReleaseAgeBehaviour") == "timestamp-optional":
                waits = False
            elif rule.get("minimumReleaseAgeBehaviour") == "timestamp-required":
                waits = True
        if waits:
            return True
    return False


def stuck_non_hub_images(
    config: dict[str, Any], images: list[tuple[str, str, str]]
) -> list[tuple[str, str]]:
    """Every (path, image) outside Docker Hub whose updates wait forever for a release time."""
    return [
        (rel_path, image)
        for manager, rel_path, image in images
        if is_outside_docker_hub(split_image(image)[0])
        and waits_for_release_age(config, manager, rel_path, image)
    ]


def test_every_non_docker_hub_image_clears_renovate_release_age() -> None:
    config = json.loads((ROOT / ".github/renovate.json").read_text(encoding="utf-8"))
    stuck = stuck_non_hub_images(config, repo_images())
    assert stuck == [], (
        "Renovate gets release timestamps only from Docker Hub, so these wait forever under "
        "minimumReleaseAge; use a Docker Hub image or set minimumReleaseAge to '0 days' in "
        f".github/renovate.json: {stuck}"
    )


def test_detector_catches_non_hub_images_and_respects_rules() -> None:
    df = """
    ARG REG=ghcr.io
    FROM python:3.15-alpine AS base
    FROM base AS app
    COPY --from=base /a /b
    COPY --from=0 /a /b
    COPY --from=astral/uv:0.14.0@sha256:abc /uv /tmp/uv
    COPY --from=${REG}/astral-sh/uv:0.13.10@sha256:def /uv /tmp/uv
    RUN --mount=type=bind,from=quay.io/org/tool:1.0,source=/x,target=/y true
    """
    assert dockerfile_images(df) == [
        "python:3.15-alpine",
        "astral/uv:0.14.0@sha256:abc",
        "ghcr.io/astral-sh/uv:0.13.10@sha256:def",
        "quay.io/org/tool:1.0",
    ]
    assert versions_env_images(
        "# renovate: datasource=docker depName=ghcr.io/org/tool\nTOOL_VERSION=1.2.3\n"
    ) == ["ghcr.io/org/tool:1.2.3"]
    assert all(
        is_dockerfile_name(n)
        for n in ("Dockerfile", "Dockerfile.ci", "app.Dockerfile", "Containerfile", "dockerfile")
    )
    assert not is_dockerfile_name("docker.service")
    assert not is_outside_docker_hub("python")
    assert not is_outside_docker_hub("astral/uv")
    assert not is_outside_docker_hub("docker.io/astral/uv")
    assert is_outside_docker_hub("ghcr.io/astral-sh/uv")
    assert is_outside_docker_hub("mcr.microsoft.com/playwright")
    assert is_outside_docker_hub("localhost:5000/app")

    config = {
        "packageRules": [
            {"matchPackageNames": ["ghcr.io/colincee/**"], "minimumReleaseAge": "0 days"},
            {"matchPackageNames": ["ghcr.io/*"], "minimumReleaseAge": "0 days"},
            {
                "matchFileNames": ["cloudflare.Dockerfile"],
                "matchPackageNames": ["ghcr.io/bare-name/app"],
                "minimumReleaseAge": "0 days",
            },
            {
                "matchPackageNames": ["ghcr.io/minor-only/app"],
                "matchUpdateTypes": ["minor", "patch"],
                "minimumReleaseAge": "0 days",
            },
            {
                "matchPackageNames": ["ghcr.io/rolling/app"],
                "matchUpdateTypes": ["digest"],
                "minimumReleaseAge": "0 days",
            },
            {
                "matchPackageNames": ["ghcr.io/split/app"],
                "matchUpdateTypes": ["major", "minor", "patch"],
                "minimumReleaseAge": "0 days",
            },
            {
                "matchPackageNames": ["ghcr.io/split/**"],
                "matchUpdateTypes": ["digest"],
                "minimumReleaseAge": "0 days",
            },
            {
                "matchPackageNames": ["ghcr.io/re-gated/**"],
                "minimumReleaseAge": "0 days",
            },
            {
                "matchPackageNames": ["ghcr.io/re-gated/app"],
                "matchUpdateTypes": ["major"],
                "minimumReleaseAge": "7 days",
            },
        ]
    }
    images = [
        ("docker-compose", "stacks/a/compose.yaml", "ghcr.io/colincee/app:latest@sha256:1"),
        ("docker-compose", "stacks/a/compose.yaml", "ghcr.io/rolling/app:main@sha256:5"),
        ("docker-compose", "stacks/a/compose.yaml", "ghcr.io/split/app:1.2.3@sha256:6"),
        ("docker-compose", "stacks/a/compose.yaml", "ghcr.io/re-gated/app:1.2.3@sha256:7"),
        ("dockerfile", "stacks/b/Dockerfile", "astral/uv:0.14.0@sha256:2"),
        ("dockerfile", "stacks/b/Dockerfile", "ghcr.io/astral-sh/uv:0.13.10@sha256:3"),
        ("dockerfile", "stacks/tunnel/cloudflare.Dockerfile", "ghcr.io/bare-name/app:1.0.0"),
        ("dockerfile", "stacks/b/Dockerfile", "ghcr.io/minor-only/app:1.0.0@sha256:4"),
        ("github-actions", ".github/workflows/ci.yaml", "mcr.microsoft.com/playwright:v1.0.0"),
    ]
    assert stuck_non_hub_images(config, images) == [
        ("stacks/a/compose.yaml", "ghcr.io/re-gated/app:1.2.3@sha256:7"),
        ("stacks/b/Dockerfile", "ghcr.io/astral-sh/uv:0.13.10@sha256:3"),
        ("stacks/tunnel/cloudflare.Dockerfile", "ghcr.io/bare-name/app:1.0.0"),
        ("stacks/b/Dockerfile", "ghcr.io/minor-only/app:1.0.0@sha256:4"),
        (".github/workflows/ci.yaml", "mcr.microsoft.com/playwright:v1.0.0"),
    ]
