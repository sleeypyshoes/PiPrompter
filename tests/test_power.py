"""
Tests for the Restart autocue / Reboot / Shut down buttons (power.py).
"""

import pytest

from autocue.power import COMMANDS, Power


class Recorder:
    def __init__(self, code=0, out=""):
        self.cmds, self.code, self.out = [], code, out

    async def __call__(self, cmd):
        self.cmds.append(cmd)
        return self.code, self.out


@pytest.fixture
def sent():
    return []


def make(sent, run, available=True):
    async def notify(msg):
        sent.append(msg)
    return Power(notify, run=run, available=available, delay=0)


class TestPower:
    async def test_restart_runs_allowed_command(self, sent):
        """Restart uses the passwordless sudo command, after telling the screens."""
        run = Recorder()
        p = make(sent, run)
        assert "Restarting" in p.request("restart")
        await p.task
        assert run.cmds == [["sudo", "-n", "systemctl", "restart", "autocue"]]
        assert sent[0]["type"] == "system_action" and sent[0]["action"] == "restart"

    @pytest.mark.parametrize("action", ["reboot", "shutdown"])
    async def test_reboot_and_shutdown(self, sent, action):
        run = Recorder()
        p = make(sent, run)
        p.request(action)
        await p.task
        assert run.cmds == [COMMANDS[action]]

    async def test_not_allowed_explained(self, sent):
        """Without the polkit rule the screens are told why."""
        run = Recorder(1, "Failed to reboot system via logind: Interactive authentication required.")
        p = make(sent, run)
        p.request("reboot")
        await p.task
        assert sent[-1]["failed"] and "not allowed yet" in sent[-1]["message"]

    def test_unknown_action(self, sent):
        with pytest.raises(ValueError):
            make(sent, Recorder()).request("format")

    def test_only_on_pi(self, sent):
        """On the PC nothing is run."""
        with pytest.raises(ValueError):
            make(sent, Recorder(), available=False).request("reboot")

    async def test_one_at_a_time(self, sent):
        p = make(sent, Recorder())
        p.request("restart")
        with pytest.raises(ValueError):
            p.request("reboot")
        await p.task

    def test_routes(self, tmp_path):
        from autocue.server import WebServer
        srv = WebServer(samples_dir=str(tmp_path), takes_dir=str(tmp_path / "t"))
        paths = {r.resource.canonical for r in srv.app.router.routes()}
        assert {"/system", "/system/{action}"} <= paths
