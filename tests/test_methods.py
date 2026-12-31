"""Registry behavior and per-driver argument building (mocked I/O)."""

import types

import pytest

from circadiand.errors import ConfigError, ExecutionError, UnsupportedAction
from circadiand.methods import METHOD_REGISTRY
from circadiand.methods.ipmi import IpmiMethod
from circadiand.methods.macos import DEFAULT_SLEEP_COMMAND, MacosMethod
from circadiand.methods.ping import PingMethod
from circadiand.methods.ssh import ENV_SSH_KEY, SshMethod
from circadiand.methods.windows import SLEEP_COMMAND_PATH, WindowsMethod
from circadiand.methods.wol import WOL_PACKET_INTERVAL_SECONDS, WolMethod


def test_registry_populated():
    assert set(METHOD_REGISTRY) == {"wol", "ipmi", "ssh", "ping", "macos", "windows"}
    assert METHOD_REGISTRY["wol"] is WolMethod


def test_support_flags():
    assert WolMethod.SUPPORTS_UP and not WolMethod.SUPPORTS_DOWN
    assert IpmiMethod.SUPPORTS_UP and not IpmiMethod.SUPPORTS_DOWN
    assert SshMethod.SUPPORTS_DOWN and not SshMethod.SUPPORTS_UP
    assert MacosMethod.SUPPORTS_UP and MacosMethod.SUPPORTS_DOWN
    assert PingMethod.SUPPORTS_CHECK
    assert not PingMethod.SUPPORTS_UP and not PingMethod.SUPPORTS_DOWN


def test_shared_host_flags():
    # ssh/ping target the machine's primary address; ipmi/wol carry their own.
    assert SshMethod.USES_SHARED_HOST and PingMethod.USES_SHARED_HOST
    assert MacosMethod.USES_SHARED_HOST
    assert not IpmiMethod.USES_SHARED_HOST and not WolMethod.USES_SHARED_HOST


def test_unsupported_action_raises():
    wol = WolMethod("box", mac="aa:bb:cc:dd:ee:ff")
    with pytest.raises(UnsupportedAction):
        wol.power_down()


def test_base_check_unsupported_by_default():
    wol = WolMethod("box", mac="aa:bb:cc:dd:ee:ff")
    with pytest.raises(UnsupportedAction):
        wol.check()


# --- WOL ---------------------------------------------------------------------

def test_wol_sends_magic_packet(monkeypatch):
    calls = {}

    def fake_send(mac, **kwargs):
        calls["mac"] = mac
        calls["kwargs"] = kwargs

    monkeypatch.setattr("circadiand.methods.wol.wakeonlan.send_magic_packet", fake_send)

    wol = WolMethod("box", mac="aa:bb:cc:dd:ee:ff", broadcast="192.168.1.255", port=7)
    result = wol.power_up()

    assert calls["mac"] == "aa:bb:cc:dd:ee:ff"
    assert calls["kwargs"] == {"ip_address": "192.168.1.255", "port": 7}
    assert "aa:bb:cc:dd:ee:ff" in result


def test_wol_default_count(monkeypatch):
    sends = []
    monkeypatch.setattr(
        "circadiand.methods.wol.wakeonlan.send_magic_packet",
        lambda mac, **kwargs: sends.append(mac),
    )
    monkeypatch.setattr("circadiand.methods.wol.time.sleep", lambda _: None)

    wol = WolMethod("box", mac="aa:bb:cc:dd:ee:ff")
    wol.power_up()

    assert len(sends) == 10


def test_wol_count_override(monkeypatch):
    sends = []
    monkeypatch.setattr(
        "circadiand.methods.wol.wakeonlan.send_magic_packet",
        lambda mac, **kwargs: sends.append(mac),
    )
    monkeypatch.setattr("circadiand.methods.wol.time.sleep", lambda _: None)

    wol = WolMethod("box", mac="aa:bb:cc:dd:ee:ff", count=3)
    result = wol.power_up()

    assert len(sends) == 3
    assert "3" in result


def test_wol_delays_between_packets(monkeypatch):
    sleeps = []
    monkeypatch.setattr(
        "circadiand.methods.wol.wakeonlan.send_magic_packet",
        lambda mac, **kwargs: None,
    )
    monkeypatch.setattr(
        "circadiand.methods.wol.time.sleep", lambda seconds: sleeps.append(seconds)
    )

    wol = WolMethod("box", mac="aa:bb:cc:dd:ee:ff", count=3)
    wol.power_up()

    # One 100ms gap between each pair of packets, none before the first.
    assert sleeps == [WOL_PACKET_INTERVAL_SECONDS] * 2


def test_wol_requires_mac():
    with pytest.raises(ConfigError, match="mac"):
        WolMethod("box")


# --- Ping --------------------------------------------------------------------

def test_ping_requires_host():
    with pytest.raises(ConfigError, match="host"):
        PingMethod("box")


def test_ping_alive(monkeypatch):
    calls = {}

    def fake_ping(address, **kwargs):
        calls["address"] = address
        calls["kwargs"] = kwargs
        return types.SimpleNamespace(is_alive=True)

    monkeypatch.setattr("circadiand.methods.ping.icmplib.ping", fake_ping)

    ping = PingMethod("box", host="10.0.0.9", count=2, timeout=1)
    assert ping.check() is True
    assert calls["address"] == "10.0.0.9"
    assert calls["kwargs"] == {"count": 2, "timeout": 1.0, "privileged": True}


def test_ping_dead(monkeypatch):
    monkeypatch.setattr(
        "circadiand.methods.ping.icmplib.ping",
        lambda address, **kwargs: types.SimpleNamespace(is_alive=False),
    )
    ping = PingMethod("box", host="10.0.0.9")
    assert ping.check() is False


def test_ping_probe_error_wrapped(monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("permission denied")

    monkeypatch.setattr("circadiand.methods.ping.icmplib.ping", boom)
    ping = PingMethod("box", host="10.0.0.9")
    with pytest.raises(ExecutionError, match="permission denied"):
        ping.check()


# --- IPMI --------------------------------------------------------------------

class _FakeIpmiCommand:
    instances: list["_FakeIpmiCommand"] = []

    def __init__(self, bmc, userid, password):
        self.bmc = bmc
        self.userid = userid
        self.password = password
        self.power = None
        self.logged_out = False
        self.ipmi_session = types.SimpleNamespace(logout=self._logout)
        _FakeIpmiCommand.instances.append(self)

    def _logout(self):
        self.logged_out = True

    def set_power(self, state, wait=False):
        self.power = state


def test_ipmi_power_up(monkeypatch):
    _FakeIpmiCommand.instances.clear()
    monkeypatch.setattr(
        "circadiand.methods.ipmi.ipmi_command.Command", _FakeIpmiCommand
    )

    ipmi = IpmiMethod("box", host="10.0.0.5", username="admin", password="secret")
    result = ipmi.power_up()

    cmd = _FakeIpmiCommand.instances[-1]
    assert (cmd.bmc, cmd.userid, cmd.password) == ("10.0.0.5", "admin", "secret")
    assert cmd.power == "on"
    assert cmd.logged_out
    assert "10.0.0.5" in result


def test_ipmi_driver_failure_wrapped(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("bmc unreachable")

    monkeypatch.setattr("circadiand.methods.ipmi.ipmi_command.Command", boom)
    ipmi = IpmiMethod("box", host="10.0.0.5", username="admin", password="secret")
    with pytest.raises(ExecutionError, match="bmc unreachable"):
        ipmi.power_up()


def test_ipmi_requires_credentials():
    with pytest.raises(ConfigError):
        IpmiMethod("box", host="10.0.0.5")


# --- SSH ---------------------------------------------------------------------

class _FakeChannel:
    def __init__(self, status):
        self._status = status

    def recv_exit_status(self):
        return self._status


class _FakeStream:
    def __init__(self, status=0, data=b""):
        self.channel = _FakeChannel(status)
        self._data = data

    def read(self):
        return self._data


class _FakeSSHClient:
    exit_status = 0
    stderr_data = b""
    last: dict = {}

    def set_missing_host_key_policy(self, policy):
        pass

    def connect(self, **kwargs):
        _FakeSSHClient.last = {"connect": kwargs}

    def exec_command(self, command, timeout=None):
        _FakeSSHClient.last["command"] = command
        return None, _FakeStream(self.exit_status), _FakeStream(0, self.stderr_data)

    def close(self):
        _FakeSSHClient.last["closed"] = True


def test_ssh_power_down(monkeypatch):
    _FakeSSHClient.exit_status = 0
    monkeypatch.setattr("circadiand.methods.ssh.paramiko.SSHClient", _FakeSSHClient)

    ssh = SshMethod(
        "box", host="10.0.0.10", username="circadiand", key_path="/keys/id"
    )
    result = ssh.power_down()

    connect = _FakeSSHClient.last["connect"]
    assert connect["hostname"] == "10.0.0.10"
    assert connect["username"] == "circadiand"
    assert connect["key_filename"] == "/keys/id"
    assert _FakeSSHClient.last["command"] == "sudo shutdown -h now"
    assert _FakeSSHClient.last["closed"]
    assert "10.0.0.10" in result


def test_ssh_nonzero_exit_raises(monkeypatch):
    _FakeSSHClient.exit_status = 1
    _FakeSSHClient.stderr_data = b"permission denied"
    monkeypatch.setattr("circadiand.methods.ssh.paramiko.SSHClient", _FakeSSHClient)

    ssh = SshMethod("box", host="10.0.0.10", key_path="/keys/id")
    with pytest.raises(ExecutionError, match="permission denied"):
        ssh.power_down()

    _FakeSSHClient.exit_status = 0
    _FakeSSHClient.stderr_data = b""


def test_ssh_key_path_from_env(monkeypatch):
    # No explicit key_path -> resolved from the env identity at call time.
    monkeypatch.setenv(ENV_SSH_KEY, "/env/key")
    ssh = SshMethod("box", host="10.0.0.10")
    assert ssh._resolve_key_path() == "/env/key"


def test_ssh_explicit_key_path_wins(monkeypatch):
    monkeypatch.setenv(ENV_SSH_KEY, "/env/key")
    ssh = SshMethod("box", host="10.0.0.10", key_path="/explicit/key")
    assert ssh._resolve_key_path() == "/explicit/key"


def test_ssh_missing_key_errors_at_call_time(monkeypatch):
    monkeypatch.delenv(ENV_SSH_KEY, raising=False)
    ssh = SshMethod("box", host="10.0.0.10")  # construction succeeds
    with pytest.raises(ExecutionError, match="no SSH key configured"):
        ssh.power_down()


# --- macOS -------------------------------------------------------------------

MAC = "aa:bb:cc:dd:ee:ff"
MAC_HOST = "10.0.0.20"


class _FakeClock:
    """Stands in for the time module inside macos.py; sleep advances the clock."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def mac_env(monkeypatch):
    """Mock WOL, ping, SSH and the clock; ping succeeds on the Nth probe."""
    env = types.SimpleNamespace(packets=0, probes=0, alive_on=1, clock=_FakeClock())

    def fake_send(mac, **kwargs):
        env.packets += 1

    def fake_ping(host, **kwargs):
        env.probes += 1
        return types.SimpleNamespace(is_alive=env.probes >= env.alive_on)

    monkeypatch.setattr("circadiand.methods.wol.wakeonlan.send_magic_packet", fake_send)
    monkeypatch.setattr("circadiand.methods.ping.icmplib.ping", fake_ping)
    monkeypatch.setattr("circadiand.methods.macos.time", env.clock)
    monkeypatch.setattr("circadiand.methods.ssh.paramiko.SSHClient", _FakeSSHClient)
    _FakeSSHClient.last = {}
    _FakeSSHClient.exit_status = 0
    _FakeSSHClient.stderr_data = b""
    yield env
    _FakeSSHClient.exit_status = 0
    _FakeSSHClient.stderr_data = b""


def _mac(**config):
    config.setdefault("count", 1)
    return MacosMethod("mac", host=MAC_HOST, mac=MAC, key_path="/keys/id", **config)


def test_macos_wakes_then_schedules_full_wake(mac_env):
    result = _mac().power_up()

    assert mac_env.packets == 1 and mac_env.probes == 1
    assert _FakeSSHClient.last["connect"]["hostname"] == MAC_HOST
    assert "pmset schedule wake" in _FakeSSHClient.last["command"]
    assert MAC in result


def test_macos_retries_until_ping_answers(mac_env):
    mac_env.alive_on = 4

    _mac(retry_interval=1).power_up()

    assert mac_env.probes == 4
    assert mac_env.packets == 4
    assert mac_env.clock.sleeps == [1, 1, 1]
    assert "pmset schedule wake" in _FakeSSHClient.last["command"]


def test_macos_sends_count_packets_per_attempt(mac_env, monkeypatch):
    monkeypatch.setattr("circadiand.methods.wol.time.sleep", lambda _: None)
    _mac(count=3).power_up()
    assert mac_env.packets == 3


def test_macos_times_out_without_ssh(mac_env):
    mac_env.alive_on = float("inf")

    with pytest.raises(ExecutionError, match="did not answer ping within 5s"):
        _mac(wake_timeout=5, retry_interval=1).power_up()

    assert "command" not in _FakeSSHClient.last


def test_macos_ping_error_is_attributed_to_macos(mac_env, monkeypatch):
    def broken_ping(host, **kwargs):
        raise OSError("operation not permitted")

    monkeypatch.setattr("circadiand.methods.ping.icmplib.ping", broken_ping)
    with pytest.raises(ExecutionError, match="method 'macos' failed action 'up'"):
        _mac().power_up()


def test_macos_ssh_failure_raises(mac_env):
    _FakeSSHClient.exit_status = 1
    _FakeSSHClient.stderr_data = b"sudo: a password is required"

    with pytest.raises(ExecutionError, match="a password is required"):
        _mac().power_up()


def test_macos_wake_command_override(mac_env):
    _mac(wake_command="caffeinate -u -t 1").power_up()
    assert _FakeSSHClient.last["command"] == "caffeinate -u -t 1"


def test_macos_power_down_sleeps(mac_env):
    result = _mac().power_down()

    assert _FakeSSHClient.last["command"] == DEFAULT_SLEEP_COMMAND
    assert mac_env.packets == 0
    assert MAC_HOST in result


def test_macos_ssh_settings(mac_env):
    _mac(username="erik", ssh_port=2222).power_down()

    connect = _FakeSSHClient.last["connect"]
    assert connect["username"] == "erik"
    assert connect["port"] == 2222
    assert connect["key_filename"] == "/keys/id"


def test_macos_requires_mac():
    with pytest.raises(ConfigError, match="'macos' is missing required key 'mac'"):
        MacosMethod("mac", host=MAC_HOST)


# --- Windows -----------------------------------------------------------------

@pytest.fixture
def windows_env(monkeypatch):
    monkeypatch.setenv(ENV_SSH_KEY, "/keys/id")
    monkeypatch.setattr("paramiko.SSHClient", _FakeSSHClient)


def test_windows_is_down_only():
    assert WindowsMethod.SUPPORTS_DOWN and not WindowsMethod.SUPPORTS_UP
    assert WindowsMethod.USES_SHARED_HOST


def test_windows_runs_installed_sleep_command(windows_env):
    result = WindowsMethod("pc", host="pc.example").power_down()

    connect = _FakeSSHClient.last["connect"]
    assert _FakeSSHClient.last["command"] == SLEEP_COMMAND_PATH
    assert connect["hostname"] == "pc.example"
    assert connect["username"] == "circadiand"
    assert connect["port"] == 22
    assert connect["key_filename"] == "/keys/id"
    assert "pc.example" in result


def test_windows_overrides(windows_env):
    method = WindowsMethod(
        "pc", host="pc.example", username="power", port=2222,
        key_path="/other/key", sleep_command="sleep-now",
    )
    method.power_down()

    connect = _FakeSSHClient.last["connect"]
    assert _FakeSSHClient.last["command"] == "sleep-now"
    assert connect["username"] == "power"
    assert connect["port"] == 2222
    assert connect["key_filename"] == "/other/key"


def test_windows_requires_host():
    with pytest.raises(ConfigError, match="host"):
        WindowsMethod("pc")
