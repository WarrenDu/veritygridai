"""Run with python deploy/refund-monitor/test_inbox.py."""

import json
import unittest
from http.client import HTTPConnection
from http.server import HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from inbox import Inbox


class InboxTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.server = HTTPServer(("127.0.0.1", 0), Inbox)
        self.server.auth = b"Bearer demo"
        self.server.path = Path(tmp.name) / "alerts.jsonl"
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def post(self, data, token="demo"):
        conn = HTTPConnection(*self.server.server_address, timeout=3)
        try:
            conn.request("POST", "/alerts", json.dumps(data), {"Authorization": "Bearer " + token})
            return conn.getresponse().status
        finally:
            conn.close()

    def test_durable_firing_and_recovery_without_metadata(self):
        for status in ("firing", "resolved"):
            self.assertEqual(self.post({"alerts": [
                {"labels": {"alertname": "VerityGridRefundMonitorStale", "instance": "private"},
                 "status": status, "annotations": {"summary": "private"}}
            ]}), 204)
        rows = [json.loads(line) for line in self.server.path.read_text().splitlines()]
        self.assertEqual([row["status"] for row in rows], ["firing", "resolved"])
        for row in rows:
            self.assertEqual(set(row), {"alert", "received", "status"})
            self.assertEqual(row["alert"], "VerityGridRefundMonitorStale")

    def test_invalid_batches_write_nothing(self):
        alert = {"labels": {"alertname": "VerityGridRefundReviewRequired"}, "status": "firing"}
        self.assertEqual(self.post({"alerts": [alert]}, token="wrong"), 403)
        self.assertEqual(self.post({"alerts": [alert], "truncatedAlerts": 1}), 400)
        self.assertEqual(self.post({"alerts": [alert, dict(alert, status="pending")]}), 400)
        self.assertEqual(self.post({"alerts": [dict(alert, labels={"alertname": "other"})]}), 400)
        self.assertEqual(self.post({"data": "x" * 65536}), 413)
        self.assertFalse(self.server.path.exists())


if __name__ == "__main__":
    unittest.main()
