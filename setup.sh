#!/usr/bin/env bash
# qmlint installer for Proxmox VE hosts - installs or updates to the latest signed release.
#
#   curl -fsSL https://github.com/ogamingSCV/qmlint/releases/latest/download/setup.sh | bash
# or copy it over and run it:
#   scp setup.sh root@pve:/tmp/ && ssh root@pve bash /tmp/setup.sh
#
# Safe to run again: updates qmlint and keeps the settings. On Proxmox VE the settings are
# cluster-wide (/etc/pve/qmlint/qmlint.conf); a new node only gets asked for its own
# local storages.
set -euo pipefail

REPO="ogamingSCV/qmlint"
BASE="${QMLINT_RELEASE_BASE:-https://github.com/$REPO/releases/latest/download/}"
DEST="${QMLINT_DEST:-/usr/local/sbin/qmlint}"
PVE_CONF="/etc/pve/qmlint/qmlint.conf"
if [[ -n "${QMLINT_CONF:-}" || ! -d /etc/pve/nodes ]]; then
  CONF="${QMLINT_CONF:-/etc/qmlint.conf}"     # explicit file, or a host without /etc/pve
else
  CONF="$PVE_CONF"
fi
COMPLETION="${QMLINT_COMPLETION:-/etc/bash_completion.d/qmlint}"
SIGNER="qmlint-release"
NAMESPACE="qmlint"
RELEASE_KEYS=(
  "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINtWPCDxZH0rBT0I0RttUvN+susQKR07FhXpFDLnvTQ7"
)

if [[ -t 1 ]]; then G=$'\e[32m' Y=$'\e[33m' R=$'\e[31m' B=$'\e[1m' N=$'\e[0m'; else G='' Y='' R='' B='' N=''; fi
info() { echo "${B}==>${N} $*"; }
ok()   { echo "${G}✓${N} $*"; }
warn() { echo "${Y}!${N} $*"; }
die()  { echo "${R}✗ $*${N}" >&2; exit 1; }

FORCE=0
[[ "${1:-}" == "--force" ]] && FORCE=1

if [[ $EUID -ne 0 ]] && ! [[ -w "$(dirname "$DEST")" && -w "$(dirname "$CONF")" ]]; then
  die "Please run as root."
fi
if ! command -v pvesh >/dev/null 2>&1; then
  [[ $FORCE -eq 1 ]] || die "pvesh not found - this is not a Proxmox VE host (use --force to install anyway)."
  warn "pvesh not found - installing anyway (--force)."
fi
for c in python3 ssh-keygen; do
  command -v "$c" >/dev/null 2>&1 || die "$c is missing (apt install ${c/ssh-keygen/openssh-client})."
done

fetch() {
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --retry 2 --connect-timeout 10 -o "$2" "$BASE$1"
  elif command -v wget >/dev/null 2>&1; then
    wget -q -T 10 -O "$2" "$BASE$1"
  else
    die "Neither curl nor wget found."
  fi
}

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

info "Downloading the latest release of $REPO ..."
fetch qmlint "$tmp/qmlint" || die "Download failed (no internet? set https_proxy=http://proxy:port)."
fetch qmlint.sig "$tmp/qmlint.sig" || die "Signature download failed."

info "Verifying signature ..."
for k in "${RELEASE_KEYS[@]}"; do
  echo "$SIGNER namespaces=\"$NAMESPACE\" $k"
done > "$tmp/allowed_signers"
if ! ssh-keygen -Y verify -f "$tmp/allowed_signers" -I "$SIGNER" -n "$NAMESPACE" \
     -s "$tmp/qmlint.sig" < "$tmp/qmlint" >/dev/null 2>&1; then
  die "Signature verification FAILED - not installing."
fi
python3 -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' "$tmp/qmlint" \
  || die "Downloaded file is not valid Python - not installing."
new=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$tmp/qmlint")
ok "Signature valid (qmlint $new)"

old=""
if [[ -x "$DEST" ]]; then
  old=$("$DEST" --version 2>/dev/null | awk '{print $2}') || true
fi
install -d "$(dirname "$DEST")"
install -m 0755 "$tmp/qmlint" "$DEST.new"
mv -f "$DEST.new" "$DEST"
if [[ -n "$old" && "$old" != "$new" ]]; then
  ok "Updated $DEST: $old -> $new"
else
  ok "Installed $DEST ($new)"
fi

if [[ "$CONF" == "$PVE_CONF" ]]; then
  # cluster-wide settings: qmlint asks only what is missing (a new node's local storages)
  # and offers to move an old /etc/qmlint.conf of this node into the cluster config
  if [[ -z "${QMLINT_NO_ONBOARDING:-}" ]] && { : </dev/tty; } 2>/dev/null; then
    echo
    "$DEST" --init --missing </dev/tty || warn "Onboarding skipped - run 'qmlint --init' later"
    echo
  elif [[ -e "$CONF" ]]; then
    ok "Using the cluster config $CONF"
  elif [[ -e /etc/qmlint.conf ]]; then
    warn "Settings are cluster-wide now - run 'qmlint --init' once to move /etc/qmlint.conf"
  else
    mkdir -p "$(dirname "$CONF")"
    "$DEST" --print-config > "$CONF"
    ok "Created the cluster config $CONF - run 'qmlint --init' to declare SSD/HDD storages"
  fi
elif [[ -e "$CONF" ]]; then
  ok "Keeping existing config $CONF"
elif [[ -z "${QMLINT_NO_ONBOARDING:-}" ]] && command -v pvesh >/dev/null 2>&1 \
     && { : </dev/tty; } 2>/dev/null; then
  echo
  # first install: short onboarding (storage media); reads answers from the terminal,
  # also when this script itself is piped from curl
  "$DEST" --init --config "$CONF" </dev/tty || {
    [[ -e "$CONF" ]] || { "$DEST" --print-config > "$CONF"; chmod 0644 "$CONF"; }
    warn "Onboarding skipped - config template written to $CONF ('qmlint --init' to run it later)"
  }
  echo
else
  "$DEST" --print-config > "$CONF"
  chmod 0644 "$CONF"
  ok "Created config template $CONF - run 'qmlint --init' to declare SSD/HDD storages"
fi

if command -v systemctl >/dev/null 2>&1 && [[ -d "${QMLINT_SYSTEMD_DIR:-/etc/systemd/system}" ]]; then
  # daily housekeeping: only runs deletions of conversion backups you scheduled yourself
  "$DEST" --_install-units && ok "qmlint-housekeeping.timer installed (daily, journalctl -t qmlint)"
fi

if [[ -d "$(dirname "$COMPLETION")" && -w "$(dirname "$COMPLETION")" ]]; then
  "$DEST" --print-completion > "$COMPLETION"
  ok "Bash completion installed (new shells: 'qmlint dc<TAB>')"
fi

for legacy in /root/pve-vm-compliance.py /usr/local/bin/pve-vm-compliance.py; do
  [[ -e "$legacy" ]] && warn "Old version found: $legacy - you can delete it."
done

echo
echo "Run ${B}qmlint${N} (report), ${B}qmlint -v${N} (details), ${B}qmlint --fix -i${N} (guided fixes)."
echo "Settings: $CONF"
