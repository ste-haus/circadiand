"""Endpoint behavior, error contract, auth, and request logging."""

import logging
import re

import pytest
from fastapi.testclient import TestClient

from circadiand.addresses import AddressBook
from circadiand.api import create_api
from circadiand.config import Config, Health
from circadiand.errors import ExecutionError
from circadiand.health import (
    HEALTH_ALIVE,
    HEALTH_DEAD,
    HEALTH_UNKNOWN,
    HealthMonitor,
    HealthSample,
    HealthStatus,
)
from circadiand.methods.base import ACTION_DOWN, ACTION_UP

from .conftest import FAKE_PUBLIC_KEY, FakeMethod, make_host

UI_TOKEN = "s3cret"


def test_list(client):
    resp = client.get("/list")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"nas", "workstation"}

    nas = body["nas"]
    types = {m["type"]: m["actions"] for m in nas["methods"]}
    assert types["wol"] == ["up"]
    assert types["ssh"] == ["down"]
    assert nas["power"] == {"up": "ipmi", "down": "ssh"}

    # workstation has no per-host default -> resolves from the global defaults
    assert body["workstation"]["power"] == {"up": "wol", "down": "ssh"}


def test_list_sorts_hosts_by_name_ignoring_case():
    config_order = ["workstation", "Printer", "mediaCenter", "nas", "mediabox"]
    hosts = {
        name: make_host(name, [FakeMethod("wol", name, up=True)])
        for name in config_order
    }
    client = TestClient(create_api(Config(hosts=hosts, power={})))

    body = client.get("/list").json()

    assert list(body) == ["mediabox", "mediaCenter", "nas", "Printer", "workstation"]


def test_list_gives_group(client, config):
    config.groups = {"Servers": ["nas"]}
    body = client.get("/list").json()
    assert body["nas"]["group"] == "Servers"
    assert body["workstation"]["group"] is None


def test_groups_and_their_hosts_keep_config_order():
    names = ["workstation", "Printer", "nas", "backup"]
    hosts = {name: make_host(name, [FakeMethod("wol", name, up=True)]) for name in names}
    groups = {"Servers": ["nas", "backup"], "Desk": ["workstation", "Printer"]}
    client = TestClient(create_api(Config(hosts=hosts, power={}, groups=groups)))

    assert client.get("/groups").json() == [
        {"name": "Servers", "hosts": ["nas", "backup"]},
        {"name": "Desk", "hosts": ["workstation", "Printer"]},
    ]


def test_groups_empty_when_none_configured(client):
    resp = client.get("/groups")
    assert resp.status_code == 200
    assert resp.json() == []


def test_groups_and_list_need_no_key(config):
    config.groups = {"Servers": ["nas"]}
    client = TestClient(create_api(config, api_token=UI_TOKEN))
    assert client.get("/groups").json() == [{"name": "Servers", "hosts": ["nas"]}]
    assert client.get("/list").json()["nas"]["group"] == "Servers"


def test_list_leaks_no_secrets(client):
    # FakeMethods carry no secrets, but the contract is that /list exposes only
    # type/actions/defaults — never connection details.
    raw = client.get("/list").text
    assert "password" not in raw
    assert "mac" not in raw


def test_up_uses_host_default(client, config):
    resp = client.post("/nas/up")
    assert resp.status_code == 200
    body = resp.json()
    assert body["method"] == "ipmi"  # nas default.up
    assert body["action"] == "up"
    assert body["status"] == "ok"
    assert config.hosts["nas"].methods["ipmi"].calls == [ACTION_UP]


def test_up_explicit_method(client):
    resp = client.post("/nas/up", params={"method": "wol"})
    assert resp.status_code == 200
    assert resp.json()["method"] == "wol"


def test_down_uses_global_default(client):
    resp = client.post("/workstation/down")
    assert resp.status_code == 200
    assert resp.json()["method"] == "ssh"


def test_unknown_host_404(client):
    resp = client.post("/ghost/up")
    assert resp.status_code == 404


def test_method_not_on_host_404(client):
    resp = client.post("/workstation/up", params={"method": "ipmi"})
    assert resp.status_code == 404


def test_unsupported_action_400(client):
    # ssh supports down, not up
    resp = client.post("/nas/up", params={"method": "ssh"})
    assert resp.status_code == 400


def test_invalid_action_422(client):
    resp = client.post("/nas/sideways")
    assert resp.status_code == 422


def test_no_default_400():
    host = make_host("box", [FakeMethod("wol", "box", up=True)])
    config = Config(hosts={"box": host}, power={})
    client = TestClient(create_api(config))
    resp = client.post("/box/down")
    assert resp.status_code == 400


@pytest.mark.parametrize("params", [{}, {"method": "ssh"}])
def test_disabled_action_400(params):
    ssh = FakeMethod("ssh", "box", down=True)
    host = make_host("box", [FakeMethod("wol", "box", up=True), ssh], {"down": "none"})
    client = TestClient(create_api(Config(hosts={"box": host}, power={"up": "wol", "down": "ssh"})))

    resp = client.post("/box/down", params=params)
    assert resp.status_code == 400
    assert "disabled" in resp.text
    assert ssh.calls == []
    assert client.get("/list").json()["box"]["power"] == {"up": "wol"}


def test_driver_failure_502():
    failing = FakeMethod(
        "ssh", "box", down=True, raises=ExecutionError("ssh", "down", "timeout")
    )
    host = make_host("box", [failing], power={ACTION_DOWN: "ssh"})
    config = Config(hosts={"box": host}, power={})
    client = TestClient(create_api(config))
    resp = client.post("/box/down")
    assert resp.status_code == 502
    assert "timeout" in resp.json()["detail"]


# --- auth --------------------------------------------------------------------

def _auth_client():
    host = make_host("box", [FakeMethod("wol", "box", up=True)], {ACTION_UP: "wol"})
    config = Config(hosts={"box": host}, power={})
    return TestClient(create_api(config, api_token="s3cret"))


def test_auth_required_when_token_set():
    client = _auth_client()
    assert client.post("/box/up").status_code == 401


def test_auth_wrong_token():
    client = _auth_client()
    resp = client.post("/box/up", headers={"Authorization": "Bearer nope"})
    assert resp.status_code == 401


def test_auth_correct_token():
    client = _auth_client()
    resp = client.post("/box/up", headers={"Authorization": "Bearer s3cret"})
    assert resp.status_code == 200


def test_openapi_schema(client):
    resp = client.get("/openapi.json")
    assert resp.status_code == 200
    schema = resp.json()
    assert schema["info"]["title"] == "circadiand"
    assert {"/groups", "/list", "/public-key", "/{hostname}/{action}"} <= set(schema["paths"])


# --- public key --------------------------------------------------------------

def test_public_key_returns_plaintext(client):
    resp = client.get("/public-key")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    assert resp.text == FAKE_PUBLIC_KEY


def test_public_key_unauthenticated_even_with_token():
    host = make_host("box", [FakeMethod("wol", "box", up=True)], {ACTION_UP: "wol"})
    config = Config(hosts={"box": host}, power={})
    client = TestClient(
        create_api(config, api_token="s3cret", public_key=FAKE_PUBLIC_KEY)
    )
    # No Authorization header — public key must still be served.
    resp = client.get("/public-key")
    assert resp.status_code == 200
    assert resp.text == FAKE_PUBLIC_KEY


def test_public_key_404_when_unconfigured():
    host = make_host("box", [FakeMethod("wol", "box", up=True)], {ACTION_UP: "wol"})
    config = Config(hosts={"box": host}, power={})
    client = TestClient(create_api(config))  # no public_key
    assert client.get("/public-key").status_code == 404


# --- live reload via ConfigStore ---------------------------------------------

def test_api_reflects_configstore_swap(tmp_path):
    from circadiand.reload import ConfigStore

    one = make_host("alpha", [FakeMethod("wol", "alpha", up=True)], {ACTION_UP: "wol"})
    store = ConfigStore(tmp_path / "config.yaml", Config(hosts={"alpha": one}, power={}))
    client = TestClient(create_api(store))

    assert set(client.get("/list").json()) == {"alpha"}

    # Swap the live config the way reload() does internally.
    two_a = make_host("alpha", [FakeMethod("wol", "alpha", up=True)], {ACTION_UP: "wol"})
    two_b = make_host("beta", [FakeMethod("wol", "beta", up=True)], {ACTION_UP: "wol"})
    store._config = Config(
        hosts={"alpha": two_a, "beta": two_b},
        power={},
        groups={"Greek": ["beta", "alpha"]},
    )

    assert set(client.get("/list").json()) == {"alpha", "beta"}
    assert client.get("/groups").json() == [{"name": "Greek", "hosts": ["beta", "alpha"]}]


# --- health status: GET /{hostname} ------------------------------------------

class _FakeMonitor:
    def __init__(self, statuses: dict[str, HealthStatus]):
        self._statuses = statuses

    def get(self, hostname):
        return self._statuses.get(hostname)


def _health_client(config, statuses):
    return TestClient(create_api(config, health_monitor=_FakeMonitor(statuses)))


def test_health_alive_200(config):
    status = HealthStatus(HEALTH_ALIVE, "ping", 5, "2026-07-01T00:00:00+00:00")
    resp = _health_client(config, {"nas": status}).get("/nas")
    assert resp.status_code == 200
    body = resp.json()
    assert body["state"] == "alive"
    assert body["method"] == "ping"
    assert body["interval"] == 5
    assert body["detail"] is None


def test_health_dead_503_with_detail(config):
    status = HealthStatus(
        HEALTH_DEAD, "ping", 5, "2026-07-01T00:00:00+00:00",
        "nas is not responding to ping",
    )
    resp = _health_client(config, {"nas": status}).get("/nas")
    assert resp.status_code == 503
    assert "not responding" in resp.json()["detail"]


def test_health_unknown_503(config):
    status = HealthStatus(HEALTH_UNKNOWN, "ping", 5, None, "permission denied")
    resp = _health_client(config, {"nas": status}).get("/nas")
    assert resp.status_code == 503
    assert resp.json()["state"] == "unknown"


def test_health_unknown_host_404(config):
    resp = _health_client(config, {}).get("/ghost")
    assert resp.status_code == 404


def test_health_not_configured_404(config):
    # nas exists but has no health status recorded.
    resp = _health_client(config, {}).get("/nas")
    assert resp.status_code == 404


def test_health_no_monitor_404(client):
    # The default client fixture wires no health monitor.
    assert client.get("/nas").status_code == 404


def test_health_includes_recent_samples(config):
    samples = [
        HealthSample(HEALTH_DEAD, "2026-07-01T00:00:00+00:00", "was down"),
        HealthSample(HEALTH_ALIVE, "2026-07-01T00:00:10+00:00"),
    ]
    status = HealthStatus(
        HEALTH_ALIVE, "ping", 5, "2026-07-01T00:00:10+00:00", None, samples
    )
    resp = _health_client(config, {"nas": status}).get("/nas")
    assert resp.status_code == 200
    body = resp.json()
    assert [s["state"] for s in body["samples"]] == ["dead", "alive"]
    assert body["samples"][0]["detail"] == "was down"
    assert body["samples"][0]["checked_at"] == "2026-07-01T00:00:00+00:00"


def test_health_route_does_not_shadow_list(config):
    # /list must still resolve to the list handler, not the health handler.
    resp = _health_client(config, {}).get("/list")
    assert resp.status_code == 200
    assert set(resp.json()) == {"nas", "workstation"}


# --- health in /list ---------------------------------------------------------

def _listed_health(config, statuses):
    resp = _health_client(config, statuses).get("/list")
    assert resp.status_code == 200
    return {name: info["health"] for name, info in resp.json().items()}


def test_list_health_alive(config):
    samples = [HealthSample(HEALTH_ALIVE, "2026-07-01T00:00:00+00:00")]
    status = HealthStatus(
        HEALTH_ALIVE, "ping", 5, "2026-07-01T00:00:00+00:00", None, samples,
        since="2026-06-30T00:00:00+00:00",
    )

    # The exact dict also asserts that ``samples`` is left out.
    assert _listed_health(config, {"nas": status})["nas"] == {
        "state": "alive",
        "method": "ping",
        "interval": 5,
        "checked_at": "2026-07-01T00:00:00+00:00",
        "since": "2026-06-30T00:00:00+00:00",
        "uptime": None,
        "detail": None,
    }


def test_list_health_dead_is_still_200(config):
    status = HealthStatus(
        HEALTH_DEAD, "ping", 5, "2026-07-01T00:00:00+00:00",
        "nas is not responding to ping",
    )

    health = _listed_health(config, {"nas": status})["nas"]

    assert health["state"] == "dead"
    assert health["detail"] == "nas is not responding to ping"


def test_list_health_null_when_unmonitored(config):
    status = HealthStatus(HEALTH_ALIVE, "ping", 5, "2026-07-01T00:00:00+00:00")

    assert _listed_health(config, {"nas": status})["workstation"] is None


def test_list_health_null_without_monitor(client):
    body = client.get("/list").json()

    assert [info["health"] for info in body.values()] == [None, None]


def test_list_health_null_before_first_probe():
    ping = FakeMethod("ping", "nas", check=True)
    host = make_host("nas", [ping])
    host.health = Health(type="ping", interval=5)
    config = Config(hosts={"nas": host}, power={})
    # Never started, so no probe has run.
    monitor = HealthMonitor(config)
    client = TestClient(create_api(config, health_monitor=monitor))

    assert client.get("/list").json()["nas"]["health"] is None
    assert client.get("/nas").status_code == 404
    assert ping.calls == []


# --- request logging ---------------------------------------------------------

def _request_logs(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "circadiand"]


def test_power_logs_action_method_and_source(client, caplog):
    caplog.set_level(logging.INFO, logger="circadiand")
    client.post("/nas/up")
    client.post("/nas/up", params={"method": "wol"})

    default_run, query_run = _request_logs(caplog)
    assert default_run.levelno == logging.INFO
    assert default_run.getMessage() == (
        "power host=nas action=up method=ipmi method_source=default "
        'status=ok detail="ipmi on"'
    )
    assert "method=wol method_source=query" in query_run.getMessage()


def test_power_failure_logs_warning_once(caplog):
    failing = FakeMethod(
        "ssh", "box", down=True, raises=ExecutionError("ssh", "down", "timeout")
    )
    host = make_host("box", [failing], power={ACTION_DOWN: "ssh"})
    client = TestClient(create_api(Config(hosts={"box": host}, power={})))
    caplog.set_level(logging.INFO, logger="circadiand")
    client.post("/box/down")

    (record,) = _request_logs(caplog)
    assert record.levelno == logging.WARNING
    assert record.getMessage() == (
        "power host=box action=down method=ssh method_source=default "
        "status=error detail=timeout"
    )


def test_rejected_request_logs_host(client, caplog):
    caplog.set_level(logging.INFO, logger="circadiand")
    client.post("/nas/up", params={"method": "ssh"})

    (record,) = _request_logs(caplog)
    assert record.levelno == logging.WARNING
    assert record.getMessage().startswith(
        'rejected host=nas request="POST /nas/up" status=400 '
    )


def test_status_logs_parsed_result(config, caplog):
    status = HealthStatus(
        HEALTH_DEAD, "ping", 5, "2026-07-01T00:00:00+00:00",
        "nas is not responding to ping",
    )
    caplog.set_level(logging.INFO, logger="circadiand")
    _health_client(config, {"nas": status}).get("/nas")

    (record,) = _request_logs(caplog)
    assert record.getMessage() == (
        "status host=nas state=dead method=ping interval=5 "
        'checked_at=2026-07-01T00:00:00+00:00 detail="nas is not responding to ping"'
    )


def test_status_omits_empty_detail(config, caplog):
    status = HealthStatus(HEALTH_ALIVE, "ping", 5, "2026-07-01T00:00:00+00:00")
    caplog.set_level(logging.INFO, logger="circadiand")
    _health_client(config, {"nas": status}).get("/nas")

    (record,) = _request_logs(caplog)
    assert "detail=" not in record.getMessage()



# --- favicon & docs -------------------------------------------------------------

ICO_MAGIC = b"\x00\x00\x01\x00"


def test_favicon_served(client):
    resp = client.get("/favicon.ico")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/x-icon"
    assert resp.content.startswith(ICO_MAGIC)


def test_favicon_unauthenticated_even_with_token():
    client = _auth_client()
    assert client.get("/favicon.ico").status_code == 200


def test_favicon_not_in_schema(client):
    assert "/favicon.ico" not in client.get("/openapi.json").json()["paths"]


def test_touch_icon_served_without_a_key():
    client = _auth_client()
    resp = client.get("/apple-touch-icon.png")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.content.startswith(b"\x89PNG")
    assert 'href="apple-touch-icon.png"' in client.get("/").text


def test_swagger_ui_uses_favicon_and_keeps_sorting(client):
    resp = client.get("/docs")
    assert resp.status_code == 200
    assert 'href="/favicon.ico"' in resp.text
    assert '"operationsSorter": "alpha"' in resp.text
    assert client.get("/docs/oauth2-redirect").status_code == 200


def test_redoc_uses_favicon(client):
    resp = client.get("/redoc")
    assert resp.status_code == 200
    assert 'href="/favicon.ico"' in resp.text


def test_root_serves_ui(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "default-src 'none'" in resp.headers["content-security-policy"]
    assert 'href="docs"' in resp.text


def test_ui_files_referenced_by_page_are_served(client):
    references = re.findall(r'(?:src|href)="(ui/[^"]+)"', client.get("/").text)
    assert len(references) == 4
    for reference in references:
        assert client.get(f"/{reference}").status_code == 200, reference


def test_ui_fonts_referenced_by_styles_are_served(client):
    fonts = re.findall(r'url\("([^"]+)"\)', client.get("/ui/style.css").text)
    assert len(fonts) == 2
    for font in fonts:
        resp = client.get(f"/ui/{font}")
        assert resp.headers["content-type"] == "font/woff2"
        assert resp.content.startswith(b"wOF2")


def test_ui_media_types(client):
    assert client.get("/ui/app.js").headers["content-type"].startswith("text/javascript")
    assert client.get("/ui/logo.svg").headers["content-type"] == "image/svg+xml"


@pytest.mark.parametrize("name", ["nope.js", "..%2Ffavicon.ico", "%2e%2e%2f%2e%2e%2fapi.py"])
def test_ui_unknown_file_404(client, name):
    assert client.get(f"/ui/{name}").status_code == 404


def test_ui_loads_without_key(config):
    client = TestClient(create_api(config, api_token=UI_TOKEN))
    assert client.get("/").status_code == 200
    assert client.get("/ui/app.js").status_code == 200


# --- auth check -----------------------------------------------------------------

def test_auth_not_required(client):
    assert client.get("/auth").json() == {"required": False, "valid": True}


@pytest.mark.parametrize(
    "headers, valid",
    [
        ({}, False),
        ({"Authorization": "Bearer wrong"}, False),
        ({"Authorization": f"Basic {UI_TOKEN}"}, False),
        ({"Authorization": f"Bearer {UI_TOKEN}"}, True),
    ],
)
def test_auth_required(config, headers, valid):
    client = TestClient(create_api(config, api_token=UI_TOKEN))
    resp = client.get("/auth", headers=headers)
    assert resp.status_code == 200
    assert resp.json() == {"required": True, "valid": valid}
    assert resp.headers["cache-control"] == "no-store"


def test_non_ascii_token_is_rejected_not_an_error(config):
    client = TestClient(create_api(config, api_token=UI_TOKEN))
    resp = client.get("/auth", headers={"Authorization": "Bearer clé".encode("latin-1")})
    assert resp.json()["valid"] is False


# --- host IPs -------------------------------------------------------------------

def test_list_ip(config):
    config.hosts["nas"].address = "192.0.2.10"
    client = TestClient(create_api(config, address_book=AddressBook(config)))
    body = client.get("/list").json()
    assert body["nas"]["ip"] == "192.0.2.10"
    assert body["workstation"]["ip"] is None


def test_list_ip_needs_key_when_one_is_set(config):
    config.hosts["nas"].address = "192.0.2.10"
    client = TestClient(
        create_api(config, api_token=UI_TOKEN, address_book=AddressBook(config))
    )
    assert client.get("/list").json()["nas"]["ip"] is None
    resp = client.get("/list", headers={"Authorization": f"Bearer {UI_TOKEN}"})
    assert resp.json()["nas"]["ip"] == "192.0.2.10"
