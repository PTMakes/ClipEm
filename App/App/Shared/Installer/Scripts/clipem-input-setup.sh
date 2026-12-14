#!/bin/bash
# Sets up, updates or removes clipem-keys, the Linux helper ClipEm's input
# overlay reads the allowed keys with (Dev/input-helper/main.c). Run as root,
# through pkexec, by Settings > Input Overlay (tray-widget/input_helper.py) -
# what each step does is below, and Settings > Input Overlay > i shows the
# result (the helper's owner and mode, the allow list, the devices' ACLs).
#
#   install <clipem-keys> <allow file>
#       a "clipem-input" system group, with no members;
#       the helper as /usr/local/libexec/clipem-keys, root:clipem-input,
#       mode 2755 (setgid: it runs with that group, and drops it once the
#       devices are open);
#       the allow list as /etc/clipem/keys.allow, root's, mode 0644 - the
#       only key codes the helper reports;
#       a udev rule giving clipem-input read access (an ACL) to keyboards'
#       and mice's /dev/input/event* nodes - nothing else gets access, and
#       the user isn't added to any group.
#   allow <allow file>      a new allow list only.
#   remove                  all of the above undone.
set -euo pipefail

GROUP=clipem-input
HELPER=/usr/local/libexec/clipem-keys
ALLOW_DIR=/etc/clipem
ALLOW_FILE=$ALLOW_DIR/keys.allow
RULE=/etc/udev/rules.d/70-clipem-input.rules
MAX_KEYS=64

fail() { echo "clipem-input-setup: $*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || fail "run this as root (Settings runs it through pkexec)"

check_allow() {
  local file=$1
  [ -f "$file" ] || fail "no allow list at $file"
  # Comments and key codes (1-767), one a line - nothing else.
  if grep -Evq '^(#.*|[1-9][0-9]{0,2}|)$' "$file"; then fail "the allow list has something that isn't a key code"; fi
  local count
  count=$(grep -Ec '^[0-9]+$' "$file" || true)
  [ "$count" -ge 1 ] || fail "the allow list has no keys"
  [ "$count" -le "$MAX_KEYS" ] || fail "the allow list has more than $MAX_KEYS keys"
  if awk '/^[0-9]+$/ && $1 > 767 { bad = 1 } END { exit !bad }' "$file"; then fail "a key code is out of range"; fi
}

write_allow() {
  check_allow "$1"
  install -d -o root -g root -m 0755 "$ALLOW_DIR"
  install -o root -g root -m 0644 "$1" "$ALLOW_FILE.new"
  mv -f "$ALLOW_FILE.new" "$ALLOW_FILE"
}

reload_udev() {
  udevadm control --reload-rules || true
  udevadm trigger --subsystem-match=input --action=change || true
  udevadm settle --timeout=5 || true
}

case "${1:-}" in
  install)
    [ $# -eq 3 ] || fail "usage: install <clipem-keys> <allow file>"
    src=$2
    [ -f "$src" ] && [ ! -L "$src" ] || fail "no helper at $src"
    setfacl=$(command -v setfacl) || fail "setfacl is needed (the acl package)"
    getent group "$GROUP" >/dev/null || groupadd --system "$GROUP"
    write_allow "$3"
    install -d -o root -g root -m 0755 /usr/local/libexec
    install -o root -g "$GROUP" -m 2755 "$src" "$HELPER.new"
    mv -f "$HELPER.new" "$HELPER"
    cat > "$RULE.new" <<RULE_TEXT
# Written by ClipEm (Settings > Input Overlay): clipem-keys - and nothing
# else - may read keyboards and mice, to report the keys in $ALLOW_FILE.
SUBSYSTEM=="input", KERNEL=="event*", ENV{ID_INPUT_KEY}=="1", RUN+="$setfacl -m g:$GROUP:r \$devnode"
SUBSYSTEM=="input", KERNEL=="event*", ENV{ID_INPUT_MOUSE}=="1", RUN+="$setfacl -m g:$GROUP:r \$devnode"
RULE_TEXT
    chmod 0644 "$RULE.new"
    mv -f "$RULE.new" "$RULE"
    reload_udev
    ;;
  allow)
    [ $# -eq 2 ] || fail "usage: allow <allow file>"
    write_allow "$2"
    ;;
  remove)
    rm -f "$HELPER" "$RULE" "$ALLOW_FILE"
    rmdir "$ALLOW_DIR" 2>/dev/null || true
    if command -v setfacl >/dev/null; then
      for node in /dev/input/event*; do setfacl -x "g:$GROUP" "$node" 2>/dev/null || true; done
    fi
    if getent group "$GROUP" >/dev/null; then groupdel "$GROUP" || true; fi
    reload_udev
    ;;
  *)
    fail "usage: install <clipem-keys> <allow file> | allow <allow file> | remove"
    ;;
esac
