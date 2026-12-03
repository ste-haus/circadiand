"""SSH power-off method.

Connects as the dedicated ``circadiand`` identity (private key injected into the
container) and runs a shutdown command on the target. Host-key checking uses
AutoAddPolicy — pragmatic for a trusted network; tighten to a mounted
known_hosts later if desired.
"""

from typing import Any, Optional

import paramiko

from .base import ACTION_DOWN, Method, register, require_key
from ..errors import ExecutionError
from ..utils import get_env_str

DEFAULT_SSH_PORT = 22
DEFAULT_SSH_USERNAME = "circadiand"
DEFAULT_SHUTDOWN_COMMAND = "sudo shutdown -h now"
ENV_SSH_KEY = "CIRCADIAND_SSH_KEY"
CONNECT_TIMEOUT_SECONDS = 10
COMMAND_TIMEOUT_SECONDS = 15


def resolve_key_path(key_path: Optional[str], method_type: str, action: str) -> str:
    """Return the per-method key override, else the circadiand identity key."""
    resolved = key_path or get_env_str(ENV_SSH_KEY)
    if not resolved:
        raise ExecutionError(method_type, action, f"no SSH key configured (${ENV_SSH_KEY})")
    return resolved


def run_ssh_command(
    method_type: str,
    action: str,
    *,
    host: str,
    port: int,
    username: str,
    key_path: str,
    command: str,
) -> None:
    """Run ``command`` on ``host`` over SSH, raising ExecutionError on any failure.

    Failures are attributed to ``method_type``/``action`` so callers other than
    the ``ssh`` method report under their own name.
    """
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(
            hostname=host,
            port=port,
            username=username,
            key_filename=key_path,
            timeout=CONNECT_TIMEOUT_SECONDS,
        )
        _, stdout, stderr = client.exec_command(command, timeout=COMMAND_TIMEOUT_SECONDS)
        exit_status = stdout.channel.recv_exit_status()
        if exit_status != 0:
            detail = stderr.read().decode(errors="replace").strip() or "no stderr"
            raise ExecutionError(method_type, action, f"exit {exit_status}: {detail}")
    except ExecutionError:
        raise
    except Exception as exc:
        raise ExecutionError(method_type, action, str(exc)) from exc
    finally:
        client.close()


@register
class SshMethod(Method):
    """Power a host off by running a shutdown command over SSH.

    Config:
        host:             target address. Normally inherited from the host-level
                          ``host`` field; only set here to override it.
        username:         SSH user (optional, default "circadiand")
        port:             SSH port (optional, default 22)
        key_path:         per-method private key override (optional). When unset,
                          the resolved circadiand identity ($CIRCADIAND_SSH_KEY)
                          is used at call time.
        shutdown_command: command to run (optional, default
                          "sudo shutdown -h now")
    """

    TYPE = "ssh"
    SUPPORTS_DOWN = True
    USES_SHARED_HOST = True

    def __init__(self, hostname: str, **config: Any):
        super().__init__(hostname, **config)
        self.host = require_key(config, "host", hostname, self.TYPE)
        self.username = config.get("username", DEFAULT_SSH_USERNAME)
        self.port = int(config.get("port", DEFAULT_SSH_PORT))
        # Explicit per-method override; the identity default is resolved lazily so
        # the keypair can be set up after the config (and its methods) are parsed.
        self.key_path = config.get("key_path")
        self.shutdown_command = config.get("shutdown_command", DEFAULT_SHUTDOWN_COMMAND)

    def _resolve_key_path(self) -> str:
        return resolve_key_path(self.key_path, self.TYPE, ACTION_DOWN)

    def power_down(self) -> str:
        run_ssh_command(
            self.TYPE,
            ACTION_DOWN,
            host=self.host,
            port=self.port,
            username=self.username,
            key_path=self._resolve_key_path(),
            command=self.shutdown_command,
        )
        return f"ran '{self.shutdown_command}' on {self.host}"
