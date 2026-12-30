"""Exercise the shipped alert rules and metrics writer on loopback with synthetic counts."""

import argparse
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
    def do_GET(self):
        if self.path != "/metrics" or not hasattr(self.server, "snapshot"):
            self.send_error(404)
            return
        data = self.server.snapshot.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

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
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--approvals", action="store_true", help="Exercise pending approval alerts with disposable SQLite")
    mode.add_argument("--reviewers", action="store_true", help="Exercise reviewer cleanup alerts with disposable SQLite")
    mode.add_argument("--credentials", action="store_true", help="Exercise credential expiration alerts with disposable SQLite")
    args = parser.parse_args()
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
            expected = {(name, status) for name in names}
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
        recover = None
        if args.approvals or args.credentials or args.reviewers:
            if args.approvals:
                from approval_drill import rehearsal
                job = "veritygrid-approvals"
                rules = HERE / "approval-alerts.yml"
                names = ("ApprovalCheckStale", "ApprovalsExpiringSoon")
            elif args.credentials:
                from credential_drill import rehearsal
                job = "veritygrid-credentials"
                rules = HERE / "credential-alerts.yml"
                names = ("CredentialCheckStale", "AgentCredentialsExpired", "AgentCredentialsExpiringSoon")
            else:
                from reviewer_drill import rehearsal
                job = "veritygrid-reviewers"
                rules = HERE / "reviewer-alerts.yml"
                names = ("ReviewerCheckStale", "ReviewerCleanupOverdue", "ReviewerMultipleBatches")
            receiver.snapshot, recover = stack.enter_context(rehearsal(metrics))
            exporter = f"127.0.0.1:{receiver.server_port}"
        else:
            job = "veritygrid-refunds"
            rules = HERE / "alerts.yml"
            names = ("VerityGridRefundReviewRequired", "VerityGridRefundMonitorStale")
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
        manager = start(shutil.which("prometheus-alertmanager") or "alertmanager",
                        "--cluster.listen-address=", "--config.file=receiver.json",
                        "--storage.path=manager-data")
        shutil.copyfile(rules, root / "alerts.yml")
        (root / "prometheus.json").write_text(json.dumps({
            "global": {"scrape_interval": "2s", "scrape_timeout": "1s", "evaluation_interval": "2s"},
            "rule_files": ["alerts.yml"],
            "scrape_configs": [{"job_name": job, "static_configs": [{"targets": [exporter]}]}],
            "alerting": {"alertmanagers": [{"static_configs": [{"targets": [manager]}]}]},
        }))
        start("prometheus", "--config.file=prometheus.json", "--storage.tsdb.path=prometheus-data")
        print("Waiting for firing notifications", flush=True)
        await_delivery("firing", 200)
        if recover is not None:
            recover()
        else:
            publish_metrics(metrics, {"holds": 0, "events": 0, "due": 0, "needs_review": 0}, datetime.now(timezone.utc))
        await_delivery("resolved", 90)


if __name__ == "__main__":
    main()
