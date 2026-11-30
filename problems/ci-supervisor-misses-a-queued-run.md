# The CI supervisor can miss a queued run, so its job waits until rerun

- Status: open
- Kind: agents
- Cost: one pull request's check queued 6 minutes with 2 of 3 slots free, until cancelled and rerun
- Seen: claude/homelab-endpoint-security-85cf0e, 30 Nov

Run 46474407598 showed `queued` (`/actions/runs/<id>`, its job queued with the `homelab-fc` labels), yet
`/actions/runs?status=queued`, `pending` and `in_progress` all listed nothing, and `machines.json` said `queued: 0`.
`find_queued` in `ci-runner/supervisor/github_api.py` reads only those filtered listings. A rerun was listed at once.
