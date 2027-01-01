"""Time-in-state tracking and its persistence."""

import json
from datetime import datetime, timedelta, timezone
from itertools import count

import pytest

from circadiand import health
from circadiand.config import Config, Health
from circadiand.health import (
    MAX_BLIP_PROBES,
    UPTIME_HOURS,
    HealthMonitor,
    _Spell,
    _summarize_uptime,
)
from circadiand.state import StateFile

from .conftest import FakeMethod, make_host

SAVED_SINCE = "2026-01-01T00:00:00+00:00"


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """Give each probe its own, increasing timestamp."""
    ticks = count()
    monkeypatch.setattr(
        health, "_now_iso", lambda: f"2099-01-01T00:{next(ticks):02d}:00+00:00"
    )


@pytest.fixture
def method():
    return FakeMethod("ping", "nas", check=True)


def _monitor(method, state_file=None):
    host = make_host("nas", [method])
    host.health = Health(type="ping", interval=3600)
    return HealthMonitor(Config(hosts={"nas": host}, power={}), state_file)


def _probe(monitor, method, alive, times=1):
    method._alive = alive
    for _ in range(times):
        monitor._run_check("nas")
    return monitor.get("nas").since


def test_since_holds_while_state_does(method):
    monitor = _monitor(method)
    first = _probe(monitor, method, alive=True)
    assert _probe(monitor, method, alive=True, times=3) == first
    assert _probe(monitor, method, alive=False) > first


def test_blip_does_not_reset_since(method):
    monitor = _monitor(method)
    first = _probe(monitor, method, alive=True)
    _probe(monitor, method, alive=False, times=MAX_BLIP_PROBES)
    assert _probe(monitor, method, alive=True) == first


def test_longer_outage_resets_since(method):
    monitor = _monitor(method)
    _probe(monitor, method, alive=True)
    down = _probe(monitor, method, alive=False, times=MAX_BLIP_PROBES + 1)
    assert _probe(monitor, method, alive=True) > down


def test_since_survives_restart(method, tmp_path):
    path = tmp_path / "state.json"
    first = _probe(_monitor(method, StateFile(path)), method, alive=True)
    restarted = _monitor(method, StateFile(path))
    assert _probe(restarted, method, alive=True) == first


def test_state_that_changed_while_stopped_starts_now(method, tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"nas": [{"state": "alive", "since": SAVED_SINCE}]}))
    since = _probe(_monitor(method, StateFile(path)), method, alive=False)
    assert since > SAVED_SINCE
    assert json.loads(path.read_text())["nas"][-1] == {"state": "dead", "since": since}


def test_reconcile_forgets_removed_hosts(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"gone": [{"state": "alive", "since": SAVED_SINCE}]}))
    monitor = HealthMonitor(Config(hosts={}, power={}), StateFile(path))
    monitor.reconcile()
    assert monitor._spells == {}


@pytest.mark.parametrize("content", ["", "not json", "[]", '"text"'])
def test_load_ignores_unusable_file(tmp_path, content):
    path = tmp_path / "state.json"
    path.write_text(content)
    assert StateFile(path).load() == {}


def test_load_skips_bad_entries(tmp_path):
    path = tmp_path / "state.json"
    good = {"state": "alive", "since": SAVED_SINCE}
    path.write_text(json.dumps({
        "good": [good],
        "naive": [{"state": "alive", "since": "2026-01-01T00:00:00"}],
        "one-bad": [good, {"state": "alive"}],
        "bad-since": [{"state": "alive", "since": 5}],
        "empty": [],
        "not-a-list": good,
    }))
    assert StateFile(path).load() == {"good": [good]}


def test_unwritable_location_warns_once(tmp_path, caplog):
    state_file = StateFile(tmp_path / "missing" / "state.json")
    state_file.save({})
    state_file.save({})
    assert len([r for r in caplog.records if "can't write" in r.message]) == 1


# --- uptime -----------------------------------------------------------------------

NOW = datetime(2026, 1, 2, tzinfo=timezone.utc)


def _uptime(*spells):
    """Summarize (state, hours ago) pairs as of NOW."""
    return _summarize_uptime(
        [_Spell(state, (NOW - timedelta(hours=ago)).isoformat()) for state, ago in spells],
        NOW,
    )


def test_uptime_always_on():
    uptime = _uptime(("alive", 500))
    assert uptime.ratio == 1.0
    assert uptime.hours == [1.0] * UPTIME_HOURS


def test_uptime_splits_the_hour_of_a_change():
    uptime = _uptime(("alive", 500), ("dead", 2.25), ("alive", 1))
    assert uptime.hours == [1.0] * 21 + [0.75, 0.0, 1.0]
    assert uptime.ratio == pytest.approx(22.75 / 24)


def test_uptime_ignores_time_not_known():
    uptime = _uptime(("dead", 3), ("unknown", 2), ("alive", 1))
    assert uptime.hours == [None] * 21 + [0.0, None, 1.0]
    assert uptime.ratio == 0.5


def test_uptime_without_history():
    assert _uptime().ratio is None


def test_uptime_survives_restart_and_reaches_the_api_status(method, tmp_path, monkeypatch):
    monkeypatch.setattr(health, "_now_iso", lambda: datetime.now(timezone.utc).isoformat())
    began = datetime.now(timezone.utc) - timedelta(hours=30)
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"nas": [{"state": "alive", "since": began.isoformat()}]}))
    monitor = _monitor(method, StateFile(path))
    monitor._run_check("nas")
    assert monitor.get("nas").uptime.hours == [1.0] * UPTIME_HOURS


def test_old_spells_are_dropped_but_the_window_stays_covered(method, monkeypatch):
    times = iter(NOW + timedelta(hours=hours) for hours in (0, 1, 2, 30))
    monkeypatch.setattr(health, "_now_iso", lambda: next(times).isoformat())
    monitor = _monitor(method)
    monkeypatch.setattr(health, "MAX_BLIP_PROBES", 0)
    for alive in (True, False, True, False):
        _probe(monitor, method, alive=alive)
    assert [spell.state for spell in monitor._spells["nas"]] == ["alive", "dead"]
