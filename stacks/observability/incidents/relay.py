"""Gives each alert rule one post in Discord's #incidents forum and starts the cloud on-call agent
on it (docs/architecture.md, "Monitoring and alerts").

Alertmanager sends each rule's firing series here together (alertmanager.yml). A rule's first
series opens a post tagged Firing, mentioning Colin if it is `now`, listing every series firing with
it, and fires the agent's routine once; a series that joins later is said in the same post, with no
new run, so one cause behind many series (17 November 2026: 22 services at once) is one post and one
run; repeats change nothing; the last series' end tags it Cleared. A number back in bounds is not
a fixed cause, so only a verdict (homelab-oncall, "Verdict"), read when the alert clears or posted
with `verdict` below, tags it Done or Noise and archives it, or tags it Needs you. The watchdog is
passed on to Healthchecks.io as a ping, so a dead relay stops the pings, and a failing one stops
the watchdog (rules.yml). It takes an alert only with Alertmanager's login (from_alertmanager).

A session reads and settles posts with the relay's bot, whose token stays here, through
`ssh beelink docker exec -i observability-incidents-1 python3 -I /relay.py`:

    open              the posts not archived
    read THREAD       a post's messages
    verdict THREAD    posts the verdict on stdin and settles the post
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import re
import sys
import urllib.error
import urllib.parse
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from http.server import HTTPServer
from pathlib import Path
from typing import Any

import telemetry

PORT = 8080
COLIN = "124131392207454208"
DISCORD = "https://discord.com/api/v10"
# Anthropic's per-routine token starts runs only; the routine id is not a secret.
FIRE = "https://api.anthropic.com/v1/claude_code/routines/{routine}/fire"
# A Beelink outage fires about ten alerts at once; past this, posts still open without the agent.
RUNS_PER_DAY = 12
# A return this soon after clearing reopens the same post, with no new run, so a flapping alert
# takes one post and one run; after a verdict that left Colin nothing to do, its cause was settled,
# so a return may be another and starts a run.
REOPEN_WITHIN = timedelta(days=1)
# A firing alert repeats at least daily (alertmanager.yml, repeat_interval); one unseen for longer
# was held back by an inhibit rule, which never sends its end, so its post is forgotten.
FORGET_AFTER = timedelta(days=3)
# Label values reach the agent's prompt. These rules' labels carry text from outside the Beelink
# (intrusion.yml: ssh-login-elsewhere, ci-host-updated), so theirs never do.
OUTSIDE = frozenset({"user", "from", "device", "author", "commit"})
PLAIN = re.compile(r"[\w.:/@-]{0,64}")
# Series listed in a post; more are counted, so a post reads at a glance.
LISTED_MAX = 5
# The newest messages a post's verdict is looked for in.
VERDICT_WITHIN = 50
# A verdict is three lines this long at most, so a post reads at a glance.
VERDICT_LINE_MAX = 120
VERDICT_HEAD = re.compile(r"^\W*(resolved|noise)\s*:\s*\S", re.IGNORECASE)
# A verdict's kind, and the tag it sets when Colin has no step left.
SETTLED = {"resolved": "Done", "noise": "Noise"}
NOT_STARTED = "On-call agent not started:"
EXPLORE = "http://grafana.internal/explore?schemaVersion=1&orgId=1&panes="

# Discord's answer: an object, or a list for a post's messages.
Discord = Callable[[str, str, dict[str, Any] | None], Any]
Fire = Callable[[str], str]
Ping = Callable[[], None]
FAILED = (OSError, KeyError, ValueError, TypeError, AttributeError)
# Calls to one service failing this long are an error, not a blip (telemetry.Failures): Alertmanager
# sends a failed alert again within minutes, and the watchdog pings each minute.
LASTING_S = 300


log = logging.getLogger("incidents")


def _tracked[**P, R](call: Callable[P, R], failures: telemetry.Failures) -> Callable[P, R]:
    """CALL, ending FAILURES' run of failures each time it succeeds."""

    def tracked(*args: P.args, **kwargs: P.kwargs) -> R:
        result = call(*args, **kwargs)
        failures.ok()
        return result

    return tracked


class Relay:
    def __init__(
        self,
        state_file: Path,
        forum: str,
        guild: str,
        discord: Discord,
        fire: Fire,
        ping: Ping,
    ) -> None:
        self.state_file = state_file
        self.forum = forum
        self.guild = guild
        # Each is reached over the internet, so a drop of the home link fails a call or two.
        self.discord_failures = telemetry.Failures(LASTING_S)
        self.routine = telemetry.Failures(LASTING_S)
        self.healthchecks = telemetry.Failures(LASTING_S)
        self.discord = _tracked(discord, self.discord_failures)
        self.fire = _tracked(fire, self.routine)
        self.ping = _tracked(ping, self.healthchecks)
        self._tags: dict[str, str] | None = None
        self.state = self._load()

    def handle(self, payload: object) -> int:
        alerts = payload.get("alerts") if isinstance(payload, dict) else None
        if not isinstance(alerts, list) or not alerts or not all(_is_alert(a) for a in alerts):
            return 400
        rules: dict[str, list[dict[str, Any]]] = {}
        for alert in alerts:
            if alert["labels"].get("alertname") == "watchdog":
                self._watchdog(alert)
                continue
            rules.setdefault(str(alert["labels"].get("alertname", "")), []).append(alert)
        for rule, series in rules.items():
            if not self._handle_rule(rule, series):
                # Alertmanager sends it again; what was saved lets the retry finish the job.
                return 502
        return 200

    def _handle_rule(self, rule: str, series: list[dict[str, Any]]) -> bool:
        firing = [a for a in series if a["status"] == "firing"]
        post = self.state["posts"].get(rule)
        if post and not post["cleared"]:
            return self._update(post, firing)
        return self._open(rule, firing) if firing else True

    def _watchdog(self, alert: dict[str, Any]) -> None:
        if alert["status"] != "firing":
            return
        try:
            self.ping()
        except FAILED as e:
            # Never a 502: Alertmanager would count the relay as failing and stop the watchdog
            # for an hour, which Healthchecks.io would page as alerting down.
            log.log(
                self.healthchecks.level(e), "cannot ping Healthchecks.io", extra={"error": str(e)}
            )

    def _update(self, post: dict[str, Any], firing: list[dict[str, Any]]) -> bool:
        """An open post: says the series that join it, and clears once none fires. Each
        notification carries every firing series but the inhibited, which never send their end,
        so the series are those it carries."""
        joined = [a for a in firing if a["fingerprint"] not in post["series"]]
        if joined:
            self._say(post["thread"], _listed("Also firing:", joined)[:2000])
        post["series"] = sorted(a["fingerprint"] for a in firing)
        post["seen"] = _now().isoformat()
        if not post["series"]:
            marked = self._retag(post["thread"], "Cleared")
            if marked is False:
                return False
            post["cleared"] = _now().isoformat()
            log.info("cleared a post", extra={"post": post["thread"]})
            if marked:
                self.settle(post["thread"], since=post.get("since", ""))
        self._save()
        return True

    def settle(self, thread: str, since: str = "") -> str | None:
        """Tags a post from its newest verdict given SINCE its alert last fired, so one from
        before a return never closes it, and archives it unless Colin has a step left: archived,
        it stays searchable. The tag set, None while it has no verdict or cannot be read, so the
        post stays in the list, which errs toward Colin seeing it."""
        try:
            messages = self.discord(
                "GET", f"/channels/{thread}/messages?limit={VERDICT_WITHIN}", None
            )
            found = _newest_verdict(messages, thread, since)
            if found is None:
                return None
            kind, step = found
            tag = "Needs you" if step else SETTLED[kind]
            self.discord("PATCH", f"/channels/{thread}", {"archived": False, **self._tags_for(tag)})
            if not step:
                self.discord("PATCH", f"/channels/{thread}", {"archived": True})
        except FAILED as e:
            level = self.discord_failures.level(e)
            log.log(level, "cannot settle a post", extra={"post": thread, "error": str(e)})
            return None
        log.info("settled a post", extra={"post": thread, "tag": tag})
        return tag

    def _open(self, rule: str, firing: list[dict[str, Any]]) -> bool:
        alert = firing[0]
        series = sorted(a["fingerprint"] for a in firing)
        post = self.state["posts"].get(rule)
        recent = post and _now() - datetime.fromisoformat(post["cleared"]) < REOPEN_WITHIN
        if recent and (settled := self._settled(post)) is None:
            return False
        if recent:
            marked = self._retag(post["thread"], "Firing", "Firing again.", _mentions(alert))
            if marked is False:
                return False
            if marked:
                now = _now().isoformat()
                post.update(seen=now, since=now, cleared=None, series=series)
                self._save()
                if settled:
                    self._say(post["thread"], self._start_agent(firing, post["thread"]))
                return True
        try:
            thread = self.discord(
                "POST",
                f"/channels/{self.forum}/threads",
                {
                    "name": _title(firing)[:100],
                    "message": {
                        "content": _post(firing),
                        "allowed_mentions": _mentions(alert),
                    },
                    **self._tags_for("Firing"),
                },
            )["id"]
        except FAILED as e:
            log.log(
                self.discord_failures.level(e),
                "cannot open a post",
                extra={"alertname": alert["labels"].get("alertname"), "error": str(e)},
            )
            return False
        self.state["posts"][rule] = {
            "thread": thread,
            "seen": _now().isoformat(),
            "cleared": None,
            "series": series,
        }
        self._save()
        log.info(
            "opened a post", extra={"post": thread, "alertname": alert["labels"].get("alertname")}
        )
        self._say(thread, self._start_agent(firing, thread))
        return True

    def _retag(
        self, thread: str, tag: str, text: str = "", mentions: dict[str, list[str]] | None = None
    ) -> bool | None:
        """Whether the post took the change; None when it is gone, deleted by hand, so a return
        opens a new one."""
        try:
            # Discord archives an idle post, and an archived one takes no message or tag change.
            self.discord("PATCH", f"/channels/{thread}", {"archived": False, **self._tags_for(tag)})
            if text:
                self.discord(
                    "POST",
                    f"/channels/{thread}/messages",
                    {
                        "content": _mention(mentions) + text,
                        "allowed_mentions": mentions or {"parse": []},
                    },
                )
        except urllib.error.HTTPError as e:
            if e.code == 404:
                log.info("a post was deleted", extra={"post": thread})
                return None
            level = self.discord_failures.level(e)
            log.log(
                level, "cannot mark a post", extra={"post": thread, "tag": tag, "error": str(e)}
            )
            return False
        except FAILED as e:
            level = self.discord_failures.level(e)
            log.log(
                level, "cannot mark a post", extra={"post": thread, "tag": tag, "error": str(e)}
            )
            return False
        return True

    def _settled(self, post: dict[str, Any]) -> bool | None:
        """Whether the post has a verdict since its alert last fired that left Colin no step; None
        when it cannot be read, so Alertmanager's retry asks again. A deleted post counts."""
        thread = post["thread"]
        try:
            messages = self.discord(
                "GET", f"/channels/{thread}/messages?limit={VERDICT_WITHIN}", None
            )
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return True
            log.log(self.discord_failures.level(e), "cannot read a post", extra={"post": thread})
            return None
        except FAILED as e:
            log.log(self.discord_failures.level(e), "cannot read a post", extra={"post": thread})
            return None
        found = _newest_verdict(messages, thread, post.get("since", ""))
        return found is not None and not found[1]

    def _start_agent(self, firing: list[dict[str, Any]], thread: str) -> str:
        runs = self.state["runs"]
        today = _now().date().isoformat()
        if runs["day"] != today:
            runs.update(day=today, count=0)
        if runs["count"] >= RUNS_PER_DAY:
            return f"{NOT_STARTED} {RUNS_PER_DAY} runs today already."
        try:
            url = self.fire(
                _snapshot(firing, f"https://discord.com/channels/{self.guild}/{thread}")
            )
        except FAILED as e:
            # No retry: a fire has no idempotency key, so a retry could start two runs.
            level = self.routine.level(e)
            log.log(level, "cannot start the on-call agent", extra={"error": str(e)})
            return f"{NOT_STARTED} the relay could not reach its routine (see its log)."
        runs["count"] += 1
        self._save()
        log.info("started the on-call agent", extra={"session": url})
        return f"[On-call agent]({url})"

    def _say(self, thread: str, text: str) -> None:
        try:
            self.discord(
                "POST",
                f"/channels/{thread}/messages",
                {"content": text, "allowed_mentions": {"parse": []}},
            )
        except FAILED as e:
            level = self.discord_failures.level(e)
            log.log(level, "cannot post", extra={"post": thread, "error": str(e)})

    def _tags_for(self, name: str) -> dict[str, list[str]]:
        """The tag to set, or none when the forum's tags cannot be read: never an empty list,
        which would clear the post's tags."""
        if self._tags is None:
            try:
                forum = self.discord("GET", f"/channels/{self.forum}", None)
                self._tags = {t["name"]: t["id"] for t in forum.get("available_tags", [])}
            except FAILED as e:
                level = self.discord_failures.level(e)
                log.log(level, "cannot read the forum's tags", extra={"error": str(e)})
                return {}
        if name not in self._tags:
            log.error("the forum has no such tag", extra={"tag": name})
            self._tags = None
            return {}
        return {"applied_tags": [self._tags[name]]}

    def _load(self) -> dict[str, Any]:
        try:
            state = json.loads(self.state_file.read_text(encoding="utf-8"))
        except OSError, ValueError:
            state = {}
        state.setdefault("posts", {})
        state.setdefault("runs", {"day": "", "count": 0})
        return state

    def _save(self) -> None:
        now = _now()
        self.state["posts"] = {
            k: v
            for k, v in self.state["posts"].items()
            if (
                now - datetime.fromisoformat(v["cleared"]) < REOPEN_WITHIN
                if v["cleared"]
                else now - datetime.fromisoformat(v["seen"]) < FORGET_AFTER
            )
        }
        telemetry.replace_file(self.state_file, json.dumps(self.state))


def _is_alert(alert: object) -> bool:
    return (
        isinstance(alert, dict)
        and alert.get("status") in ("firing", "resolved")
        and isinstance(alert.get("fingerprint"), str)
        and isinstance(alert.get("labels"), dict)
        and isinstance(alert.get("annotations"), dict)
    )


def verdict(text: str) -> tuple[str, str] | None:
    """A verdict's kind and Colin's step ("" for none), or None when TEXT is not one:

    ✅ Resolved: the cause, in a line        or   🔇 Noise: why it is not a fault
    Fix: the change and its pull request, or nothing
    You: Colin's one step, or nothing
    """
    lines = text.strip().splitlines()
    if len(lines) != 3 or any(len(line) > VERDICT_LINE_MAX for line in lines):
        return None
    head = VERDICT_HEAD.match(lines[0])
    if not head or not lines[1].startswith("Fix:") or not lines[2].startswith("You:"):
        return None
    step = lines[2].removeprefix("You:").strip(" .")
    return str(head[1]).lower(), "" if step.lower() in ("nothing", "none", "") else step


def _newest_verdict(messages: object, thread: str, since: str = "") -> tuple[str, str] | None:
    """The newest verdict in MESSAGES, newest first as Discord lists them, given after SINCE. The
    post's own first message, which shares its id, is never one."""
    for message in messages if isinstance(messages, list) else []:
        if not isinstance(message, dict) or message.get("id") == thread:
            continue
        if since and _at(message.get("timestamp")) <= datetime.fromisoformat(since):
            return None
        found = verdict(str(message.get("content", "")))
        if found:
            return found
    return None


def _at(timestamp: object) -> datetime:
    """When Discord says a message was sent."""
    return datetime.fromisoformat(str(timestamp))


def _now() -> datetime:
    return datetime.now(UTC)


def _labels(alert: dict[str, Any]) -> dict[str, str]:
    return {
        k: v if k not in OUTSIDE and PLAIN.fullmatch(str(v)) else "(withheld)"
        for k, v in alert["labels"].items()
    }


def _mentions(alert: dict[str, Any]) -> dict[str, list[str]]:
    """Colin, while an alert that needs him now fires; no one else, whatever the text says."""
    users = [COLIN] if alert["labels"].get("level") == "now" else []
    return {"parse": [], "users": users}


def _mention(mentions: dict[str, list[str]] | None) -> str:
    return "".join(f"<@{u}> " for u in (mentions or {}).get("users", []))


def _series(alert: dict[str, Any]) -> list[str]:
    """The label values that tell a rule's series apart."""
    labels = _labels(alert)
    return [v for k, v in sorted(labels.items()) if k not in ("alertname", "level")]


def _shown(alert: dict[str, Any]) -> str:
    a = alert["annotations"]
    value = a.get("value", "")
    return "no data" if re.fullmatch(r"-1(\.0*)?", value) else f"{value}{a.get('unit', '')}"


def _where(alert: dict[str, Any]) -> str:
    return " · ".join([*_series(alert), f"**{_shown(alert)}**"])


def _listed(head: str, series: list[dict[str, Any]]) -> str:
    """HEAD and a line per series, the first LISTED_MAX, so the post's advice stays under
    Discord's 2000 characters."""
    lines = [f"- {_where(s)}" for s in series[:LISTED_MAX]]
    if len(series) > LISTED_MAX:
        lines.append(f"- and {len(series) - LISTED_MAX} more")
    return "\n".join([head, *lines])


def _title(firing: list[dict[str, Any]]) -> str:
    alert = firing[0]
    name = alert["annotations"].get("title") or _labels(alert).get("alertname", "alert")
    if len(firing) > 1:
        return f"{name} · {len(firing)} at once"
    return " · ".join([name, *_series(alert)])


def _post(firing: list[dict[str, Any]]) -> str:
    """The number, its harm and links: what to do is the agent's, which reads it from the rule."""
    alert = firing[0]
    a = alert["annotations"]
    measure = a.get("measure", "Value")
    one = f"{measure}: **{_shown(alert)}**"
    head = _listed(f"{measure}:", firing) if len(firing) > 1 else one
    links = [f"[Logs]({_explore(a['logs'])})"] if a.get("logs") else []
    links += [f"[Graph]({a['dashboard']})"] if a.get("dashboard") else []
    lines = [head, f"Risk: {a.get('harm', '')}", " · ".join(links)]
    # The mention first, so the cut never drops it.
    return (_mention(_mentions(alert)) + "\n".join(line for line in lines if line))[:2000]


def _explore(query: str) -> str:
    """Grafana's Explore on the Logs data source, the last hour of QUERY's lines."""
    source = {"type": "victoriametrics-logs-datasource", "uid": "logs"}
    query_ = {"refId": "A", "datasource": source, "expr": query, "queryType": "instant"}
    pane = {"datasource": "logs", "queries": [query_], "range": {"from": "now-1h", "to": "now"}}
    return EXPLORE + urllib.parse.quote(json.dumps({"a": pane}, separators=(",", ":")))


def _snapshot(firing: list[dict[str, Any]], post: str) -> str:
    keep = ["title", "measure", "value", "unit", "harm", "action", "dashboard"]
    alert = firing[0]
    labels = _labels(alert)
    # `logs` holds a label's value (rules.yml, errors-logged): it goes only when every label does.
    if "(withheld)" not in labels.values():
        keep.append("logs")
    return json.dumps(
        {
            "labels": labels,
            "also_firing": [_labels(a) for a in firing[1:]],
            "annotations": {k: v for k, v in alert["annotations"].items() if k in keep},
            "startsAt": alert.get("startsAt"),
            "post": post,
        },
        indent=1,
    )


def from_alertmanager(header: str | None, password: str) -> bool:
    """Whether a request carries Alertmanager's login (alertmanager.yml, http_config). The relay's
    network is internal, but the host's own network reaches any container, so anything on the
    Beelink could otherwise post an alert, whose text starts the on-call agent."""
    return hmac.compare_digest((header or "").encode(), f"Bearer {password}".encode())


def _request(url: str, method: str, headers: dict[str, str], body: dict[str, Any] | None) -> Any:  # noqa: ANN401 - Discord's JSON, as its API documents it
    # Two tries at most: Alertmanager stops waiting after about a minute, and retries itself.
    answer = telemetry.http_json(
        url, method=method, body=body, headers=headers, timeout=10, tries=2
    )
    return answer or {}


def _command(relay: Relay, argv: list[str]) -> int:
    """A session's command, answered on stdout for it to read."""
    out = sys.stdout.write
    match argv:
        case ["open"]:
            relay._tags_for("Firing")
            tags = {v: k for k, v in (relay._tags or {}).items()}
            threads = relay.discord("GET", f"/guilds/{relay.guild}/threads/active", None)
            for t in threads.get("threads", []):
                if t.get("parent_id") == relay.forum:
                    tag = ", ".join(tags.get(i, i) for i in t.get("applied_tags", []))
                    out(f"{t['id']}  {tag:10}  {t.get('name', '')}\n")
        case ["read", thread]:
            messages = relay.discord("GET", f"/channels/{thread}/messages?limit=50", None)
            for m in reversed(messages if isinstance(messages, list) else []):
                out(f"--- {m.get('timestamp', '')[:16]}\n{m.get('content', '')}\n")
        case ["verdict", thread]:
            text = sys.stdin.read().strip()
            if verdict(text) is None:
                sys.stderr.write(f"Not a verdict:{verdict.__doc__}\n")
                return 2
            relay.discord(
                "POST",
                f"/channels/{thread}/messages",
                {"content": text, "allowed_mentions": {"parse": []}},
            )
            out(f"{relay.settle(thread) or 'posted; not settled (see the log)'}\n")
        case _:
            sys.stderr.write(f"{__doc__}\n")
            return 2
    return 0


def main(argv: list[str]) -> int:
    bot = {
        "Authorization": f"Bot {telemetry.secret('incidents_discord_bot_token')}",
        "User-Agent": "DiscordBot (homelab, 1)",
    }
    fire_headers = {
        "Authorization": f"Bearer {telemetry.secret('oncall_fire_token')}",
        "anthropic-version": "2023-06-01",
        "anthropic-beta": "experimental-cc-routine-2026-04-01",
        "User-Agent": "homelab-incidents/1",
    }
    routine = os.environ.get("ONCALL_ROUTINE", "")
    fire_url = FIRE.format(routine=routine)

    def discord(method: str, path: str, body: dict[str, Any] | None) -> Any:  # noqa: ANN401
        return _request(DISCORD + path, method, bot, body)

    def fire(text: str) -> str:
        if not routine:
            raise ValueError("ONCALL_ROUTINE is not set")
        return str(
            _request(fire_url, "POST", fire_headers, {"text": text})["claude_code_session_url"]
        )

    def ping() -> None:
        telemetry.http(telemetry.secret("healthchecks_ping"), method="POST", timeout=10)

    relay = Relay(
        Path("/state/state.json"),
        os.environ["INCIDENTS_FORUM"],
        os.environ["DISCORD_GUILD"],
        discord,
        fire,
        ping,
    )
    if argv:
        return _command(relay, argv)
    alertmanager = telemetry.secret("alertmanager_password")

    class Handler(telemetry.RequestHandler):
        timeout = 10

        def do_POST(self) -> None:
            if self.path != "/alert":
                code = 404
            elif not from_alertmanager(self.headers.get("Authorization"), alertmanager):
                code = 401
                log.warning("refused an alert without Alertmanager's login")
            else:
                try:
                    code = relay.handle(json.loads(self.body))
                except ValueError:
                    code = 400
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    # One request at a time: Alertmanager's retry of a slow post waits, then finds it already open.
    HTTPServer(("", PORT), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    # A session's command answers on stdout, which the service's JSON log lines would mix into.
    if len(sys.argv) == 1:
        telemetry.start()
    raise SystemExit(main(sys.argv[1:]))
