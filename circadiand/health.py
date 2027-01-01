"""Background liveliness monitoring.

``HealthMonitor`` runs one daemon worker thread per monitored host. Each worker
probes its host with the configured ``health`` method (see
:meth:`~circadiand.config.Config.resolve_health`), then sleeps for the host's
interval, writing the latest result into a shared status map the API reads.

The monitor reads config through the same :class:`~circadiand.reload.ConfigStore`
the API uses, and registers :meth:`reconcile` as a reload listener so workers are
started, stopped, and restarted when hosts or their health config change — no
restart required.
"""

import dataclasses
import logging
import math
import threading
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional, Union

from .config import Config
from .reload import ConfigStore
from .state import KEY_SINCE, KEY_STATE, StateFile

HEALTH_ALIVE = "alive"
HEALTH_DEAD = "dead"
HEALTH_UNKNOWN = "unknown"

# Per-host rolling history: keep at most the last hour of probes, capped at 100
# samples (whichever bound is hit first — 100 covers a full hour at intervals
# >= 36s; faster intervals are capped by count).
MAX_SAMPLES = 100
MAX_SAMPLE_AGE_SECONDS = 3600

# A change of state lasting this many probes or fewer is a blip (a lost ping, not
# a reboot): when the old state returns, so does the time it began.
MAX_BLIP_PROBES = 2

UPTIME_HOURS = 24

_LOGGER = logging.getLogger("circadiand")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclasses.dataclass
class HealthSample:
    state: str                      # alive | dead | unknown
    checked_at: str                 # UTC ISO-8601 of the probe
    detail: Optional[str] = None    # down/error message when not alive


@dataclasses.dataclass
class Uptime:
    """Shares of time spent alive, from 0 to 1, or None where it isn't known."""

    ratio: Optional[float]
    hours: list[Optional[float]]    # one per hour, oldest first


@dataclasses.dataclass
class HealthStatus:
    state: str                      # alive | dead | unknown
    method: str                     # method type used to probe
    interval: int                   # probe interval in seconds
    checked_at: Optional[str]       # UTC ISO-8601 of the last probe
    detail: Optional[str] = None    # down/error message when not alive
    # Recent probes, oldest first (bounded to the last hour / MAX_SAMPLES).
    samples: list[HealthSample] = dataclasses.field(default_factory=list)
    since: Optional[str] = None     # UTC ISO-8601 of when this state began
    uptime: Optional[Uptime] = None


@dataclasses.dataclass
class _Spell:
    """An unbroken stretch of one state, lasting until the next spell begins."""

    state: str
    since: str


def _summarize_uptime(spells: list[_Spell], now: datetime) -> Uptime:
    """Work out how much of each of the last UPTIME_HOURS a host was alive."""
    starts = [datetime.fromisoformat(spell.since) for spell in spells]
    ends = [*starts[1:], now]
    hour = timedelta(hours=1)

    def seconds_in(state_matches: Callable[[str], bool], begin: datetime) -> float:
        return sum(
            max(0.0, (min(end, begin + hour) - max(start, begin)).total_seconds())
            for spell, start, end in zip(spells, starts, ends)
            if state_matches(spell.state)
        )

    alive_total = known_total = 0.0
    hours: list[Optional[float]] = []
    for age in range(UPTIME_HOURS, 0, -1):
        begin = now - age * hour
        alive = seconds_in(lambda state: state == HEALTH_ALIVE, begin)
        known = seconds_in(lambda state: state != HEALTH_UNKNOWN, begin)
        hours.append(alive / known if known else None)
        alive_total += alive
        known_total += known
    return Uptime(ratio=alive_total / known_total if known_total else None, hours=hours)


class _Worker:
    """A daemon thread that probes one host on its interval until stopped."""

    def __init__(self, hostname: str, method_type: str, interval: int,
                 run_check: Callable[[str], None]):
        self.hostname = hostname
        self.method_type = method_type
        self.interval = interval
        self._run_check = run_check
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, name=f"health-{hostname}", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._run_check(self.hostname)
            # Event-based wait so a stop is honored promptly between probes.
            self._stop.wait(self.interval)


class HealthMonitor:
    """Owns the per-host health workers and the status map the API reads."""

    def __init__(
        self,
        source: Union[Config, ConfigStore],
        state_file: Optional[StateFile] = None,
    ):
        self._store = source if isinstance(source, ConfigStore) else None
        self._fixed = None if self._store is not None else source
        self._status: dict[str, HealthStatus] = {}
        self._history: dict[str, deque[HealthSample]] = {}
        self._workers: dict[str, _Worker] = {}
        self._warned: set[str] = set()
        self._lock = threading.Lock()
        self._state_file = state_file
        self._save_lock = threading.Lock()
        saved = state_file.load() if state_file is not None else {}
        # Oldest first; the last is current. Covers UPTIME_HOURS.
        self._spells: dict[str, list[_Spell]] = {
            hostname: [_Spell(entry[KEY_STATE], entry[KEY_SINCE]) for entry in entries]
            for hostname, entries in saved.items()
        }
        # Probes seen in the current spell. A spell from before a restart is absent.
        self._probes: dict[str, int] = {}

    def _current(self) -> Config:
        return self._store.config if self._store is not None else self._fixed

    @staticmethod
    def _prune(history: "deque[HealthSample]") -> None:
        """Drop samples older than the retention window (count is capped by the
        deque's maxlen). Must be called with the lock held."""
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=MAX_SAMPLE_AGE_SECONDS)
        while history and datetime.fromisoformat(history[0].checked_at) < cutoff:
            history.popleft()

    def get(self, hostname: str) -> Optional[HealthStatus]:
        with self._lock:
            status = self._status.get(hostname)
            if status is None:
                return None
            history = self._history.get(hostname)
            if history is not None:
                self._prune(history)
            samples = list(history) if history else []
            uptime = _summarize_uptime(
                self._spells.get(hostname, []), datetime.now(timezone.utc)
            )
            return dataclasses.replace(status, samples=samples, uptime=uptime)

    def start(self) -> None:
        """Begin monitoring and reconcile on every future config reload."""
        if self._store is not None:
            self._store.add_listener(self.reconcile)
        self.reconcile()

    def stop(self) -> None:
        with self._lock:
            for worker in self._workers.values():
                worker.stop()
            self._workers.clear()

    def _advance(self, hostname: str, state: str, checked_at: str) -> bool:
        """Fold a probe into the host's spell; return whether the spell changed.
        Must be called with the lock held."""
        spells = self._spells.setdefault(hostname, [])
        if spells and spells[-1].state == state:
            if hostname in self._probes:
                self._probes[hostname] += 1
            return False

        is_blip_over = (
            len(spells) > 1
            and spells[-2].state == state
            and self._probes.get(hostname, math.inf) <= MAX_BLIP_PROBES
        )
        if is_blip_over:
            spells.pop()
            self._probes.pop(hostname)
            return True

        spells.append(_Spell(state, checked_at))
        self._probes[hostname] = 1

        # Keep the spell that was under way when the uptime window opens.
        window_start = datetime.fromisoformat(checked_at) - timedelta(hours=UPTIME_HOURS)
        while len(spells) > 1 and datetime.fromisoformat(spells[1].since) <= window_start:
            del spells[0]
        return True

    def _save_spells(self) -> None:
        if self._state_file is None:
            return
        # Held across the snapshot and the write so an older one can't land last.
        with self._save_lock:
            with self._lock:
                entries = {
                    hostname: [
                        {KEY_STATE: spell.state, KEY_SINCE: spell.since}
                        for spell in spells
                    ]
                    for hostname, spells in self._spells.items()
                }
            self._state_file.save(entries)

    def _run_check(self, hostname: str) -> None:
        """Probe one host once and record the result. Never raises."""
        resolved = self._current().resolve_health(hostname)
        if resolved is None:
            # No longer monitored (config changed under us) — drop stale state.
            with self._lock:
                self._status.pop(hostname, None)
                self._history.pop(hostname, None)
                self._spells.pop(hostname, None)
                self._probes.pop(hostname, None)
            return
        method, interval = resolved
        try:
            alive = method.check()
        except Exception as exc:  # a probe that can't run -> unknown, worker lives
            state, detail = HEALTH_UNKNOWN, str(exc)
        else:
            if alive:
                state, detail = HEALTH_ALIVE, None
            else:
                state, detail = HEALTH_DEAD, f"{hostname} is not responding to {method.TYPE}"

        checked_at = _now_iso()
        sample = HealthSample(state=state, checked_at=checked_at, detail=detail)
        with self._lock:
            spell_changed = self._advance(hostname, state, checked_at)
            self._status[hostname] = HealthStatus(
                state=state, method=method.TYPE, interval=interval,
                checked_at=checked_at, detail=detail,
                since=self._spells[hostname][-1].since,
            )
            history = self._history.setdefault(hostname, deque(maxlen=MAX_SAMPLES))
            history.append(sample)
            self._prune(history)
        if spell_changed:
            self._save_spells()

    def reconcile(self) -> None:
        """Align running workers with the hosts the current config wants probed."""
        active = self._current()
        desired: dict[str, tuple[str, int]] = {}
        for hostname, host in active.hosts.items():
            resolved = active.resolve_health(hostname)
            if resolved is not None:
                method, interval = resolved
                desired[hostname] = (method.TYPE, interval)
                self._warned.discard(hostname)
            elif (host.health or active.health) is not None:
                # Health configured but not usable on this host (a global default
                # naming a method the host lacks / can't check). Warn once.
                if hostname not in self._warned:
                    health = host.health or active.health
                    _LOGGER.warning(
                        "host '%s' health type '%s' is not usable "
                        "(method not defined or can't check); skipping",
                        hostname, health.type,
                    )
                    self._warned.add(hostname)

        with self._lock:
            for hostname in list(self._spells):
                if hostname not in desired:
                    del self._spells[hostname]
                    self._probes.pop(hostname, None)

            for hostname in list(self._workers):
                worker = self._workers[hostname]
                signature = desired.get(hostname)
                if signature != (worker.method_type, worker.interval):
                    worker.stop()
                    del self._workers[hostname]
                    if signature is None:
                        self._status.pop(hostname, None)
                        self._history.pop(hostname, None)

            for hostname, (method_type, interval) in desired.items():
                if hostname not in self._workers:
                    worker = _Worker(hostname, method_type, interval, self._run_check)
                    self._workers[hostname] = worker
                    worker.start()
