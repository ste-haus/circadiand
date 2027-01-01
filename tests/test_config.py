"""Config parsing, default resolution, and fail-fast validation."""

import pytest

from circadiand.config import ensure_config, load_config, sample_config_text
from circadiand.errors import (
    ActionDisabled,
    ConfigError,
    HostNotFound,
    MethodNotFound,
    NoDefaultMethod,
)
from circadiand.methods.base import ACTION_DOWN, ACTION_UP


def write(tmp_path, text: str):
    path = tmp_path / "config.yaml"
    path.write_text(text)
    return path


VALID = """
defaults:
  power:
    up: wol
    down: ssh
hosts:
  nas:
    host: "10.0.0.10"
    power:
      up: ipmi
      down: ssh
    methods:
      - type: wol
        mac: "aa:bb:cc:dd:ee:ff"
      - type: ipmi
        host: "10.0.0.5"
        username: admin
        password: secret
      - type: ssh
        key_path: /keys/id
  workstation:
    host: "10.0.0.20"
    methods:
      - type: wol
        mac: "11:22:33:44:55:66"
      - type: ssh
        key_path: /keys/id
"""


def test_loads_hosts_and_methods(tmp_path):
    config = load_config(write(tmp_path, VALID))
    assert set(config.hosts) == {"nas", "workstation"}
    assert set(config.hosts["nas"].methods) == {"wol", "ipmi", "ssh"}
    assert config.power == {ACTION_UP: "wol", ACTION_DOWN: "ssh"}
    assert config.hosts["nas"].power == {ACTION_UP: "ipmi", ACTION_DOWN: "ssh"}


def test_shared_host_inherited_by_ssh(tmp_path):
    config = load_config(write(tmp_path, VALID))
    # ssh has no host of its own -> inherits the host-level address.
    assert config.hosts["nas"].methods["ssh"].host == "10.0.0.10"
    assert config.hosts["workstation"].methods["ssh"].host == "10.0.0.20"


def test_ipmi_keeps_its_own_host(tmp_path):
    config = load_config(write(tmp_path, VALID))
    # ipmi targets the BMC, not the shared host address.
    assert config.hosts["nas"].methods["ipmi"].host == "10.0.0.5"


def test_shared_host_missing_fails(tmp_path):
    text = """
hosts:
  box:
    methods:
      - type: ssh
        key_path: /keys/id
"""
    with pytest.raises(ConfigError, match="needs a 'host'"):
        load_config(write(tmp_path, text))


def test_resolution_explicit(tmp_path):
    config = load_config(write(tmp_path, VALID))
    method = config.resolve("nas", ACTION_UP, "wol")
    assert method.TYPE == "wol"


def test_resolution_host_default(tmp_path):
    config = load_config(write(tmp_path, VALID))
    method = config.resolve("nas", ACTION_UP)  # host default up = ipmi
    assert method.TYPE == "ipmi"


def test_resolution_global_default(tmp_path):
    config = load_config(write(tmp_path, VALID))
    method = config.resolve("workstation", ACTION_UP)  # global default up = wol
    assert method.TYPE == "wol"


def test_resolution_unresolved_raises(tmp_path):
    text = """
hosts:
  box:
    methods:
      - type: wol
        mac: "aa:aa:aa:aa:aa:aa"
"""
    config = load_config(write(tmp_path, text))
    with pytest.raises(NoDefaultMethod):
        config.resolve("box", ACTION_DOWN)  # no down default anywhere


def test_resolution_unknown_host(tmp_path):
    config = load_config(write(tmp_path, VALID))
    with pytest.raises(HostNotFound):
        config.resolve("nope", ACTION_UP)


def test_resolution_method_not_on_host(tmp_path):
    config = load_config(write(tmp_path, VALID))
    with pytest.raises(MethodNotFound):
        config.resolve("workstation", ACTION_UP, "ipmi")


def test_unknown_method_type_fails(tmp_path):
    text = """
hosts:
  box:
    methods:
      - type: telepathy
"""
    with pytest.raises(ConfigError, match="unknown method type"):
        load_config(write(tmp_path, text))


def test_duplicate_method_type_fails(tmp_path):
    text = """
hosts:
  box:
    methods:
      - type: wol
        mac: "aa:aa:aa:aa:aa:aa"
      - type: wol
        mac: "bb:bb:bb:bb:bb:bb"
"""
    with pytest.raises(ConfigError, match="more than once"):
        load_config(write(tmp_path, text))


def test_host_power_references_missing_method_fails(tmp_path):
    text = """
hosts:
  box:
    power:
      up: ipmi
    methods:
      - type: wol
        mac: "aa:aa:aa:aa:aa:aa"
"""
    with pytest.raises(ConfigError, match="not defined on the host"):
        load_config(write(tmp_path, text))


def test_missing_required_method_key_fails(tmp_path):
    text = """
hosts:
  box:
    methods:
      - type: wol
"""
    with pytest.raises(ConfigError, match="missing required key 'mac'"):
        load_config(write(tmp_path, text))


def test_unknown_power_action_fails(tmp_path):
    text = """
defaults:
  power:
    sideways: wol
hosts:
  box:
    methods:
      - type: wol
        mac: "aa:aa:aa:aa:aa:aa"
"""
    with pytest.raises(ConfigError, match="unknown action"):
        load_config(write(tmp_path, text))


def test_global_power_unknown_type_fails(tmp_path):
    text = """
defaults:
  power:
    up: telepathy
hosts:
  box:
    methods:
      - type: wol
        mac: "aa:aa:aa:aa:aa:aa"
"""
    with pytest.raises(ConfigError, match="unknown method type"):
        load_config(write(tmp_path, text))


def test_identity_section_parsed(tmp_path):
    text = """
identity:
  private_key: /keys/circadiand
  public_key: /keys/circadiand.pub
hosts:
  box:
    methods:
      - type: wol
        mac: "aa:aa:aa:aa:aa:aa"
"""
    config = load_config(write(tmp_path, text))
    assert config.identity.private_key == "/keys/circadiand"
    assert config.identity.public_key == "/keys/circadiand.pub"


def test_identity_defaults_to_empty(tmp_path):
    config = load_config(write(tmp_path, VALID))
    assert config.identity.private_key is None
    assert config.identity.public_key is None


def test_identity_must_be_mapping(tmp_path):
    text = """
identity: "/keys/circadiand"
hosts:
  box:
    methods:
      - type: wol
        mac: "aa:aa:aa:aa:aa:aa"
"""
    with pytest.raises(ConfigError, match="'identity' must be a mapping"):
        load_config(write(tmp_path, text))


def test_identity_path_must_be_string(tmp_path):
    text = """
identity:
  private_key: 42
hosts:
  box:
    methods:
      - type: wol
        mac: "aa:aa:aa:aa:aa:aa"
"""
    with pytest.raises(ConfigError, match="must be a string path"):
        load_config(write(tmp_path, text))


def test_no_hosts_fails(tmp_path):
    with pytest.raises(ConfigError, match="hosts"):
        load_config(write(tmp_path, "defaults: {}\n"))


def test_missing_file_fails(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "does-not-exist.yaml")


def test_ensure_config_creates_demo_when_missing(tmp_path):
    target = tmp_path / "sub" / "config.yaml"  # parent dir doesn't exist yet
    created = ensure_config(target)
    assert created is True
    assert target.is_file()
    assert target.read_text() == sample_config_text()
    # the generated demo must be a valid, loadable config
    config = load_config(target)
    assert "nas" in config.hosts


def test_ensure_config_does_not_overwrite_existing(tmp_path):
    target = tmp_path / "config.yaml"
    target.write_text("hosts:\n  keep:\n    methods:\n      - {type: wol, mac: a}\n")
    created = ensure_config(target)
    assert created is False
    assert "keep" in target.read_text()


def test_malformed_yaml_raises_config_error(tmp_path):
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_config(write(tmp_path, "hosts: [unbalanced\n"))


# --- health ------------------------------------------------------------------

HEALTH_VALID = """
defaults:
  power:
    up: wol
    down: ssh
health: ping
hosts:
  nas:
    host: "10.0.0.10"
    health:
      type: ping
      interval: 5
    methods:
      - type: wol
        mac: "aa:bb:cc:dd:ee:ff"
      - type: ping
  workstation:
    host: "10.0.0.20"
    methods:
      - type: wol
        mac: "11:22:33:44:55:66"
      - type: ping
  vm:
    methods:
      - type: wol
        mac: "22:33:44:55:66:77"
"""


def test_health_string_shorthand(tmp_path):
    # `health: ping` is shorthand for {type: ping, interval: 10}.
    config = load_config(write(tmp_path, HEALTH_VALID))
    assert config.health.type == "ping"
    assert config.health.interval == 10


def test_health_global_default_interval(tmp_path):
    config = load_config(write(tmp_path, HEALTH_VALID))
    assert config.health.type == "ping"
    assert config.health.interval == 10  # default when unspecified


def test_health_per_host_override(tmp_path):
    config = load_config(write(tmp_path, HEALTH_VALID))
    assert config.hosts["nas"].health.interval == 5


def test_resolve_health_per_host(tmp_path):
    config = load_config(write(tmp_path, HEALTH_VALID))
    method, interval = config.resolve_health("nas")
    assert method.TYPE == "ping"
    assert interval == 5


def test_resolve_health_global(tmp_path):
    config = load_config(write(tmp_path, HEALTH_VALID))
    method, interval = config.resolve_health("workstation")  # inherits global ping
    assert method.TYPE == "ping"
    assert interval == 10


def test_resolve_health_global_inapplicable_returns_none(tmp_path):
    # vm has no ping method, so the global health default doesn't apply.
    config = load_config(write(tmp_path, HEALTH_VALID))
    assert config.resolve_health("vm") is None


def test_resolve_health_none_when_unconfigured(tmp_path):
    config = load_config(write(tmp_path, VALID))  # no health anywhere
    assert config.health is None
    assert config.resolve_health("nas") is None


def test_health_global_unknown_type_fails(tmp_path):
    text = """
health:
  type: telepathy
hosts:
  box:
    methods:
      - type: wol
        mac: "aa:aa:aa:aa:aa:aa"
"""
    with pytest.raises(ConfigError, match="unknown method type"):
        load_config(write(tmp_path, text))


def test_health_global_non_check_type_fails(tmp_path):
    text = """
health:
  type: wol
hosts:
  box:
    methods:
      - type: wol
        mac: "aa:aa:aa:aa:aa:aa"
"""
    with pytest.raises(ConfigError, match="does not support"):
        load_config(write(tmp_path, text))


def test_health_host_type_not_on_host_fails(tmp_path):
    text = """
hosts:
  box:
    health:
      type: ping
    methods:
      - type: wol
        mac: "aa:aa:aa:aa:aa:aa"
"""
    with pytest.raises(ConfigError, match="not defined on the host"):
        load_config(write(tmp_path, text))


def test_health_host_non_check_type_fails(tmp_path):
    text = """
hosts:
  box:
    health:
      type: wol
    methods:
      - type: wol
        mac: "aa:aa:aa:aa:aa:aa"
"""
    with pytest.raises(ConfigError, match="does not support"):
        load_config(write(tmp_path, text))


def test_health_bad_interval_fails(tmp_path):
    text = """
hosts:
  box:
    health:
      type: ping
      interval: 0
    methods:
      - type: ping
        host: "10.0.0.5"
"""
    with pytest.raises(ConfigError, match="positive integer"):
        load_config(write(tmp_path, text))


def test_health_missing_type_fails(tmp_path):
    text = """
hosts:
  box:
    health:
      interval: 5
    methods:
      - type: ping
        host: "10.0.0.5"
"""
    with pytest.raises(ConfigError, match="missing a string 'type'"):
        load_config(write(tmp_path, text))


def test_host_address(tmp_path):
    config = load_config(write(tmp_path, VALID))
    assert config.hosts["nas"].address == "10.0.0.10"


def test_host_address_falls_back_to_a_method_on_the_machine(tmp_path):
    text = """
hosts:
  nas:
    methods:
      - type: ipmi
        host: "10.0.0.5"
        username: admin
        password: secret
      - type: ping
        host: "10.0.0.10"
  wol-only:
    methods:
      - type: wol
        mac: "11:22:33:44:55:66"
"""
    config = load_config(write(tmp_path, text))
    assert config.hosts["nas"].address == "10.0.0.10"
    assert config.hosts["wol-only"].address is None


# --- groups ------------------------------------------------------------------

def test_groups_keep_file_order(tmp_path):
    extra = "  laptop: {methods: [{type: wol, mac: '22:22:33:44:55:66'}]}\n"
    groups = "groups:\n  Zoo: [workstation, laptop]\n  Attic: [nas]\n"
    config = load_config(write(tmp_path, VALID + extra + groups))
    assert list(config.groups.items()) == [
        ("Zoo", ["workstation", "laptop"]),
        ("Attic", ["nas"]),
    ]
    assert config.group_of("nas") == "Attic"


@pytest.mark.parametrize("groups", ["", "groups:\n"])
def test_groups_are_optional(tmp_path, groups):
    config = load_config(write(tmp_path, VALID + groups))
    assert config.groups == {}
    assert config.group_of("nas") is None


@pytest.mark.parametrize(
    "groups, message",
    [
        ("[nas]", "'groups' must be a mapping"),
        ("Servers", "'groups' must be a mapping"),
        ("{'': [nas]}", "non-empty string"),
        ("{'  ': [nas]}", "non-empty string"),
        ("{2024: [nas]}", "non-empty string"),
        ("{Hosts: [nas]}", "group name 'Hosts' is reserved"),
        ("{hosts: [nas]}", "group name 'hosts' is reserved"),
        ("{Servers: nas}", "non-empty list"),
        ("{Servers: {nas: workstation}}", "non-empty list"),
        ("{Servers: }", "non-empty list"),
        ("{Servers: []}", "non-empty list"),
        ("{Servers: [ghost]}", "unknown host 'ghost'"),
        ("{Servers: [NAS]}", "unknown host 'NAS'"),
        ("{Servers: [[nas]]}", "unknown host"),
        ("{Servers: [nas, nas]}", "group 'Servers' lists host 'nas' more than once"),
        ("{Servers: [nas], Desk: [nas]}", "host 'nas' is in more than one group: 'Servers' and 'Desk'"),
    ],
)
def test_invalid_groups(tmp_path, groups, message):
    with pytest.raises(ConfigError, match=message):
        load_config(write(tmp_path, f"{VALID}groups: {groups}\n"))


# --- power: none -------------------------------------------------------------

NONE_HOST = """
hosts:
  box:
    host: "10.0.0.30"
    {power}
    methods:
      - type: wol
        mac: "aa:aa:aa:aa:aa:aa"
      - type: ssh
"""


@pytest.mark.parametrize("action, method", [(ACTION_UP, "wol"), (ACTION_DOWN, "ssh")])
@pytest.mark.parametrize("name_method", [False, True])
def test_host_none_disables_action(tmp_path, action, method, name_method):
    defaults = "defaults: {power: {up: wol, down: ssh}}\n"
    text = defaults + NONE_HOST.format(power=f"power: {{{action}: none}}")
    config = load_config(write(tmp_path, text))
    with pytest.raises(ActionDisabled, match=f"'{action}' is disabled for host 'box'"):
        config.resolve("box", action, method if name_method else None)


@pytest.mark.parametrize("defaults", ["", "defaults: {power: {down: none}}\n"])
def test_default_none_is_only_a_fallback(tmp_path, defaults):
    config = load_config(write(tmp_path, defaults + NONE_HOST.format(power="")))
    with pytest.raises(NoDefaultMethod):
        config.resolve("box", ACTION_DOWN)
    assert config.resolve("box", ACTION_DOWN, "ssh").TYPE == "ssh"


def test_host_method_overrides_default_none(tmp_path):
    config = load_config(write(tmp_path, NONE_HOST.format(power="power: {down: ssh}")))
    assert config.resolve("box", ACTION_DOWN).TYPE == "ssh"


@pytest.mark.parametrize(
    "defaults, power",
    [
        ("", {"up": "wol", "down": "none"}),
        ("defaults: {power: {down: ssh}}\n", {"up": "wol", "down": "ssh"}),
        ("defaults: {power: {up: none}}\n", {"up": "none", "down": "none"}),
    ],
)
def test_power_defaults_fill_in_missing_actions(tmp_path, defaults, power):
    assert load_config(write(tmp_path, defaults + NONE_HOST.format(power=""))).power == power


def test_none_cannot_be_requested_by_name(tmp_path):
    config = load_config(write(tmp_path, NONE_HOST.format(power="")))
    with pytest.raises(MethodNotFound):
        config.resolve("box", ACTION_DOWN, "none")
