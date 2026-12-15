"""Exercise the shipped alert rules and metrics writer on loopback with synthetic counts."""

import json
import shutil
import socket
import subprocess
import sys
import time
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "backend"))
from app.refund_metrics import publish_metrics


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        for alert in payload["alerts"]:
            key = (alert["labels"]["alertname"], alert["status"])
            if key not in self.server.received:
                print(*key, flush=True)
                self.server.received.add(key)
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def stop(process):
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def main():
    with ExitStack() as stack:
        root = Path(stack.enter_context(TemporaryDirectory()))
        receiver = stack.enter_context(HTTPServer(("127.0.0.1", 0), Receiver))
        receiver.received = set()
        receiver.timeout = 1
        processes = {}

        def start(binary, *args):
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                address = f"127.0.0.1:{sock.getsockname()[1]}"
            process = subprocess.Popen(
                [binary, f"--web.listen-address={address}", "--log.level=error", *args], cwd=root,
            )
            stack.callback(stop, process)
            processes[binary] = process
            return address

        def await_delivery(status, timeout):
            expected = {(name, status) for name in ("VerityGridRefundReviewRequired", "VerityGridRefundMonitorStale")}
            deadline = time.monotonic() + timeout
            while expected - receiver.received:
                for binary, process in processes.items():
                    if process.poll() is not None:
                        raise RuntimeError(f"{binary} exited with {process.returncode}")
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Missing notifications: {expected - receiver.received}")
                receiver.handle_request()

        metrics = root / "metrics"
        metrics.mkdir()
        publish_metrics(metrics, {"holds": 1, "events": 0, "due": 1, "needs_review": 1},
                        datetime.now(timezone.utc) - timedelta(minutes=10))
        exporter = start("prometheus-node-exporter", "--collector.disable-defaults", "--collector.textfile",
                         f"--collector.textfile.directory={metrics}")
        (root / "receiver.json").write_text(json.dumps({
            "route": {"receiver": "local", "group_by": ["alertname"], "group_wait": "1s", "group_interval": "2s"},
            "receivers": [{"name": "local", "webhook_configs": [{
                "url": f"http://127.0.0.1:{receiver.server_port}/", "send_resolved": True,
            }]}],
        }))
        manager = start("prometheus-alertmanager", "--cluster.listen-address=", "--config.file=receiver.json",
                        "--storage.path=manager-data")
        shutil.copyfile(HERE / "alerts.yml", root / "alerts.yml")
        (root / "prometheus.json").write_text(json.dumps({
            "global": {"scrape_interval": "2s", "scrape_timeout": "1s", "evaluation_interval": "2s"},
            "rule_files": ["alerts.yml"],
            "scrape_configs": [{"job_name": "veritygrid-refunds", "static_configs": [{"targets": [exporter]}]}],
            "alerting": {"alertmanagers": [{"static_configs": [{"targets": [manager]}]}]},
        }))
        start("prometheus", "--config.file=prometheus.json", "--storage.tsdb.path=prometheus-data")
        print("Waiting for both alerts, including the two-minute stale check", flush=True)
        await_delivery("firing", 200)
        publish_metrics(metrics, {"holds": 0, "events": 0, "due": 0, "needs_review": 0}, datetime.now(timezone.utc))
        await_delivery("resolved", 90)


if __name__ == "__main__":
    main()
