"""
Losing the power for real, on Linux: run as root by .github/workflows/update-tests.yml on a machine of GitHub's, never
on a prompter. (pytest doesn't collect it.)

The home folder is a small disk of its own. The launcher and a stand-in multicam run under systemd, as on the Pi. In the
middle of changing over, the disk stops taking anything and the programs are killed: whatever Linux had not yet put on
the card is gone, as when the plug is pulled. Then the disk is mounted again and the services start, as at power-up.
Every time both programs must come up, both new or both old, whatever the moment.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests.test_updates import LAUNCHER, NEW, OLD, Pi, until  # noqa: E402

MOUNT = Path("/mnt/pi")
IMAGE = Path("/var/tmp/pi.img")
DEVICE = "/dev/mapper/pi"


def sh(*command, check=True):
    return subprocess.run(command, check=check, capture_output=True, text=True).stdout.strip()


class Disk:
    def __init__(self, megabytes):
        IMAGE.unlink(missing_ok=True)
        sh("truncate", "-s", f"{megabytes}M", str(IMAGE))
        self.loop = sh("losetup", "--find", "--show", str(IMAGE))
        self.sectors = sh("blockdev", "--getsz", self.loop)
        sh("dmsetup", "create", "pi", "--table", f"0 {self.sectors} linear {self.loop} 0")
        sh("mkfs.ext4", "-q", DEVICE)
        MOUNT.mkdir(exist_ok=True)
        sh("mount", DEVICE, str(MOUNT))

    def table(self, table):
        sh("dmsetup", "suspend", "--nolockfs", "--noflush", "pi")
        sh("dmsetup", "load", "pi", "--table", table)
        sh("dmsetup", "resume", "pi")

    def cut(self):
        self.table(f"0 {self.sectors} error")
        sh("systemctl", "kill", "-s", "KILL", "autocue", "multicam", check=False)
        sh("systemctl", "stop", "autocue", "multicam", check=False)
        assert until(lambda: subprocess.run(["umount", str(MOUNT)], capture_output=True).returncode == 0, 30), "the disk stayed busy"

    def back(self):
        self.table(f"0 {self.sectors} linear {self.loop} 0")
        sh("mount", DEVICE, str(MOUNT))             # ext4 puts itself right here, as at start-up

    def gone(self):
        sh("systemctl", "stop", "autocue", "multicam", check=False)
        until(lambda: subprocess.run(["umount", str(MOUNT)], capture_output=True).returncode == 0, 30)
        sh("dmsetup", "remove", "pi", check=False)
        sh("losetup", "-d", self.loop, check=False)


def services(pi):
    env = "".join(f'Environment="{k}={v}"\n' for k, v in {"PIPROMPTER_HOME": MOUNT, "PIPROMPTER_LIMIT": 15, "PIPROMPTER_STEADY": 2, "PIPROMPTER_SETTLED": 6}.items())
    ours = f"{sys.executable} {MOUNT}/apps/launcher.py --port {pi.ports['piprompter']}"
    cams = f"{sys.executable} {MOUNT}/multicam/current/app/multicam/program.py --port {pi.ports['multicam']}"
    for name, command in (("autocue", ours), ("multicam", cams)):
        Path(f"/etc/systemd/system/{name}.service").write_text(
            f"[Unit]\nStartLimitIntervalSec=0\n[Service]\n{env}ExecStart={command}\nRestart=always\nRestartSec=1\n")
    sh("systemctl", "daemon-reload")


def fresh(disk, how):
    """The old pair running, the new pair installed, and the change asked for."""
    sh("systemctl", "stop", "autocue", "multicam", check=False)
    for item in MOUNT.iterdir():
        if item.name != "lost+found":
            sh("rm", "-rf", str(item))
    pi = Pi(MOUNT)
    for app, ver in NEW.items():
        pi.put(app, ver, how if app == "piprompter" else "")
    (MOUNT / "apps/launcher.py").write_bytes(LAUNCHER.read_bytes())
    services(pi)
    sh("systemctl", "start", "multicam", "autocue")
    assert until(lambda: pi.running() == OLD), pi.running()
    pi.ready()
    sh("sync")
    return pi


def settled(pi, *wanted):
    ok = until(lambda: pi.state().get("phase") in ("done", "undone") and pi.running() == pi.pointed() and pi.running() in wanted, 90)
    if not ok:
        print(json.dumps(pi.state(), indent=1), pi.running(), pi.pointed())
        print(sh("journalctl", "-u", "autocue", "-n", "60", "--no-pager"))
    return ok


def main():
    assert os.geteuid() == 0 and os.environ.get("GITHUB_ACTIONS") == "true", "only on a machine of GitHub's: it takes over autocue.service"
    bad, disk = [], Disk(700)

    def tried(name, ok):
        print("ok  " if ok else "FAIL", name, flush=True)
        if not ok:
            bad.append(name)
    try:
        for how, want in (("", NEW), ("crash", OLD), ("hang", OLD)):
            pi = fresh(disk, how)
            sh("systemctl", "restart", "autocue")
            tried(f"under systemd, {how or 'good'}", settled(pi, want))
        for how, want in (("", NEW), ("crash", OLD)):
            for tenths in (0, 1, 2, 3, 5, 7, 9, 12, 16, 20, 25, 30, 40, 50, 65, 80):
                pi = fresh(disk, how)
                sh("systemctl", "restart", "--no-block", "autocue")
                time.sleep(tenths / 10)
                disk.cut()
                disk.back()
                sh("systemctl", "start", "multicam", "autocue")
                tried(f"power lost after {tenths / 10} s, {how or 'good'}", settled(pi, want))
        # No room left at the moment of changing over: it may stay old or go on, but both must run
        for how in ("", "crash"):
            pi = fresh(disk, how)
            subprocess.run(["dd", "if=/dev/zero", f"of={MOUNT}/full", "bs=1M"], capture_output=True)
            sh("systemctl", "restart", "autocue")
            wanted = (OLD,) if how else (OLD, NEW)
            tried(f"a full card, {how or 'good'}", until(lambda p=pi, w=wanted: p.running() in w and p.running() == p.pointed(), 90))
    finally:
        disk.gone()
    print(f"{len(bad)} failed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
