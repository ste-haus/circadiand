#!/usr/bin/env bash
# Set up this Ubuntu host so circadiand can shut it down over SSH.
# Safe to rerun. Everything runs from main(), called on the last line, so a
# truncated download does nothing.

set -euo pipefail

main() {
    local circadiand_url=@@BASE_URL@@
    local install_command=@@INSTALL_COMMAND@@
    local username=@@USERNAME@@
    local public_key=@@PUBLIC_KEY@@
    local sudo_command=@@SUDO_COMMAND@@

    local min_user_uid=1000
    local sudoers_file="/etc/sudoers.d/circadiand-${username}"

    export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

    if [ "$(id -u)" -ne 0 ]; then
        fail "run this as root, e.g. with sudo"
    fi
    command -v apt-get >/dev/null || fail "apt-get not found; this script is for Ubuntu"

    # Refuse before changing anything.
    if id -u "$username" >/dev/null 2>&1 && [ "$(id -u "$username")" -lt "$min_user_uid" ]; then
        fail "'$username' is a system account; choose another with ?user="
    fi

    install_packages openssh-server sudo
    enable_sshd

    if id -u "$username" >/dev/null 2>&1; then
        echo "User '$username' already exists; leaving its password and groups alone."
    else
        # useradd leaves the password locked, so only the key can log in.
        useradd --create-home --shell /bin/bash "$username"
        echo "Created user '$username' with password login locked."
    fi

    install_key "$username" "$public_key"
    install_sudoers "$username" "$sudo_command" "$sudoers_file"

    if [ ! -x "${sudo_command%% *}" ]; then
        echo "Warning: ${sudo_command%% *} is missing, so shutting down won't work." >&2
    fi

    print_summary "$username" "$sudoers_file" "$circadiand_url" "$install_command"
}

fail() {
    echo "circadiand setup: $*" >&2
    exit 1
}

install_packages() {
    local package missing=()
    for package in "$@"; do
        if ! dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -q 'install ok installed'; then
            missing+=("$package")
        fi
    done
    if [ "${#missing[@]}" -eq 0 ]; then
        return 0
    fi
    echo "Installing: ${missing[*]}"
    # stdin may be this script, so keep apt away from it.
    apt-get update </dev/null
    DEBIAN_FRONTEND=noninteractive apt-get install -y "${missing[@]}" </dev/null
}

enable_sshd() {
    if [ ! -d /run/systemd/system ]; then
        echo "Warning: systemd isn't running; enable and start sshd yourself." >&2
    elif systemctl is-enabled --quiet ssh.socket 2>/dev/null; then
        systemctl enable --now ssh.socket
    else
        systemctl enable --now ssh
    fi
}

install_key() {
    local username=$1 public_key=$2 home
    home=$(getent passwd "$username" | cut -d: -f6)
    [ -d "$home" ] || fail "'$username' has no home directory"

    # Runs as the user, so nothing in their home can redirect a write made as root.
    # The expansions in the quoted script belong to that shell.
    # shellcheck disable=SC2016
    runuser -u "$username" -- sh -c '
        set -eu
        umask 077
        directory="$1/.ssh"
        keys="$directory/authorized_keys"
        mkdir -p "$directory"
        chmod 700 "$directory"
        [ -e "$keys" ] || : >"$keys"
        chmod 600 "$keys"
        wanted_type=${2%% *}
        rest=${2#* }
        wanted_body=${rest%% *}
        if ! awk -v t="$wanted_type" -v b="$wanted_body" \
            "\$1 == t && \$2 == b { found = 1 } END { exit !found }" "$keys"; then
            if [ -s "$keys" ] && [ -n "$(tail -c 1 "$keys")" ]; then
                echo >>"$keys"
            fi
            printf "%s\n" "$2" >>"$keys"
        fi
    ' sh "$home" "$public_key"
}

install_sudoers() {
    local username=$1 sudo_command=$2 destination=$3 candidate
    candidate=$(mktemp)
    printf '%s ALL=(root) NOPASSWD: %s\n' "$username" "$sudo_command" >"$candidate"
    if ! visudo -cf "$candidate" >/dev/null; then
        rm -f "$candidate"
        fail "visudo rejected the sudoers rule; nothing was installed"
    fi
    if ! cmp -s "$candidate" "$destination"; then
        install -m 0440 -o root -g root "$candidate" "$destination"
    fi
    rm -f "$candidate"
}

print_summary() {
    local username=$1 sudoers_file=$2 circadiand_url=$3 install_command=$4
    local interface="" address="" mac="" name

    name=$(uname -n)
    name=${name%%.*}
    if command -v ip >/dev/null; then
        interface=$(ip -4 route show default | awk '{ for (i = 1; i < NF; i++) if ($i == "dev") { print $(i + 1); exit } }') || true
    fi
    if [ -n "$interface" ]; then
        address=$(ip -4 -o addr show dev "$interface" | awk '{ split($4, parts, "/"); print parts[1]; exit }') || true
        mac=$(cat "/sys/class/net/$interface/address" 2>/dev/null) || true
    fi

    cat <<SUMMARY

Done. This host is set up for circadiand at $circadiand_url
  - openssh-server is installed
  - '$username' accepts the circadiand SSH key
  - $sudoers_file allows '$username' to shut down, and nothing else
To run this again: $install_command

Example circadiand config entry:

  ${name}:
    host: "${address:-<address>}"
    power:
      up: wol
      down: ssh
    methods:
      - type: wol
        mac: "${mac:-<mac>}"
      - type: ssh
        username: "$username"
      - type: ping

Wake-on-LAN also has to be enabled in the firmware and on the network adapter.
SUMMARY
}

main "$@"
