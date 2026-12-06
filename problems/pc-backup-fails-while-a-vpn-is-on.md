# The PC backup fails while the PC's VPN is connected

- Cost: one manual backup run failed; a night with the VPN on would fail the same way
- Seen: claude/nice-allen-56a5a6, 6 Dec

With the VPN app connected, `tailscale file cp <file> beelink:` exits 1 with `502 Bad Gateway`. `tailscale ping`
(disco, TSMP and ICMP) still answers, but a TCP connection to the Beelink's peer API port is refused, so Taildrop
cannot hand the file over. Whether the VPN's firewall blocks the tailnet range is a guess, not proven.
