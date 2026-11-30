# Cloudflare settings as Pulumi in Python

Chosen: Pulumi's Python SDK with `pulumi-cloudflare`, written in its `...Args` classes, checked by ty and applied by
the tunnel stack's `cloudflare` service. Measured on a Windows PC on 30 Nov 2026, with a dummy token and no
writes: median of 5 interleaved runs after a warm-up, the four planted mistakes in the rate limit rule.

## Lost, and why

- **OpenTofu or Terraform (provider 5.29):** caught 3 of 4 before apply; a misspelled field inside the
  provider's nested objects was dropped silently. Fastest (validate 0.5 s, plan 2.3 s), but a third language.
- **Pulumi in TypeScript:** Pulumi's TypeScript handling crashed under TypeScript 7; with Node stripping types
  instead, a preview alone dropped misspelled fields.
- **Pulumi in Go:** the compiler caught 3 of 6, as ty did, and missed a missing required field that ty caught. First
  build 94 s against ty's 1.3 s; 2.6 GB of modules and build cache against 141 MB; 27% more code.
- **Alchemy 2.0:** beta; cannot plan without the live API; accepted values typed as any string.
- **CDKTF:** archived on 10 Dec 2025.

## Traps

- A zone ruleset holds all of its phase's rules: one added in the dashboard is removed within the hour.
- `pulumi-cloudflare` follows Cloudflare's Terraform provider, whose 5.29.0 minor listed eight breaking changes, so
  Renovate does not merge it alone.
- Pulumi uses a provider plugin found on `PATH` as is, which lets its home be a tmpfs in the read-only container.
- The provider clears Access settings the code leaves out, so Cloudflare's defaults are written in; it cannot read
  back two bot settings, so those stay out.
- Email Routing's forwarding rules name a private inbox, and the tunnel and Access service token hold secrets the
  state would keep: they stay in the dashboard.
