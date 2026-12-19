#!/bin/bash
# Fresh dedicated Ubuntu VM only. Install from /opt/veritygrid/deploy/refund-monitor.
set -euo pipefail
cd /opt/veritygrid/deploy/refund-monitor
python=/opt/veritygrid/.venv/bin/python
config=/etc/veritygrid
data=/var/lib/veritygrid-demo
if [[ $EUID != 0 || -e $config || -e $data || -e /etc/systemd/system/veritygrid-refund.timer ]]; then
    echo "Requires root on a fresh, dedicated demo VM." >&2
    exit 1
fi
for tool in prometheus prometheus-alertmanager prometheus-node-exporter promtool amtool "$python"; do
    command -v "$tool" >/dev/null
done
promtool check config demo-prometheus.yml
amtool check-config demo-alertmanager.yml
promtool test rules alerts.test.yml
useradd --system --user-group --no-create-home --shell /usr/sbin/nologin veritygrid
install -d -m 0700 "$config"
install -d -m 0700 -o veritygrid -g veritygrid "$data"
db=sqlite:///$data/gateway.db
ledger=$(runuser -u veritygrid -- env VERITYGRID_DATABASE_URL="$db" "$python" - <<'PY'
from pathlib import Path
from app.main import startup
from app.refund_sandbox import create_sandbox
from secrets import token_hex
startup()
print(create_sandbox(Path("/var/lib/veritygrid-demo/ledger.db"), token_hex(32)).state.ledger_id)
PY
)
(
    umask 077
    "$python" -c 'import secrets;print(secrets.token_hex(32))' > "$config/inbox-token"
    {
        echo REFUND_ADAPTER=sandbox
        echo VERITYGRID_DATABASE_URL="$db"
        echo VERITYGRID_SANDBOX_LEDGER_ID="$ledger"
        "$python" -c 'import secrets;print("VERITYGRID_SANDBOX_TOKEN="+secrets.token_hex(32))'
    } > "$config/refund-monitor.env"
)
install -m 0644 veritygrid-refund.{service,timer} /etc/systemd/system/
unit() {
    local name=$1 command=$2
    cat > "/etc/systemd/system/veritygrid-$name.service" <<EOF
[Unit]
Description=VerityGrid refund demo $name
After=network.target

[Service]
WorkingDirectory=$PWD
ExecStart=$command
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
UMask=0077
EOF
    cat >> "/etc/systemd/system/veritygrid-$name.service"
    printf '\n[Install]\nWantedBy=multi-user.target\n' >> "/etc/systemd/system/veritygrid-$name.service"
}
unit sandbox "$python -m app.refund_sandbox --database $data/ledger.db" <<EOF
User=veritygrid
ReadWritePaths=$data
EnvironmentFile=$config/refund-monitor.env
StandardOutput=null
EOF
unit exporter "/usr/bin/prometheus-node-exporter --web.listen-address=127.0.0.1:19100 --collector.disable-defaults --collector.textfile --collector.textfile.directory=/var/lib/veritygrid-metrics" <<EOF
DynamicUser=yes
EOF
unit inbox "/usr/bin/python3 $PWD/inbox.py" <<EOF
DynamicUser=yes
StateDirectory=veritygrid-inbox
StateDirectoryMode=0700
LoadCredential=token:$config/inbox-token
EOF
unit alertmanager "/usr/bin/prometheus-alertmanager --web.listen-address=127.0.0.1:19093 --cluster.listen-address= --config.file=$PWD/demo-alertmanager.yml --storage.path=/var/lib/veritygrid-alertmanager" <<EOF
DynamicUser=yes
StateDirectory=veritygrid-alertmanager
LoadCredential=token:$config/inbox-token
EOF
unit prometheus "/usr/bin/prometheus --web.listen-address=127.0.0.1:19090 --config.file=$PWD/demo-prometheus.yml --storage.tsdb.path=/var/lib/veritygrid-prometheus --storage.tsdb.retention.time=3d" <<EOF
DynamicUser=yes
StateDirectory=veritygrid-prometheus
EOF
systemctl daemon-reload
systemctl enable --now veritygrid-{sandbox,exporter,inbox,alertmanager,prometheus}.service veritygrid-refund.timer
systemctl start veritygrid-refund.service
