"""Background lookup of each host's IP address, for display.

A host's configured address may be a name, and resolving one can block for
seconds, so a daemon thread does it and the API only reads the cached answers.
"""

import ipaddress
import logging
import socket
import threading
from typing import Optional, Union

from .config import Config
from .reload import ConfigStore

RESOLVE_INTERVAL_SECONDS = 60

_LOGGER = logging.getLogger("circadiand")


def _is_ip(address: str) -> bool:
    try:
        ipaddress.ip_address(address)
    except ValueError:
        return False
    return True


def _lookup(address: str) -> Optional[str]:
    """Return the first IP for a name, preferring IPv4, or None."""
    try:
        results = socket.getaddrinfo(address, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return None
    ordered = sorted(results, key=lambda result: result[0] != socket.AF_INET)
    return ordered[0][4][0] if ordered else None


class AddressBook:
    """Maps configured addresses to IPs, refreshed on an interval and on reload."""

    def __init__(self, source: Union[Config, ConfigStore]):
        self._store = source if isinstance(source, ConfigStore) else None
        self._fixed = None if self._store is not None else source
        self._ips: dict[str, str] = {}
        self._wake = threading.Event()

    def _current(self) -> Config:
        return self._store.config if self._store is not None else self._fixed

    def get(self, address: Optional[str]) -> Optional[str]:
        """Return the IP for a configured address, or None if not known (yet)."""
        if address is None or _is_ip(address):
            return address
        return self._ips.get(address)

    def refresh(self) -> None:
        """Look up every configured name, keeping the last answer on failure."""
        names = {
            host.address
            for host in self._current().hosts.values()
            if host.address is not None and not _is_ip(host.address)
        }
        for name in sorted(names):
            ip = _lookup(name)
            if ip is not None:
                self._ips[name] = ip

    def start(self) -> None:
        if self._store is not None:
            self._store.add_listener(self._wake.set)
        threading.Thread(target=self._loop, name="address-book", daemon=True).start()

    def _loop(self) -> None:
        while True:
            self._wake.clear()
            try:
                self.refresh()
            except Exception:  # a bad lookup must not end the thread
                _LOGGER.exception("address lookup failed")
            self._wake.wait(RESOLVE_INTERVAL_SECONDS)
