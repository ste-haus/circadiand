"""Host setup scripts: endpoints, value validation and rendering."""

import shutil
import subprocess
from importlib import resources

import pytest
from fastapi.testclient import TestClient

from circadiand import scripts
from circadiand.api import create_api
from circadiand.methods.windows import SLEEP_COMMAND_PATH

from .conftest import REPO_ROOT

KEY_BODY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITESTKEY"
PUBLIC_KEY = f"{KEY_BODY} circadiand"
BASE_URL = "http://testserver"
NAMES = sorted(scripts.SCRIPTS)

HOSTILE_USERS = [
    "", "Root", "root", "administrator", "guest", "nobody", "con", "com1",
    "1abc", "-abc", "_apt", "a" * 21, "a b", "a.b", "a'; id; '", "a\n", "a$(id)",
    "a`id`", "a\u2019; whoami; \u2019", "a|b", "../etc",
]
HOSTILE_HOSTS = [
    "", "a b", "a'; id; '", "a$(id)", "a`id`", 'a"b', "a;b", "a|b", "a&b",
    "user@evil", "a/../..;x", "a?x=1", "a#x", "-a", "a:999999", "a\\b",
]
HOSTILE_ROOT_PATHS = ["/a b", "/a'; id; '", "/a$(id)", "/a;b", "/%27", "/a\nb"]


def _client(**kwargs):
    options = {"public_key": PUBLIC_KEY, "api_token": "s3cret", **kwargs}
    root_path = options.pop("root_path", "")
    base_url = options.pop("base_url", BASE_URL)
    config = options.pop("config")
    return TestClient(
        create_api(config, **options), root_path=root_path, base_url=base_url
    )


@pytest.fixture
def scripts_client(config):
    return _client(config=config)


def test_list_scripts(scripts_client):
    resp = scripts_client.get("/scripts")

    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    listed = {entry["name"]: entry for entry in resp.json()}
    assert sorted(listed) == ["ubuntu.sh", "windows.ps1"]
    assert listed["ubuntu.sh"]["platform"] == "ubuntu"
    assert listed["ubuntu.sh"]["url"] == f"{BASE_URL}/scripts/ubuntu.sh"
    assert listed["ubuntu.sh"]["command"] == (
        f"curl -fsSL '{BASE_URL}/scripts/ubuntu.sh' | sudo bash"
    )
    assert listed["windows.ps1"]["command"] == (
        f"irm '{BASE_URL}/scripts/windows.ps1' | iex"
    )


def test_list_scripts_carries_user(scripts_client):
    listed = scripts_client.get("/scripts", params={"user": "power"}).json()

    assert all(entry["url"].endswith("?user=power") for entry in listed)


@pytest.mark.parametrize("name", NAMES)
def test_get_script_headers_and_values(scripts_client, name):
    # No Authorization header although a token is configured.
    resp = scripts_client.get(f"/scripts/{name}")

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "text/plain; charset=utf-8"
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["content-disposition"] == f'inline; filename="{name}"'
    assert f"'{PUBLIC_KEY}'" in resp.text
    assert f"'{BASE_URL}'" in resp.text
    assert "'circadiand'" in resp.text
    assert not scripts.TEMPLATE_PLACEHOLDER.search(resp.text)
    # Windows PowerShell 5.1 reads a saved file without a BOM as ANSI.
    assert resp.text.isascii()
    assert "\r" not in resp.text


def test_values_derived_from_the_methods(scripts_client):
    windows = scripts_client.get("/scripts/windows.ps1").text
    ubuntu = scripts_client.get("/scripts/ubuntu.sh").text

    assert f"$SleepCommandPath = '{SLEEP_COMMAND_PATH}'" in windows
    assert "local sudo_command='/usr/sbin/shutdown -h now'" in ubuntu


@pytest.mark.parametrize("path", ["/scripts", "/scripts/ubuntu.sh", "/scripts/windows.ps1"])
def test_no_public_key_404(config, path):
    client = _client(config=config, public_key=None)

    assert client.get(path).status_code == 404


@pytest.mark.parametrize(
    "name", ["nope.sh", "UBUNTU.SH", "..%2Fapi.py", "%2e%2e", "config.sample.yaml"]
)
def test_unknown_script_404(scripts_client, name):
    assert scripts_client.get(f"/scripts/{name}").status_code == 404


@pytest.mark.parametrize("name", NAMES)
def test_url_behind_proxy_with_root_path(config, name):
    client = _client(
        config=config, base_url="https://proxy.example:8443", root_path="/power"
    )

    resp = client.get(f"/scripts/{name}")

    assert resp.status_code == 200
    assert "'https://proxy.example:8443/power'" in resp.text
    assert "https://proxy.example:8443/power/scripts/" in resp.text


@pytest.mark.parametrize("name", NAMES)
def test_url_override(config, name):
    client = _client(config=config, external_url="https://circadiand.example/base/")

    resp = client.get(f"/scripts/{name}", headers={"Host": "a'; id; '"})

    assert resp.status_code == 200
    assert "'https://circadiand.example/base'" in resp.text
    assert "id;" not in resp.text


def test_invalid_override_400(config):
    client = _client(config=config, external_url="ftp://nope")

    assert client.get("/scripts/ubuntu.sh").status_code == 400


@pytest.mark.parametrize("name", NAMES)
def test_custom_user(scripts_client, name):
    resp = scripts_client.get(f"/scripts/{name}", params={"user": "power_1"})

    assert resp.status_code == 200
    assert "'power_1'" in resp.text
    assert f"/scripts/{name}?user=power_1" in resp.text


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("user", HOSTILE_USERS)
def test_hostile_user_400(scripts_client, name, user):
    resp = scripts_client.get(f"/scripts/{name}", params={"user": user})

    assert resp.status_code == 400


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("host", HOSTILE_HOSTS)
def test_hostile_host_header_400(scripts_client, name, host):
    resp = scripts_client.get(f"/scripts/{name}", headers={"Host": host})

    assert resp.status_code == 400


@pytest.mark.parametrize("root_path", HOSTILE_ROOT_PATHS)
def test_hostile_root_path_rejected(root_path):
    with pytest.raises(scripts.InvalidScriptValue):
        scripts.validate_url(f"{BASE_URL}{root_path}")


@pytest.mark.parametrize(
    "key",
    [
        "not a key",
        "ssh-ed25519 AAAA'; id; '",
        "ssh-ed25519 AAAA\nssh-ed25519 BBBB",
        'command="id" ssh-ed25519 AAAA',
    ],
)
def test_bad_public_key_400(config, key):
    client = _client(config=config, public_key=key)

    assert client.get("/scripts/ubuntu.sh").status_code == 400


def test_public_key_comment_is_dropped():
    assert scripts.clean_public_key(f"{KEY_BODY} $(id) 'x'") == PUBLIC_KEY


def test_quoting():
    assert scripts.quote_shell("a'b") == "'a'\\''b'"
    assert scripts.quote_powershell("a'b\u2019c") == "'a''b\u2019\u2019c'"


@pytest.mark.parametrize("name", NAMES)
def test_template_is_package_data(name):
    template = resources.files("circadiand").joinpath(scripts.TEMPLATE_DIR, name)

    assert template.is_file()
    assert f"{scripts.TEMPLATE_DIR}/{name}" in (REPO_ROOT / "setup.cfg").read_text()


def test_rendered_ubuntu_script_parses(scripts_client, tmp_path):
    path = tmp_path / "ubuntu.sh"
    path.write_text(scripts_client.get("/scripts/ubuntu.sh").text)

    subprocess.run(["bash", "-n", str(path)], check=True)
    if shutil.which("shellcheck"):
        subprocess.run(["shellcheck", str(path)], check=True)


def test_host_route_still_resolves(scripts_client):
    assert scripts_client.get("/nas").status_code == 404
    assert scripts_client.post("/nas/up").status_code == 401
