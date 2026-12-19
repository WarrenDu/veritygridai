"""Manage the private demo guest from Windows using Ubuntu WSL and pinned SSH."""

import argparse
import os
import re
import subprocess
import time

WSL = ["wsl.exe", "-d", "Ubuntu"]
UNIT = "veritygrid-demo-vm"


def start(user, folder, ssh):
    active = ["systemctl", "is-active", "--quiet", UNIT]
    if subprocess.run([*WSL, "--exec", *active]).returncode:
        subprocess.run([
            *WSL, "-u", "root", "--exec", "systemd-run", f"--unit={UNIT}", "--collect",
            f"--uid={user}", "-p", "SupplementaryGroups=kvm", "-p", f"WorkingDirectory={folder}",
            "/usr/bin/qemu-system-x86_64", "-accel", "kvm", "-cpu", "host", "-m", "1536", "-smp", "2",
            "-drive", "file=demo.qcow2,if=virtio,format=qcow2", "-cdrom", "seed.iso",
            "-netdev", "user,id=net0,hostfwd=tcp:127.0.0.1:22426-:22",
            "-device", "virtio-net-pci,netdev=net0", "-display", "none", "-serial", "file:console.log",
            "-no-reboot",
        ], check=True)
    # WSL may stop if only systemd units remain. Release the lock when the guest exits.
    subprocess.Popen([
        *WSL, "--exec", "flock", "-n", f"{folder}/running.lock", "bash", "-c",
        f"while systemctl is-active --quiet {UNIT}; do sleep 10; done",
    ], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
    for _ in range(30):
        if not subprocess.run([*ssh, "systemctl is-active --quiet veritygrid-refund.timer"],
                              stderr=subprocess.DEVNULL).returncode:
            return
        time.sleep(2)
    raise SystemExit("The VM timer did not start. Check console.log in the VM directory.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "stop", "status", "inbox"))
    action = parser.parse_args().action
    # Do not pass drive-relative PATH entries to WSL's path translator.
    os.environ["PATH"] = os.pathsep.join(p for p in os.get_exec_path() if os.path.isabs(p))
    user = subprocess.check_output([*WSL, "--exec", "id", "-un"], text=True).strip()
    if user == "root" or not re.fullmatch("[a-z_][a-z0-9_-]*", user):
        raise SystemExit("Expected a non-root Ubuntu user.")
    folder = f"/home/{user}/veritygrid-demo"
    ssh = [
        *WSL, "--exec", "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
        "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile={folder}/known_hosts", "-i", f"{folder}/demo_key",
        "-p", "22426", "ubuntu@127.0.0.1",
    ]
    if action == "start":
        start(user, folder, ssh)
    command = {
        "inbox": "sudo -n tail -n 20 /var/lib/veritygrid-inbox/alerts.jsonl",
        "stop": "sudo -n systemctl poweroff",
    }.get(action, "systemctl list-timers veritygrid-refund.timer --no-pager; "
                  "systemctl list-units --all 'veritygrid-*' --no-pager; "
                  "cat /var/lib/veritygrid-metrics/veritygrid_refund.prom")
    raise SystemExit(subprocess.run([*ssh, command]).returncode)


if __name__ == "__main__":
    main()
