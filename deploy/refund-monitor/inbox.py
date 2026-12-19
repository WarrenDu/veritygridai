"""Private loopback receiver for the two demo alerts. Store no raw payloads."""

import hmac
import json
import os
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


ALERTS = {"VerityGridRefundMonitorStale", "VerityGridRefundReviewRequired"}


def messages(payload):
    received = datetime.now(timezone.utc).isoformat()
    alerts = payload["alerts"]
    if not isinstance(alerts, list) or not alerts or payload.get("truncatedAlerts"):
        raise ValueError
    for alert in alerts:
        name, status = alert["labels"]["alertname"], alert["status"]
        if name not in ALERTS or status not in ("firing", "resolved"):
            raise ValueError
        yield {"received": received, "alert": name, "status": status}


class Inbox(BaseHTTPRequestHandler):
    timeout = 5

    def do_POST(self):
        if self.path != "/alerts":
            return self.send_error(404)
        auth = self.headers.get("Authorization", "").encode("latin1")
        if not hmac.compare_digest(auth, self.server.auth):
            return self.send_error(403)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 65536:
                return self.send_error(413)
            rows = list(messages(json.loads(self.rfile.read(size))))
        except (ValueError, KeyError, TypeError, RecursionError):
            return self.send_error(400)
        with self.server.path.open("a", encoding="utf-8") as stream:
            for row in rows:
                print(json.dumps(row), file=stream)
            stream.flush()
            os.fsync(stream.fileno())
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 19094), Inbox) as server:
        token = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "token").read_bytes().strip()
        if len(token) < 32:
            raise SystemExit("Missing inbox credential")
        server.auth = b"Bearer " + token
        server.path = Path(os.environ["STATE_DIRECTORY"]) / "alerts.jsonl"
        server.serve_forever()
