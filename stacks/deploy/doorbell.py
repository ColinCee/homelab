"""Answers GitHub's push webhook by ringing the deployer (docs/architecture.md, "Deploys").

A POST /ring signed with the webhook's secret (GitHub's X-Hub-Signature-256) writes the ring file,
which deploy-main.path watches; anything else rings nothing. A push payload past
RequestHandler.body_max fails the check and waits for deploy-main.timer.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import telemetry

RING = Path(os.environ.get("RING_FILE", "/ring/rung"))
PORT = 8080
log = logging.getLogger("doorbell")


class Doorbell(telemetry.RequestHandler):
    # Strangers reach this through the tunnel: a slow client is cut off, not waited on.
    timeout = 5

    def do_POST(self) -> None:
        if self.path != "/ring":
            self._answer(404)
            return
        key = telemetry.secret("github_webhook_secret").encode()
        mac = hmac.new(key, self.body, hashlib.sha256).hexdigest()
        header = self.headers.get("X-Hub-Signature-256", "").encode(errors="replace")
        if not hmac.compare_digest(b"sha256=" + mac.encode(), header):
            self._answer(401)
            return
        try:
            # Its content changes, so PathModified fires even on a bind mount.
            RING.write_text(f"{time.time()}\n", encoding="utf-8")
        except OSError as e:
            log.error("cannot ring", extra={"error": str(e)})
            self._answer(500)
            return
        self._answer(202)

    def do_GET(self) -> None:
        self._answer(404)

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        log.info(
            "answered",
            extra={"client": self.client_address[0], "request": self.requestline, "status": code},
        )

    def log_message(self, format: str, *args: object) -> None:
        log.warning(format, *args, extra={"client": self.client_address[0]})

    def _answer(self, code: int) -> None:
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True


def main() -> None:
    ThreadingHTTPServer(("", PORT), Doorbell).serve_forever()


if __name__ == "__main__":
    telemetry.start()
    main()
