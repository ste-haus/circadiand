"""Windows sleep method.

Runs the sleep command that the ``windows.ps1`` setup script installs, over SSH.
Powering down puts the machine to sleep and never shuts it down, so that
Wake-on-LAN can bring it back.
"""

from typing import Any

from .base import ACTION_DOWN, Method, register, require_key
from .ssh import DEFAULT_SSH_PORT, DEFAULT_SSH_USERNAME, resolve_key_path, run_ssh_command

# Where the setup script installs the command. It has no spaces so that it runs
# the same whether the target's SSH shell is cmd or PowerShell, and it sits in a
# directory standard users can't write to.
SLEEP_COMMAND_PATH = r"C:\Windows\circadiand-sleep.cmd"


@register
class WindowsMethod(Method):
    """Put a Windows machine to sleep over the circadiand SSH identity.

    Config:
        host:          target address. Normally inherited from the host-level
                       ``host`` field; only set here to override it.
        username:      SSH user (optional, default "circadiand")
        port:          SSH port (optional, default 22)
        key_path:      per-method private key override (optional)
        sleep_command: command run to power down (optional, default is the one
                       installed by the windows.ps1 setup script)
    """

    TYPE = "windows"
    SUPPORTS_DOWN = True
    USES_SHARED_HOST = True

    def __init__(self, hostname: str, **config: Any):
        super().__init__(hostname, **config)
        self.host = require_key(config, "host", hostname, self.TYPE)
        self.username = config.get("username", DEFAULT_SSH_USERNAME)
        self.port = int(config.get("port", DEFAULT_SSH_PORT))
        self.key_path = config.get("key_path")
        self.sleep_command = config.get("sleep_command", SLEEP_COMMAND_PATH)

    def power_down(self) -> str:
        run_ssh_command(
            self.TYPE,
            ACTION_DOWN,
            host=self.host,
            port=self.port,
            username=self.username,
            key_path=resolve_key_path(self.key_path, self.TYPE, ACTION_DOWN),
            command=self.sleep_command,
        )
        return f"ran '{self.sleep_command}' on {self.host}"
