# A Cloudflare change is previewed only by a hand-built run on the Beelink

- Status: open
- Kind: agents
- Cost: 12 hand runs (copy files, build, run with the token) to settle one pull request
- Seen: claude/cloudflare-pulumi, 30 Nov

Pulumi's preview needs the token, which only the Beelink holds, so neither CI nor a reviewer sees what a change to
`stacks/tunnel/cloudflare.py` would do to live Cloudflare. Reviewers also had no Docker or Pulumi to probe with.
