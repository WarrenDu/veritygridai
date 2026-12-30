# Refund monitoring demo

The Ubuntu guest runs the refund worker on a systemd timer against its own synthetic SQLite database. Node exporter reads the worker's aggregate metrics. Prometheus evaluates the same rules as the local drill. Alertmanager sends firing and resolved notifications to an authenticated loopback endpoint that appends a UTC timestamp, alert name and status to a private file.

The guest does not use Stripe keys, the Windows gateway database or live payments. Its inbox and monitoring stack share a failure domain. If the PC sleeps or the guest stops, the inbox cannot report that outage. Use an independent monitoring host and external receiver before relying on this for real payments.

## Pending approval monitoring

On a trusted host, set `VERITYGRID_DATABASE_URL` explicitly for the migrated database. Use read-only access. From `backend`, substitute the organization ID twice and supply an existing private node exporter textfile directory.

```sh
python -m app.approval_report --organization example-org --confirm-organization example-org --metrics-dir /var/lib/veritygrid-approvals
```

Omit `--metrics-dir` for JSON only. Each successful run reports the check timestamp, unexpired pending count, count due within five minutes and oldest pending age in seconds. An empty queue has age zero. A failed check exits nonzero and leaves the previous snapshot in place.

Schedule the command every minute. Give each organization its own directory and exporter target because every run replaces `veritygrid_approvals.prom`. Scrape under `veritygrid-approvals` and load `approval-alerts.yml` in Prometheus. Keep the mapping of instances to organizations private. In a separate inventory rule group, add one rule per expected target using its exact scrape instance label. Maintain this list independently of service discovery.

```yaml
- record: veritygrid_expected_approval_target
  expr: vector(1)
  labels: {instance: "monitor-01:9100"}
```

* **ApprovalCheckStale** fires after 30 seconds of missing data, failed scrapes, an absent job or a timestamp over three minutes old or over one minute ahead. Check the scheduler, permissions, clocks and scrape before trusting counts.
* **ApprovalTargetMissing** fires when an inventoried instance disappears for a minute. Check discovery and exporter configuration.
* **ApprovalsExpiringSoon** flags a nonzero count in the last snapshot. Check the live reviewer queue and follow normal review procedures. A cleared alert can mean the request expired.

With backend dependencies installed and Prometheus tools and Alertmanager on PATH, run from the repository root

```sh
promtool check rules deploy/refund-monitor/approval-alerts.yml
promtool test rules deploy/refund-monitor/approval-alerts.test.yml
python deploy/refund-monitor/check_delivery.py --approvals
```

The rule tests cover missing inventory targets. The in-memory SQLite drill verifies firing and resolved notifications for stale reports and expiring requests on loopback. It installs no schedule. Independent monitoring and external delivery still require a separate rehearsal.

## Credential expiration alerts

The optional [credential report](../../README.md#check-credential-expiration-from-a-trusted-host) writes one aggregate snapshot per organization. For this example, run the report once a minute with a dedicated textfile collector target per organization. Treat exit code 3 as a completed check with credentials needing attention. Scrape under the job name `veritygrid-credentials` and include `credential-alerts.yml` in Prometheus `rule_files`. Keep a mapping from each instance to its organization.

| Alert | Operator action |
| --- | --- |
| `AgentCredentialsExpiringSoon` | Use **Expires within 24 hours** in **Agents & policies** and plan replacement with each agent owner. |
| `AgentCredentialsExpired` | Review **Expired** agents and confirm which should regain access before rotating credentials. |
| `CredentialCheckStale` | Check the report schedule, timestamp, file permissions and target availability. Verify the report again before acting on old counts. |

The stale alert fires after a minute of failed scrapes, missing timestamps, a missing job or a snapshot older than five minutes. If a single target disappears from service discovery while others remain, monitor your expected target inventory separately. Legacy credentials alone do not trigger these rules.

To rehearse locally, use a development shell with backend dependencies, `promtool`, `prometheus` and `alertmanager` on PATH. From the repository root run

```sh
promtool check rules deploy/refund-monitor/credential-alerts.yml
promtool test rules deploy/refund-monitor/credential-alerts.test.yml
python deploy/refund-monitor/check_delivery.py --credentials
```

The drill uses in-memory SQLite, a temporary metrics directory and a loopback receiver. It publishes a ten-minute-old report with one expired credential and one expiring soon. After all three firing notifications arrive, it extends the synthetic deadlines and publishes a fresh report. The drill waits for three resolved notifications. It installs no timer and sends no external notifications.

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
