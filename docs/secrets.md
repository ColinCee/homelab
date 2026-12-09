# Secrets

Every secret. Reaching containers: [architecture](architecture.md); restoring: [recovery](recovery.md).

Values live only in [`secrets.sops.yaml`](../secrets.sops.yaml), encrypted to the keys in [`.sops.yaml`](../.sops.yaml)
(desktop, Beelink, offline backup). Deploys write changed ones to `secrets/` ([`render_secrets.py`](../stacks/deploy/render_secrets.py));
[`secrets_listed_test.py`](../checks/secrets_listed_test.py) matches both to the compose files.

- Change one: `sops edit secrets.sops.yaml`, merge. One made on Beelink or in Home Assistant: store it with
  [`store_secret.py`](../stacks/deploy/store_secret.py) and merge, or the next deploy writes the old value back.
- New key: add it to `.sops.yaml`, `sops updatekeys secrets.sops.yaml`, merge. Dropping or leaking one:
  `sops rotate -i secrets.sops.yaml`, then change every value, as old ciphertext stays public.

| `secrets/` file | Used by | Gives |
| --- | --- | --- |
| `agents_password` | observability | Agents' read-only gateway login |
| `alertmanager_password` | observability | Alertmanager's login (`make_login.py`) |
| `alertmanager_web_config` | observability | Its hash (`make_login.py`) |
| `cf_tunnel_token` | tunnel | Runs the Cloudflare Tunnel |
| `cloudflare_api_token` | tunnel | Changes the zone's settings, rules, DNS, routes and Access |
| `cloudflare_tunnel_read_token` | tunnel | Reads tunnels, to count the Beelink tunnel's connectors |
| `github_webhook_secret` | deploy | Signs GitHub's rings of the doorbell |
| `grafana_admin_password` | observability | Grafana's admin |
| `grafana_secret_key` | observability | Grafana's signing key |
| `healthchecks_ping_url` | observability | Incidents relay's dead-man ping |
| `homeassistant_metrics_token` | observability | Reads Home Assistant's metrics (made in Home Assistant) |
| `incidents_discord_bot_token` | observability | Homelab's Discord bot |
| `oncall_fire_token` | observability | Starts the on-call routine |
| `public_stats_key` | observability | Signs public stats |
| `r2_access_key_id` | backup | R2 login, with the next two |
| `r2_account_id` | backup | |
| `r2_secret_access_key` | backup | |
| `restic_password` | backup | Decrypts every backup |
| `stats_password` | observability | Public stats' gateway login |

Elsewhere: `secrets/homeassistant_agent_token` (agents' Home Assistant control; remade by
`stacks/home-assistant/create-agent-token.sh`), the CI runner's `/etc/homelab-ci/github-token`, and the claude.ai Homelab
environment's network secrets: `observe.colincheung.dev` (gateway login, Cloudflare Access service token), `discord.com` (bot token).
