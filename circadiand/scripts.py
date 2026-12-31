"""Host setup scripts, rendered from the templates shipped with the package.

These scripts run as root or Administrator, so every value substituted into one
is checked against a strict allowlist and then quoted for the target shell.
"""

import dataclasses
import re
from importlib import resources
from typing import Callable, Optional

from .methods.ssh import DEFAULT_SHUTDOWN_COMMAND, DEFAULT_SSH_USERNAME
from .methods.windows import SLEEP_COMMAND_PATH

TEMPLATE_DIR = "templates"
TEMPLATE_PLACEHOLDER = re.compile(r"@@([A-Z_]+)@@")

SCRIPTS_PATH = "/scripts"
QUERY_USER = "user"

# Valid as a local account name on both Linux and Windows (20 characters max).
USERNAME_PATTERN = re.compile(r"[a-z][a-z0-9_-]{0,19}")
RESERVED_USERNAMES = frozenset(
    {
        "root", "admin", "administrator", "guest", "system", "defaultaccount",
        "wdagutilityaccount", "localservice", "networkservice", "trustedinstaller",
        "daemon", "bin", "sys", "sync", "games", "man", "lp", "mail", "news",
        "uucp", "proxy", "backup", "list", "irc", "gnats", "nobody", "sshd",
        "messagebus", "syslog", "sudo", "adm", "wheel", "users",
        "con", "prn", "aux", "nul",
        *(f"com{port}" for port in range(10)),
        *(f"lpt{port}" for port in range(10)),
    }
)

MAX_URL_LENGTH = 2048
URL_PATTERN = re.compile(
    r"https?://"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9.])?|\[[0-9A-Fa-f:.]+\])"
    r"(?::[0-9]{1,5})?"
    r"(?:/[A-Za-z0-9._~-]+)*"
)

# Key type and base64 body; any comment is dropped.
PUBLIC_KEY_PATTERN = re.compile(
    r"((?:ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)) [A-Za-z0-9+/]+={0,3})"
    r"(?:[ \t][^\r\n]*)?"
)
PUBLIC_KEY_COMMENT = "circadiand"

# PowerShell also treats the typographic single quotes as string delimiters.
POWERSHELL_QUOTES = re.compile("(['\u2018\u2019\u201a\u201b])")

# The sudoers rule has to name the binary by the path sudo resolves it to.
SHUTDOWN_PATH = "/usr/sbin/shutdown"
SUDO_SHUTDOWN_PREFIX = "sudo shutdown "


class InvalidScriptValue(ValueError):
    """A value that would go into a script failed validation."""


def quote_shell(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def quote_powershell(value: str) -> str:
    return "'" + POWERSHELL_QUOTES.sub(r"\1\1", value) + "'"


def _sudo_shutdown_command() -> str:
    """The sudoers form of the command the ssh method runs by default."""
    if not DEFAULT_SHUTDOWN_COMMAND.startswith(SUDO_SHUTDOWN_PREFIX):
        raise ValueError(f"unexpected default shutdown command: {DEFAULT_SHUTDOWN_COMMAND}")
    arguments = DEFAULT_SHUTDOWN_COMMAND.removeprefix(SUDO_SHUTDOWN_PREFIX)
    return f"{SHUTDOWN_PATH} {arguments}"


@dataclasses.dataclass(frozen=True)
class Script:
    name: str
    platform: str
    description: str
    quote: Callable[[str], str]
    command_format: str
    values: Callable[[], dict[str, str]]

    def url(self, base_url: str, username: str) -> str:
        url = f"{base_url}{SCRIPTS_PATH}/{self.name}"
        if username != DEFAULT_SSH_USERNAME:
            url = f"{url}?{QUERY_USER}={username}"
        return url

    def command(self, base_url: str, username: str) -> str:
        """The one-line install command."""
        return self.command_format.format(url=self.quote(self.url(base_url, username)))

    def render(self, *, base_url: str, username: str, public_key: str) -> str:
        values = {
            "BASE_URL": base_url,
            "USERNAME": username,
            "PUBLIC_KEY": public_key,
            "INSTALL_COMMAND": self.command(base_url, username),
            **self.values(),
        }
        template = (
            resources.files(__package__).joinpath(TEMPLATE_DIR, self.name).read_text("utf-8")
        )
        # A single pass, so a substituted value is never expanded again.
        return TEMPLATE_PLACEHOLDER.sub(
            lambda match: self.quote(values[match.group(1)]), template
        )


SCRIPTS = {
    script.name: script
    for script in (
        Script(
            name="ubuntu.sh",
            platform="ubuntu",
            description="Set up an Ubuntu host so circadiand can shut it down over SSH.",
            quote=quote_shell,
            command_format="curl -fsSL {url} | sudo bash",
            values=lambda: {"SUDO_COMMAND": _sudo_shutdown_command()},
        ),
        Script(
            name="windows.ps1",
            platform="windows",
            description=(
                "Set up a Windows host so circadiand can put it to sleep over SSH. "
                "Run from an administrator PowerShell."
            ),
            quote=quote_powershell,
            command_format="irm {url} | iex",
            values=lambda: {"SLEEP_COMMAND_PATH": SLEEP_COMMAND_PATH},
        ),
    )
}


def validate_username(username: Optional[str]) -> str:
    if username is None:
        return DEFAULT_SSH_USERNAME
    if not USERNAME_PATTERN.fullmatch(username):
        raise InvalidScriptValue(
            "user must be 1-20 characters of a-z, 0-9, '_' or '-', starting with a letter"
        )
    if username in RESERVED_USERNAMES:
        raise InvalidScriptValue(f"user '{username}' is a built-in or reserved account")
    return username


def validate_url(url: str) -> str:
    url = url.rstrip("/")
    if len(url) > MAX_URL_LENGTH or not URL_PATTERN.fullmatch(url):
        raise InvalidScriptValue(
            "can't build a safe URL for this service; set CIRCADIAND_URL to its http(s) address"
        )
    return url


def clean_public_key(public_key: str) -> str:
    match = PUBLIC_KEY_PATTERN.fullmatch(public_key.strip())
    if not match:
        raise InvalidScriptValue("the configured public key is not a usable OpenSSH public key")
    return f"{match.group(1)} {PUBLIC_KEY_COMMENT}"
