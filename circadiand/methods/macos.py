"""macOS wake/sleep method.

A Wake-on-LAN magic packet usually brings a sleeping Mac only into a
network-only background wake: the NIC answers but the display stays dark and
the session doesn't resume. This method keeps sending magic packets until the
Mac answers ping, then asks the Mac over SSH to schedule a full wake a couple of
seconds out, which brings it fully awake. Powering down puts the Mac to sleep
rather than shutting it down, since a Mac generally can't be woken by WOL from
a full shutdown.
"""

import time
from typing import Any

from .base import ACTION_DOWN, ACTION_UP, Method, register, require_key
from .ping import PingMethod
from .ssh import DEFAULT_SSH_PORT, DEFAULT_SSH_USERNAME, resolve_key_path, run_ssh_command
from .wol import DEFAULT_WOL_PORT, WolMethod
from ..errors import ExecutionError

DEFAULT_PACKETS_PER_ATTEMPT = 3
DEFAULT_RETRY_INTERVAL_SECONDS = 1.0
DEFAULT_WAKE_TIMEOUT_SECONDS = 20.0
FULL_WAKE_DELAY_SECONDS = 2
PMSET_DATE_FORMAT = "+%m/%d/%Y %H:%M:%S"
DEFAULT_WAKE_COMMAND = (
    f"sudo pmset schedule wake "
    f"\"$(date -v+{FULL_WAKE_DELAY_SECONDS}S '{PMSET_DATE_FORMAT}')\""
)
DEFAULT_SLEEP_COMMAND = "pmset sleepnow"


@register
class MacosMethod(Method):
    """Wake a Mac fully (WOL until it answers ping, then a scheduled pmset wake)
    and put it to sleep (pmset sleepnow), both over the circadiand SSH identity.

    Config:
        host:           target address. Normally inherited from the host-level
                        ``host`` field; only set here to override it.
        mac:            the Mac's wired NIC MAC address (required)
        broadcast:      broadcast/IP address for magic packets (optional)
        port:           UDP port for magic packets (optional, default 9)
        count:          magic packets per attempt (optional, default 3)
        retry_interval: seconds between attempts (optional, default 1)
        wake_timeout:   seconds to keep trying before giving up (optional,
                        default 20)
        username:       SSH user (optional, default "circadiand")
        ssh_port:       SSH port (optional, default 22)
        key_path:       per-method private key override (optional)
        wake_command:   command that turns the background wake into a full
                        wake (optional, default schedules a pmset wake 2s out)
        sleep_command:  command run to power down (optional, default
                        "pmset sleepnow")
    """

    TYPE = "macos"
    SUPPORTS_UP = True
    SUPPORTS_DOWN = True
    USES_SHARED_HOST = True

    def __init__(self, hostname: str, **config: Any):
        super().__init__(hostname, **config)
        self.host = require_key(config, "host", hostname, self.TYPE)
        self.mac = require_key(config, "mac", hostname, self.TYPE)
        self.retry_interval = float(
            config.get("retry_interval", DEFAULT_RETRY_INTERVAL_SECONDS)
        )
        self.wake_timeout = float(config.get("wake_timeout", DEFAULT_WAKE_TIMEOUT_SECONDS))
        self.username = config.get("username", DEFAULT_SSH_USERNAME)
        self.ssh_port = int(config.get("ssh_port", DEFAULT_SSH_PORT))
        self.key_path = config.get("key_path")
        self.wake_command = config.get("wake_command", DEFAULT_WAKE_COMMAND)
        self.sleep_command = config.get("sleep_command", DEFAULT_SLEEP_COMMAND)

        self._wol = WolMethod(
            hostname,
            mac=self.mac,
            broadcast=config.get("broadcast"),
            port=config.get("port", DEFAULT_WOL_PORT),
            count=config.get("count", DEFAULT_PACKETS_PER_ATTEMPT),
        )
        self._ping = PingMethod(hostname, host=self.host)

    def _run(self, action: str, command: str) -> None:
        run_ssh_command(
            self.TYPE,
            action,
            host=self.host,
            port=self.ssh_port,
            username=self.username,
            key_path=resolve_key_path(self.key_path, self.TYPE, action),
            command=command,
        )

    def _wake_until_reachable(self) -> float:
        """Send magic packets until the Mac answers ping; return seconds taken."""
        started = time.monotonic()
        deadline = started + self.wake_timeout
        while True:
            try:
                self._wol.power_up()
                alive = self._ping.check()
            except Exception as exc:
                raise ExecutionError(self.TYPE, ACTION_UP, str(exc)) from exc

            if alive:
                return time.monotonic() - started
            if time.monotonic() >= deadline:
                raise ExecutionError(
                    self.TYPE,
                    ACTION_UP,
                    f"{self.host} did not answer ping within {self.wake_timeout:g}s "
                    f"of Wake-on-LAN to {self.mac}",
                )
            time.sleep(self.retry_interval)

    def power_up(self) -> str:
        elapsed = self._wake_until_reachable()
        self._run(ACTION_UP, self.wake_command)
        return (
            f"woke {self.mac} ({self.host} answered after {elapsed:.1f}s) "
            f"and scheduled a full wake"
        )

    def power_down(self) -> str:
        self._run(ACTION_DOWN, self.sleep_command)
        return f"ran '{self.sleep_command}' on {self.host}"
