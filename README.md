<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-white.svg">
    <img src="assets/logo-black.svg" alt="circadiand" width="160">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/ste-haus/circadiand/actions/workflows/build-image.yml"><img src="https://github.com/ste-haus/circadiand/actions/workflows/build-image.yml/badge.svg" alt="status-badge"></a>
  <a href="https://github.com/ste-haus/circadiand/pkgs/container/circadiand"><img src="https://img.shields.io/badge/dynamic/regex?url=https%3A%2F%2Fraw.githubusercontent.com%2Fste-haus%2Fcircadiand%2Fmain%2FVERSION&search=%5Cd%2B%5C.%5Cd%2B%5C.%5Cd%2B&label=image&color=blue&logo=docker&logoColor=white" alt="image-badge"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/ste-haus/circadiand" alt="license-badge"></a>
</p>

# circadiand

A small REST service for powering hosts **on** (Wake-on-LAN, IPMI, macOS full wake) and **off** (SSH, macOS sleep, Windows sleep). Power methods are generic and extensible — adding a new one is a single file under `circadiand/methods/`.

## Web UI

![The web UI, with a card for each host, arranged in groups](assets/web-ui.png)

The root (`/`) serves a page with a card for every host: whether it's on or off, for how long, its name, its IP address, and a bar with a segment for each of the last 24 hours (bright if it was on, dimmer if it was on for part of the hour, faint if it was off, missing if there's no data). It refreshes every 5 seconds while it's visible, and the search field filters by name, IP or group. If the config has [groups](#groups), each one gets its own heading.

- **Tap a card** to bring up a host that's off. Any other tap opens the host's power dialog, which has buttons to bring it up and down. It also shows when the host last changed, the share of the last 24 hours it was on, the methods used to bring it up and down, and why its state isn't known, if so. A button is dimmed if the host is already in that state, though it still works, and grey if the host has no way to do it. A lock on the card means that the host has no way to be brought out of its current state.
- **Hold a card** on a touch screen, right-click it, or press Shift+F10 to open the dialog for any host, including one that's off.

While circadiand brings a host up or down, its card shows "turning on…" or "turning off…" until a health check sees the change, for up to two minutes. If the request fails, a red message says so and the card is outlined in red. If the host hasn't changed by then, or circadiand stops answering, they're amber, since the host may still get there. Messages and outlines stay until you dismiss the message, try again, or the host changes, except that the message about a host that hasn't changed goes away after 5 seconds and leaves the outline. A host without a health check can't show whether it changed, so its message goes away after a few seconds.

**Install**, next to the link to the API docs, lists the [host setup scripts](#host-setup-scripts). Pick one to copy its one-line install command, ready to paste into a terminal on the host. The menu is hidden if circadiand has no SSH public key, since the scripts need one.

The theme is dark unless you switch it, and the choice is kept in a cookie.

If `CIRCADIAND_API_TOKEN` is set, the page asks for it before showing any hosts. The key is kept for the browser session, or in `localStorage` if you tick **Remember**. A remembered key is encrypted, with an encryption key that the browser won't export. That stops someone who browses or copies `localStorage`, **but it isn't real security**: anyone with full use of the browser profile can still use the key. Browsers only allow the encryption over HTTPS or on `localhost`, so elsewhere the key can't be remembered.

The page only hides hosts from people using it. `GET /list` still answers without the key, minus the IP addresses, and so does `GET /groups`.

## Endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | `/` | The [web UI](#web-ui). |
| GET | `/auth` | Say whether an API key is required, and whether the one sent (if any) is valid. |
| GET | `/groups` | List the [host groups](#groups) and the hosts in each. Both are in the order they're configured. |
| GET | `/list` | List configured hosts, their groups, IP addresses, methods/actions, resolved power methods, and latest health status. Hosts are in alphabetical order, ignoring case. |
| GET | `/public-key` | Return the circadiand SSH public key as plaintext. |
| GET | `/scripts` | List the [host setup scripts](#host-setup-scripts) and their install commands. |
| GET | `/scripts/{name}` | Download a setup script. |
| GET | `/{host}` | Return the host's latest liveliness status (see [Health checks](#health-checks)). |
| POST | `/{host}/{action}?method={method}` | Power a host `up` or `down`. |

`action` is `up` or `down`. The `method` query param is optional; when omitted it resolves in order: explicit `?method=` → host `power.{up,down}` → global `defaults.power.{up,down}`. If nothing resolves, or the host has the action [turned off](#turning-an-action-off), the request is a 400. Examples:

```bash
curl -X POST localhost:8000/nas/up                 # uses nas's power.up method
curl -X POST localhost:8000/nas/up?method=wol      # force a specific method
curl -X POST localhost:8000/workstation/down
```

Interactive API docs are served at `/docs` (Swagger UI) and `/redoc`; the raw schema is at `/openapi.json`. `/favicon.ico` serves the circadiand icon (unauthenticated); both docs pages use it. `/apple-touch-icon.png` is the version for phones' home screens. Both are shipped as package data from `circadiand/static/`. Swagger operations and tags are sorted alphabetically (`swagger_ui_parameters` in `create_api`) — keep new routes findable by leaning on that rather than declaration order.

## Host setup scripts

circadiand serves a script that prepares a host to be powered down, with the service's URL and SSH public key already filled in. Run it on the host:

```bash
# Ubuntu
curl -fsSL https://circadiand.example/scripts/ubuntu.sh | sudo bash
```

```powershell
# Windows 10/11, from an administrator PowerShell
irm https://circadiand.example/scripts/windows.ps1 | iex
```

To run a saved copy on Windows, use `powershell -ExecutionPolicy Bypass -File .\windows.ps1`. Both scripts are safe to rerun, and finish by printing an example config entry for the host.

- **`ubuntu.sh`** installs `openssh-server`, creates the account with password login locked, adds the key, and allows it to run `sudo shutdown -h now` and nothing else.
- **`windows.ps1`** installs OpenSSH Server, creates a standard (non-administrator) account that can only log in over SSH with the key, hides the account it creates from the sign-in screen (an existing account is left as it is), and installs `C:\Windows\circadiand-sleep.cmd`, which the [`windows`](#windows) method runs. It does not change the network profile or power settings. It requires S3 sleep, so it stops on machines that only have Modern Standby.

The account defaults to `circadiand`; add `?user=<name>` to use another (1-20 characters of `a-z`, `0-9`, `_`, `-`, starting with a letter).

The URL in a script comes from the request. If that isn't the address hosts should use, for example behind a proxy that rewrites `Host`, set `CIRCADIAND_URL`.

These endpoints are unauthenticated, even when `CIRCADIAND_API_TOKEN` is set. **The scripts run as root or Administrator, so fetch them over HTTPS**: over plain HTTP, anyone able to intercept the request can replace the script.

## Methods

Most methods talk to the machine's primary address, so it's set once as the host-level `host` (see [Configuration](#configuration)) and inherited; a method only needs its own `host` to point somewhere else. `ipmi` is exactly that case: it targets the BMC, which has its own management NIC and IP separate from the OS, so it carries its own `host`.

| Type | Action | Driver | Config |
|------|--------|--------|--------|
| `wol` | up | [`wakeonlan`](https://pypi.org/project/wakeonlan/) | `mac` (`broadcast`, `port`, `count` optional) |
| `ipmi` | up | [`pyghmi`](https://pypi.org/project/pyghmi/) | `host` (the BMC), `username`, `password` |
| `ssh` | down | [`paramiko`](https://pypi.org/project/paramiko/) | inherits `host` (`username`, `port`, `key_path`, `shutdown_command` optional) |
| `macos` | up, down | `wakeonlan` + `icmplib` + `paramiko` | `mac`, inherits `host` (`broadcast`, `port`, `count`, `retry_interval`, `wake_timeout`, `username`, `ssh_port`, `key_path`, `wake_command`, `sleep_command` optional) |
| `windows` | down (sleep) | [`paramiko`](https://pypi.org/project/paramiko/) | inherits `host` (`username`, `port`, `key_path`, `sleep_command` optional) |
| `ping` | check | [`icmplib`](https://pypi.org/project/icmplib/) | inherits `host` (`count`, `timeout`, `privileged` optional) |

> IPMI power-off is implemented but disabled (`SUPPORTS_OFF = False`) until needed.

The `ping` method only probes liveliness — it can't power a host up or down. It's meant to be named by a host's `health` config (see [Health checks](#health-checks)). ICMP uses raw sockets, so the process needs root or `CAP_NET_RAW`; the Docker image runs as root, so it works out of the box.

### Windows

The `windows` method puts a machine to sleep, and never shuts it down, so Wake-on-LAN can bring it back. It runs the command installed by [`windows.ps1`](#host-setup-scripts), which hands the sleep to a scheduled task and returns before the machine goes down. Pair it with `wol` for `up`.

### macOS

A magic packet usually brings a sleeping Mac only into a network-only background wake: it answers on the network, but the display stays dark and the session doesn't resume. The `macos` method finishes the job:

- **up**: sends a burst of `count` magic packets (default 3), then pings the Mac. It repeats every `retry_interval` seconds (default 1) until the Mac answers or `wake_timeout` (default 20s) runs out, and the request fails if it never does. Once the Mac answers, it runs `wake_command` over SSH, which by default schedules a `pmset` wake two seconds out and brings the Mac fully awake.
- **down**: runs `sleep_command` over SSH (default `pmset sleepnow`). It sleeps rather than shuts down because a Mac generally can't be woken by WOL from a full shutdown.

A worst-case `up` takes `wake_timeout` plus the SSH connect and command timeouts (about 45s with the defaults), so give callers a request timeout of at least 60s.

Each Mac needs:

- a wired connection (Ethernet or a dock), with `mac` set to that NIC's address. Wi-Fi wake is unreliable.
- Wake for network access turned on: `sudo pmset -c womp 1`
- the circadiand public key in the SSH user's `authorized_keys` (see [Identity](#identity)), and Remote Login enabled
- passwordless sudo for `pmset`, for the default `wake_command`:

```
# /etc/sudoers.d/circadiand
circadiand ALL=(root) NOPASSWD: /usr/bin/pmset
```

## Identity

circadiand acts as a single dedicated `circadiand` SSH identity. The private key is used by the `ssh` and `macos` methods to connect; the public key is served at `GET /public-key`. The keypair is resolved at startup with this priority:

1. **env** — `CIRCADIAND_SSH_KEY` (private) plus `CIRCADIAND_SSH_PUBLIC_KEY` (defaults to `${CIRCADIAND_SSH_KEY}.pub`). Both files must exist, or startup fails — pointing the env at a missing file never triggers generation.
2. **config** — an `identity` section in the config file naming `private_key` / `public_key` paths (see [`circadiand/config.sample.yaml`](circadiand/config.sample.yaml)).
3. **default** — `circadiand` and `circadiand.pub` in the same directory as the config file.

For cases 2 and 3, the files are used if present and a fresh ed25519 keypair is generated (private `0600`) if absent. So a bare deployment with a writable config directory bootstraps its own identity on first run; set the env vars, an `identity` section, or drop a keypair in place to supply your own.

To provision a target host, fetch the public key and append it to the host's `authorized_keys`:

```bash
curl -s http://circadiand:8000/public-key >> ~/.ssh/authorized_keys
```

`/public-key` is intentionally unauthenticated even when `CIRCADIAND_API_TOKEN` is set — a public key is meant to be distributed, and hosts typically fetch it while being provisioned. Host-key checking uses `AutoAddPolicy` (trusted-network assumption).

## Configuration

A YAML file injected into the container. If no file exists at `CIRCADIAND_CONFIG` on startup, circadiand writes a demo config (based on the bundled sample) to that path and loads it — so a fresh deployment comes up with an editable example rather than an error. See [`circadiand/config.sample.yaml`](circadiand/config.sample.yaml):

```yaml
defaults:
  power:                       # global fallback method per action
    up: wol                    # the default if this is left out
    down: none                 # likewise; none means no method
hosts:
  nas:
    host: "192.168.1.10"       # the machine's address, shared by ssh/ping/...
    power:                     # per-host method per action (overrides defaults)
      up: ipmi
      down: ssh
    methods:
      - type: wol
        mac: "aa:bb:cc:dd:ee:ff"
      - type: ipmi
        host: "192.168.1.50"   # the BMC — a separate IP from host above
        username: "ADMIN"
        password: "changeme"
      - type: ssh              # no host -> inherits 192.168.1.10
        username: "circadiand"
```

Each host declares its address once as the top-level `host`; `ssh`, `ping`, and any other address-targeting method inherit it (set a method's own `host` only to override). `ipmi` is the exception — it targets the BMC's separate management IP, so it always carries its own `host`.

Invalid config (unknown method type, duplicate type on a host, a `power` entry naming a method the host doesn't define, a shared-host method with no `host` to use, a group naming an unknown host, a host in more than one group, etc.) fails fast at startup.

### Turning an action off

Use `none` in place of a method in `power`. It takes no settings and doesn't need an entry under `methods`:

```yaml
hosts:
  nas:
    power:
      up: ipmi
      down: none
```

On a host, this refuses every request for the action, including one that names a method with `?method=`. In `defaults.power`, it only means that there's no fallback: hosts can still set their own method, and requests can still name one. If `defaults.power` leaves an action out, `up` is `wol` and `down` is `none`.

### Groups

Related hosts can be grouped together in the web UI with a top-level `groups` section:

```yaml
groups:
  Servers: [nas, backup]
  Computers: [workstation, laptop]
```

Groups, and the hosts in each, are shown in the order they're written. Hosts that aren't in a group go last, in alphabetical order, under "Hosts". Without any groups, all hosts are shown together in alphabetical order, with no heading. A host can't be in more than one group, and a group can't be called "Hosts".

## Environment

| Variable | Default | Purpose |
|----------|---------|---------|
| `CIRCADIAND_CONFIG` | `/config/config.yaml` | Path to the config file. |
| `CIRCADIAND_HOST` | `0.0.0.0` | Bind host. |
| `CIRCADIAND_PORT` | `8000` | Bind port. |
| `CIRCADIAND_SSH_KEY` | — | Private key path override for the `circadiand` identity. If set, the file must exist. |
| `CIRCADIAND_SSH_PUBLIC_KEY` | `${CIRCADIAND_SSH_KEY}.pub` | Public key path override (only used when `CIRCADIAND_SSH_KEY` is set). |
| `CIRCADIAND_API_TOKEN` | — | If set, require `Authorization: Bearer <token>`. If unset, endpoints are open. |
| `CIRCADIAND_URL` | from the request | Base URL written into the [host setup scripts](#host-setup-scripts). |
| `CIRCADIAND_RELOAD_INTERVAL` | `120` | Seconds between config-file change checks for live reload. Set to `0` to disable. |

## Live reload

The config file is watched for changes (mtime polling every `CIRCADIAND_RELOAD_INTERVAL` seconds, default 120; set to `0` to disable). On change, the host/method/power/health/group config is re-parsed and swapped in atomically with no restart and no dropped requests. A malformed edit is logged and the previous config is kept, so a bad file never takes the service down. The SSH identity is resolved once at startup and is **not** affected by reloads.

## Health checks

A host can be monitored for liveliness by adding a `health` block. Set it on a host to monitor that host, or top-level to monitor every host that defines the named method. The value is either a bare method type (`health: ping`, default interval) or a mapping with a custom `interval` in seconds (default **10**). `type` names one of the host's configured methods that supports checking (currently `ping`). A host's own `health` takes precedence over the top-level one.

```yaml
health: ping             # shorthand: monitor every host with a ping method, every 10s
hosts:
  nas:
    host: "192.168.1.10"
    health:              # mapping form for a non-default interval
      type: ping
      interval: 5        # every 5s instead of the top-level 10
    methods:
      - type: ping       # inherits host: 192.168.1.10
      # ... power methods ...
```

A background monitor runs one worker thread per monitored host, probing on the host's interval and recording the latest result. Workers are reconciled on live reload — adding, removing, or retiming a `health` block takes effect without a restart. If a global `health` default names a method a particular host doesn't define (or can't check), that host is skipped with a warning rather than failing startup; a per-host `health` naming a missing/incapable method **does** fail fast at load.

`GET /{host}` returns the latest status plus a rolling `samples` history — the recent probes, oldest first, bounded to the **last hour or 100 samples**, whichever is smaller (100 covers a full hour at intervals ≥ 36s; faster intervals are capped by count). It's kept in memory only, so it resets on restart.

```bash
curl -s -w '\n%{http_code}\n' localhost:8000/nas
# {
#   "hostname":"nas","state":"alive","method":"ping","interval":5,
#   "checked_at":"2026-07-01T12:00:10+00:00","detail":null,
#   "samples":[
#     {"state":"dead","checked_at":"2026-07-01T12:00:05+00:00","detail":"nas is not responding to ping"},
#     {"state":"alive","checked_at":"2026-07-01T12:00:10+00:00","detail":null}
#   ]
# }
```

| State | HTTP | Meaning |
|-------|------|---------|
| `alive` | 200 | The last probe reached the host. |
| `dead` | 503 | The last probe ran and the host was unreachable (`detail` carries the message). |
| `unknown` | 503 | The probe itself couldn't run (e.g. name resolution / permission error) or hasn't run yet. |

`GET /list` includes the same status for every host under `health`, without `hostname` or `samples`. It reports the monitor's cached result and never probes, and it returns 200 whatever state the hosts are in. `health` is `null` for a host with no health check, and for a monitored host until its first probe finishes.

`since` is when the current state began. An interruption of one or two probes doesn't reset it, so a lost ping doesn't look like a reboot. `uptime` is the share of the last 24 hours that the host was alive, overall and for each hour (oldest first), leaving out time when its state wasn't known. Both come from the host's changes of state, saved in `state.json` next to the config file so that they survive restarts; a host found in the same state after a restart is taken to have stayed in it. If that directory is read-only, they start over with each restart.

`ip` is looked up in the background when the host's address is a name. It is `null` when it isn't known, and when `CIRCADIAND_API_TOKEN` is set and the request didn't send it.

```bash
curl -s localhost:8000/list
# {
#   "nas":{
#     "group":"Servers",
#     "ip":"192.168.1.10",
#     "methods":[{"type":"wol","actions":["up"]},{"type":"ssh","actions":["down"]},{"type":"ping","actions":[]}],
#     "power":{"up":"wol","down":"ssh"},
#     "health":{
#       "state":"alive","method":"ping","interval":5,
#       "checked_at":"2026-07-01T12:00:10+00:00",
#       "since":"2026-06-19T08:30:00+00:00",
#       "uptime":{"ratio":1.0,"hours":[1.0,1.0,...]},"detail":null
#     }
#   },
#   "workstation":{
#     "group":null,
#     "ip":"192.168.1.20",
#     "methods":[{"type":"wol","actions":["up"]}],
#     "power":{"up":"wol"},
#     "health":null
#   }
# }
```

A known host with **no** health configured returns `404`, as does an unknown host. Like `/list` and `/public-key`, `GET /{host}` is unauthenticated even when `CIRCADIAND_API_TOKEN` is set.

## Networking

**circadiand must run with host networking.** The `wol` method sends Wake-on-LAN magic packets to the LAN broadcast address (`255.255.255.255` or the subnet broadcast). Docker's default bridge network NATs egress and does not forward broadcast frames onto the physical LAN, so a magic packet sent from a bridged container never reaches the target NIC. Host networking puts the container directly on the host's L2 segment, where the broadcast propagates. IPMI and SSH are unicast and work fine under bridge networking — but since `wol` is the typical "power on" path, host networking is effectively required for the service to do its primary job.

- **Docker**: `--network host` (Compose: `network_mode: host`). With host networking, port publishing (`-p`/`ports:`) is ignored — the service is reachable directly on the host at `CIRCADIAND_PORT` (default `8000`). Note that Docker Desktop on macOS/Windows runs containers in a VM, so host networking attaches to the VM's network, not the physical LAN; deploy on Linux for WOL to reach real hardware.
- **Kubernetes**: set `hostNetwork: true` on the pod spec (and typically `dnsPolicy: ClusterFirstWithHostNet`). The pod then binds `CIRCADIAND_PORT` on the node and shares the node's broadcast domain.

```yaml
# Kubernetes pod spec excerpt
spec:
  hostNetwork: true
  dnsPolicy: ClusterFirstWithHostNet
  containers:
    - name: circadiand
      image: ghcr.io/ste-haus/circadiand:latest
```

## Logging

Every externally initiated call to a host route logs one `key=value` line naming the host, alongside uvicorn's own access log:

```
INFO:circadiand:status host=nas state=dead method=ping interval=10 checked_at=2026-07-01T00:00:00+00:00 detail="nas is not responding to ping"
INFO:circadiand:power host=nas action=up method=wol method_source=default status=ok detail="sent 3 Wake-on-LAN magic packet(s) to aa:bb:cc:dd:ee:ff"
WARNING:circadiand:power host=nas action=down method=ssh method_source=query status=error detail=timeout
WARNING:circadiand:rejected host=ghost request="POST /ghost/up" status=404 detail="unknown host 'ghost'"
```

`method_source` is `query` when the caller chose the method and `default` when it came from the host or global power default. The background health monitor never logs its probes.

When running behind a reverse proxy, set uvicorn's `FORWARDED_ALLOW_IPS` to the proxy's address (or CIDR) so the access log records the real client from `X-Forwarded-For` instead of the proxy.

## Running

Common tasks are in the [`Makefile`](Makefile) (`make help` to list them).

Locally:

```bash
make install
make run                      # writes ./config.yaml from the sample on first run; override with CONFIG=...
```

Docker:

```bash
make docker-build             # builds ghcr.io/ste-haus/circadiand:{version,latest}
mkdir -p config
docker run --rm --network host \
  -v "$PWD/config:/config" \
  ghcr.io/ste-haus/circadiand:latest
```

Host networking is required for Wake-on-LAN (see [Networking](#networking)); with `--network host`, port publishing is dropped and the service listens directly on `CIRCADIAND_PORT` (default `8000`).

`/config` holds `config.yaml` and the SSH identity. On first start, with a writable mount and an empty `/config`, circadiand writes a demo `config.yaml` from the sample and generates an SSH keypair into `/config/circadiand[.pub]` (see [Identity](#identity)).

The image is published to `ghcr.io/ste-haus/circadiand` by the GitHub Actions workflow on every push to `main` (after tests pass), tagged with the `VERSION` file contents and `latest`.

## Tests

```bash
make install
make test
```

All tests mock the WOL/IPMI/SSH drivers — no real network or host I/O.
