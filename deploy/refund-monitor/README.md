# Refund monitoring demo

The Ubuntu guest runs the refund worker on a systemd timer against its own synthetic SQLite database. Node exporter reads the worker's aggregate metrics. Prometheus evaluates the same rules as the local drill. Alertmanager sends firing and resolved notifications to an authenticated loopback endpoint that appends a UTC timestamp, alert name and status to a private file.

The guest does not use Stripe keys, the Windows gateway database or live payments. Its inbox and monitoring stack share a failure domain. If the PC sleeps or the guest stops, the inbox cannot report that outage. Use an independent monitoring host and external receiver before relying on this for real payments.

## Reviewer cleanup rehearsal

From the repository root with backend dependencies installed, put `promtool`, `prometheus` and `alertmanager` (or `prometheus-alertmanager`) on PATH. Use a development shell without deployment credentials. Run the reviewer variant of the existing loopback delivery check separately from the refund demo.

```sh
promtool check rules deploy/refund-monitor/reviewer-alerts.yml
python deploy/refund-monitor/check_delivery.py --reviewers
```

The fixture uses its own in-memory SQLite database. It generates 101 synthetic expired requests, simulates a check ten minutes ago and forces the next file replacement to fail. It checks every byte against the four expected gauges, including the original timestamp. A temporary loopback HTTP handler serves that file directly to Prometheus. No node exporter installation is required for this test.

Expect firing and resolved webhook notifications for `ReviewerCheckStale`, `ReviewerCleanupOverdue` and `ReviewerMultipleBatches`. Once all three fire, the fixture invokes the explicit preview and cleanup commands twice on its disposable database, checks 101 attributed audit entries and publishes an empty backlog. A timeout or mismatch fails the drill. No timer or real cleanup is installed.

The sample rules use five minutes for stale checks and fifteen minutes for overdue age. Deployment owners must select the real intervals, verify each dedicated collector and confirm delivery to an independent receiver. The local webhook cannot report host outages.

## Operate the existing Windows demo

From the repository root in PowerShell, run the following commands with Python 3.11 or newer. On the development machine the interpreter is in the adjacent development tools directory.

```powershell
$python = '..\.veritygrid-dev\venv\Scripts\python.exe'
& $python deploy/refund-monitor/demo_vm.py status
& $python deploy/refund-monitor/demo_vm.py inbox
```

Use `start` in place of `status` after a PC restart or WSL shutdown. Use `stop` for a clean guest shutdown before stopping WSL. The launcher keeps WSL active while the guest runs. Windows startup settings are unchanged.

- A healthy timer shows the next scheduled pass. The oneshot service is normally inactive between passes. Check that the completion timestamp advances about once a minute.
- `inbox` reads the latest 20 notifications. A warning means at least one item is overdue. A critical alert means a worker heartbeat or scrape is missing or stale. Look for a later `resolved` entry for the same alert.
- The local Ubuntu WSL user owns `~/veritygrid-demo`, including the disk overlay, backing image, seed ISO, private SSH key and pinned host key. Keep these together and outside Git. The guest uses 1.5 GiB RAM, two virtual CPUs and SSH forwarded only on `127.0.0.1:22426`. The launcher operates this existing VM and does not provision another one.

## Install on a fresh dedicated Ubuntu 24.04 guest

Use a root-owned checkout at `/opt/veritygrid`. The install script initializes a fresh synthetic ledger and creates its own credentials. It refuses to overwrite existing demo data or configuration. Run the following only on a dedicated guest without an existing monitoring stack. Masking the distribution units prevents them starting on public interfaces during package installation.

```bash
cd /opt/veritygrid
sudo systemctl mask prometheus.service prometheus-alertmanager.service prometheus-node-exporter.service
sudo apt-get update
sudo apt-get install --no-install-recommends python3-venv ca-certificates prometheus prometheus-alertmanager prometheus-node-exporter
sudo python3 -m venv .venv
sudo .venv/bin/pip install ./backend
sudo bash deploy/refund-monitor/install-demo.sh
```

All application listeners bind to guest loopback. Prometheus uses port 19090, Alertmanager 19093, the inbox 19094, the exporter 19100 and the sandbox 8765. The receiver token is issued via systemd credentials. Access to the inbox requires elevated privileges on the guest.

## Inspect and test inside the guest

```bash
systemctl list-timers veritygrid-refund.timer
sudo journalctl -u veritygrid-refund.service -n 20 --no-pager
cat /var/lib/veritygrid-metrics/veritygrid_refund.prom
sudo tail -n 20 /var/lib/veritygrid-inbox/alerts.jsonl
sudo -u veritygrid env VERITYGRID_DATABASE_URL=sqlite:////var/lib/veritygrid-demo/gateway.db /opt/veritygrid/.venv/bin/python -m app.refund_monitor --status
```

To check missed runs, stop only the demo timer with `sudo systemctl stop veritygrid-refund.timer`. Keep the exporter, Prometheus, Alertmanager and inbox running. Allow five minutes from the last heartbeat plus two minutes for the rule and a few seconds for delivery. Always restart with `sudo systemctl start veritygrid-refund.timer`, even on timeout. Check the next two passes and the resolved notification. For the overdue warning, use only an isolated synthetic item older than 24 hours. Never change timestamps or mark genuine provider items processed for a drill.

The inbox is append-only and may contain repeats. Archive it as needed. The Prometheus time series retention is three days. The inbox survives a service restart independently of those time series.
