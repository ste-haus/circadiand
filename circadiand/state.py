"""Best-effort persistence of each host's recent changes of state.

Without it, every restart would make each host look as if it had just changed, and
clear its uptime history.
"""

import json
import logging
import os
from datetime import datetime
from pathlib import Path

STATE_FILENAME = "state.json"

KEY_STATE = "state"
KEY_SINCE = "since"

_LOGGER = logging.getLogger("circadiand")


def _is_valid(entry: object) -> bool:
    if not isinstance(entry, dict) or not isinstance(entry.get(KEY_STATE), str):
        return False
    try:
        return datetime.fromisoformat(entry[KEY_SINCE]).tzinfo is not None
    except (KeyError, TypeError, ValueError):
        return False


class StateFile:
    """A JSON file of ``{hostname: [{"state": ..., "since": ...}, ...]}``, with
    each host's spells oldest first."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._warned = False

    def load(self) -> dict[str, list[dict[str, str]]]:
        """Return each host's saved spells, skipping any host with anything missing or malformed."""
        try:
            raw = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            _LOGGER.warning("ignoring unreadable state file %s: %s", self.path, exc)
            return {}
        if not isinstance(raw, dict):
            return {}
        return {
            name: entries
            for name, entries in raw.items()
            if isinstance(entries, list) and entries and all(map(_is_valid, entries))
        }

    def save(self, entries: dict[str, list[dict[str, str]]]) -> None:
        """Replace the file atomically. A failure is logged once, never raised."""
        partial = self.path.with_name(self.path.name + ".tmp")
        try:
            partial.write_text(json.dumps(entries, indent=2, sort_keys=True) + "\n")
            os.replace(partial, self.path)
        except OSError as exc:
            if not self._warned:
                _LOGGER.warning(
                    "can't write %s, so time in state will reset on restart: %s",
                    self.path,
                    exc,
                )
                self._warned = True
        else:
            self._warned = False
