# Architecture

How the Beelink's parts connect: the one home for what the code does not say. Code comments point to these
sections; hand steps after a failure are in [recovery](recovery.md).

![Architecture](architecture.svg)

## Deploys

- **Merging is deploying.** GitHub's push webhook (signed, set by hand) rings the
  [doorbell](../stacks/deploy/doorbell.py) through the tunnel.
  [`deploy-main`](../stacks/deploy/deploy_main.py), on each ring and every 15 minutes, fetches `main`, refuses one
  that dropped the deployed commit, and runs [`deploy.sh`](../stacks/deploy/deploy.sh) for stacks changed since the last
  full deploy ([`deploy.py`](../stacks/deploy/deploy.py)) or reading a changed secret, until `main` stops moving. No code
  from GitHub runs on the Beelink to deploy.
- **Who may deploy.** Whoever merges to `main`: a pull request with green checks, admins included.
- **Images others publish.** Renovate merges a new flight tracker image alone only when it is signed as built by
  that repository's `deploy.yml` on `main`, on GitHub's runners ([`signed_images.py`](../checks/signed_images.py));
  only Colin's review merges backend or workflow changes there (its `CODEOWNERS` and a ruleset). GitHub vouches for
  the running job and Sigstore certifies a key for minutes, so there is no stored key to steal.
- **A stack** is `stacks/<name>/compose.yaml`, found by the deploy with no registry:
  - images pinned, `restart: unless-stopped`, admin ports bound to the Tailscale address, host networking only when
    needed;
  - `labels: {homelab.config-hash: ${CONFIG_HASH_<SERVICE>:-}}` on a service that reads a mounted file without reloading,
    and `init: true` when its main process ignores SIGTERM as PID 1; `homelab.deploy: start-first` for no
    gap at a deploy ([`deploy.py`](../stacks/deploy/deploy.py));
  - each secret a Compose `secrets:` file from `../../secrets/` (all listed in [secrets](secrets.md)), never in
    `environment:`, which `docker inspect` shows;
  - `systemd/<stack>-*.service` with a `.timer` or `.path` install as user units (the host has linger on) and write
    `*.prom` files to `/var/lib/homelab-metrics` for Alloy;
  - another stack's network is joined as `external: true`.
- **Removing a stack:** deleting its folder removes nothing from the host. Stop its timers and containers by hand,
  keep volumes until their data is backed up, then delete the folder and
  `/var/lib/homelab-metrics/deploy-<stack>.prom`.

## Network and access

- Nothing accepts an internet connection. Admin pages bind to the Tailscale address, which Docker waits for
  at boot ([`tailscale.conf`](../beelink/docker/tailscale.conf)). Who may reach what is the tailnet policy
  ([`tailscale_policy.py`](../tailnet/tailscale_policy.py)); addresses and `.internal` names are in the
  reaching-homelab-devices skill.
- Public only through the outbound [tunnel](../stacks/tunnel/compose.yaml): routes take
  `api.colincheung.dev` to `backend:8000` and `deploy.colincheung.dev/ring` to `doorbell:8080` on the `tunnel`
  network with no way out; `observe.colincheung.dev` to the gateway, behind Cloudflare Access.
- **Cloudflare**'s setup is [code](../stacks/tunnel/cloudflare.py), applied hourly; dashboard edits revert, except
  mail forwarding's ([ADR 0003](adr/0003-cloudflare-config.md)); `mise run cloudflare:preview` previews a change.
- Docker's bridge containers and the CI VMs reach the internet, not the host, LAN or tailnet: two nftables tables in
  [`homelab-ci.nft`](../ci-runner/net/homelab-ci.nft). A service that needs
  the host uses host networking, as Home Assistant, the probes and `internal-names` do.

## CI runner

CI for Colin's own jobs, each in a Firecracker VM, thrown away after one job. Why Firecracker,
and how fast: [ADR 0002](adr/0002-ci-runner.md).

| `runs-on` | VM |
|---|---|
| `[self-hosted, linux, x64, homelab-fc]` | Its size by load ([`vms.py`](../ci-runner/supervisor/vms.py), `vm_size`); the repo's cache disk |
| add `fc-cache-<owner>--<name>` | Another served repo's cache disk |

- The image carries the usual tools ([`rootfs/`](../ci-runner/rootfs/), versions in
  [`versions.env`](../ci-runner/versions.env)), so a job needs no setup actions. Each VM gets its repo's cache disk
  at `/cache`, from the default branch's last green push, 6 GiB free; a job saves it with
  [`fc-cache`](../.github/actions/fc-cache/action.yml) as its last step. Do not also restore GitHub's caches.
- Served, with no other writer: private repos the token sees, and `PUBLIC_REPOS`
  ([`github_api.py`](../ci-runner/supervisor/github_api.py)) while GitHub holds outside contributors' runs for approval. A
  runner takes any queued job of its repo, so the VMs' guard ([`runner_job_guard.py`](../ci-runner/rootfs/runner_job_guard.py))
  kills a public repo's job unless Colin started it from the repo.
- The home's services come first: a VM starts only while it leaves the memory reserve and the disk is not busy, and
  VMs run at CPU weight 20 against the services' 100. How long runs take: [`ci_times.py`](../ci-runner/run-times/ci_times.py) traces each run and alerts
  when main slows.
- Changes go in by merging: `homelab-ci-update.timer` installs main within minutes; running jobs carry on
  ([`update.py`](../ci-runner/update.py)). Slots, standby VMs and the memory reserve live in `/etc/homelab-ci/`; slots change only through `SLOTS=<n> install_host.py`, after which
  the host load-tests the count. Run any wait on the Beelink as a named systemd unit, never a loop on your own SSH
  connection.
- Host units run `homelab-python3`, the `mise.toml` Python, which `install_host.py` links after a hash check. It and
  `update.py` stay on the system's 3.12 to repair it, as do the deploy scripts, which need its `python3-yaml`.
- [`audit.py`](../ci-runner/host-tests/audit.py) gates every Firecracker, kernel or runner upgrade.

## Monitoring and alerts

Alloy collects metrics into Prometheus, and logs and [OBI's](../stacks/observability/obi/obi.yaml) container traces into
VictoriaLogs (90 days) and VictoriaTraces (30), stacks and host units only (Docker keeps 100 MB a container,
[`daemon.json`](../beelink/docker/daemon.json));
Grafana shows them at `http://grafana.internal` ([ADR 0001](adr/0001-observability-stack.md)). Readers reach the
stores only through the read-only gateway ([`Caddyfile`](../stacks/observability/gateway/Caddyfile), port 5081),
agents as `agents`. Dashboards: the building-dashboards skill.

**Observed** means:

- each container and host unit has one name, its Compose service or unit, as `service_name`, `service.name` and
  `job` ([check](../checks/service_names_test.py)); a log's `trace_id` and a metric's exemplar open their trace, a
  span its logs and metrics ([`datasources.yaml`](../stacks/observability/grafana/datasources.yaml));
- spans keep no URL, which can hold a secret ([check](../stacks/observability/alloy_test.py));
- every program logs JSON or Alloy wraps it ([check](../stacks/telemetry/json_logs_test.py)); Python logs, writes
  metrics, reads secrets, calls HTTP and sends traces only through [`telemetry`](../stacks/telemetry/telemetry.py)
  ([check](../stacks/telemetry/telemetry_test.py));
- OBI traces every container but the telemetry path's; a host job with steps (deploy, backup, upkeep, the history
  copy) sends one trace per run, a span per step;
- every container is read-only with a memory limit, healthcheck and no capabilities, or is listed with its reason
  ([check](../checks/compose_conventions_test.py));
- every metrics file has a promise or a stated reason ([check](../stacks/observability/slos_test.py)).

| Problem | Who warns |
|---|---|
| The Beelink off, or alerting stopped | `watchdog`: the relay pings Healthchecks.io, which emails and posts when pings stop |
| A rule failing | "An alert rule is failing" |
| Someone else on the Beelink | The `intrusion` rules, over what [`security_facts.py`](../beelink/security/security_facts.py) writes each minute |
| A deploy failed | "Main not deployed" |
| The blog's Shipped chart not updating | `shipped-chart-stale`; the blog Worker's Cloudflare logs say why |

**The alert standard.** An alert exists only if something is harmed now or soon, Colin can act on it, and the post
says what to do; anything else is a dashboard number. It waits out a blip (`for`, or its query's window) unless one
occurrence is the harm (`AT_ONCE`, `alert_rules_test.py`). A broken one is a bug: fix the cause. A cleared post is
archived unless the agent's "Needs you" names a step. [Rules](../stacks/observability/prometheus/) post through
[Alertmanager](../stacks/observability/alertmanager/alertmanager.yml) (no port: `docker exec observability-alertmanager-1
amtool alert query`) and the relay to Discord's #incidents.

**Errors are bugs.** A healthy service logs no error or fatal line; errors in two of the last 24 clock hours post
`errors-logged`. A failed call warns until it lasts or is refused ([`Failures`](../stacks/telemetry/telemetry.py)).
A wrong level is fixed in the program, else mapped for one service in
[`config.alloy`](../stacks/observability/config.alloy) under its reason (`alloy_test.py` checks).

| Level | When | Post |
|---|---|---|
| `now` | A service is down, data is being lost, or something is full within 24 h | Mentions Colin |
| `week` | Something is running out or slipping | No mention |

**Incidents.** The [relay](../stacks/observability/incidents/relay.py) gives each rule one #incidents post and
starts a claude.ai routine on it ([`homelab-oncall`](../.github/skills/homelab-oncall/SKILL.md)), which reads the
gateway at `observe.colincheung.dev`; its environment adds the logins. It acts as Colin, merging only fixes that run
no code ([`agent_scope.py`](../checks/agent_scope.py)): a guard against mistakes, not his login.

- A rule clears after 10 clear minutes; a return inside them is the same alert.
- Promises in [`slos.yml`](../stacks/observability/prometheus/slos.yml) alert, thresholds from their normal ([`baseline.py`](../stacks/observability/prometheus/baseline.py));
  [`slos.py`](../stacks/observability/prometheus/slos.py) makes rules and tests.
- "Beelink metrics stopped" holds back every alert that reads Alloy's metrics.
- Noise budget: at most one post a day over 14 days. Replay a new or looser rule:
  `GATEWAY_LOGIN=agents@homelab.internal:<password> uv run python stacks/observability/prometheus/replay.py 14`.
  Test rules with promtool (`stacks/observability/alert_rules_test.py`), never with fake events.

Traps:

- Host metrics carry `job="integrations/unix"` and include the CI VMs; the VMs' own are `job="homelab-ci-vm"`,
  only while a VM runs.
- Caddy, CoreDNS and Home Assistant serve metrics only on loopback: `host-metrics` scrapes them from the host network;
  [`probes.py`](../stacks/observability/probes.py) checks them for the alerts.
- `loki.secretfilter` in [`config.alloy`](../stacks/observability/config.alloy) redacts the secrets it recognises;
  one in another form still reaches the log store.

## Backups

[restic](../stacks/backup/backup.py) runs nightly at 02:30 UTC into the Cloudflare R2 bucket `beelink-backups`,
encrypted: Home Assistant's config and a consistent copy of its history, the flight tracker's heatmap volume, and
`~/pc-backups`, which the PC's nightly task fills from projects' `backup.toml`
([`pc_backup.py`](../stacks/backup/pc_backup.py); `--install` sets the task). Everything else is in Git or disposable. It reads back every byte on Sundays, and uploads at most 8 GB (R2 bills past 10).
Without `restic_password` ([secrets](secrets.md)) nothing decrypts. A monthly upkeep test-restores a file. Restoring: [recovery](recovery.md).

## Public stats

`public-stats` pushes some numbers and the deployed stacks every 5 minutes, Ed25519-signed, to the blog's home
page (colincheung.dev/homelab.json). Coarse, since anyone can poll and keep history: fields and why in
[`public_stats.py`](../stacks/observability/public-stats/public_stats.py), the key and rotation in
[`public_stats_key.py`](../stacks/observability/public-stats/public_stats_key.py). The blog's Worker refuses
unknown fields: deploy a new one there first, then merge it here.
