#!/usr/bin/env bash
# Egress guard for the scraper (bug hunt S-4b, plans/bug-hunt-2026-12-13.md).
#
# The app fetches URLs that users type in. utils.is_safe_url checks where a host
# resolves, but the HTTP library resolves it again when it connects, so a DNS
# rebinding domain can pass the check and then point at an internal address.
# This closes that gap in the kernel: the `alyx` user (gunicorn) may not open NEW
# connections to loopback, private, link-local or cloud-metadata addresses.
#
# Allowed on purpose:
#   - replies on connections that already exist (gunicorn answering nginx on 127.0.0.1:8001)
#   - DNS to systemd-resolved at 127.0.0.53:53
#
# Rules go into ufw's before.rules / before6.rules, ahead of ufw's own
# "-o lo -j ACCEPT", so they survive `ufw reload` and reboots.
#
# Usage (as root on the VPS):
#   bash deploy/egress-guard.sh --dry-run   # build + syntax-test only, changes nothing
#   bash deploy/egress-guard.sh             # install, reload ufw, run checks
#   bash deploy/egress-guard.sh rollback    # restore the backups, reload ufw
set -euo pipefail

MARK="# alyx-scraper egress guard"
V4=/etc/ufw/before.rules
V6=/etc/ufw/before6.rules
MODE="${1:-install}"

if [ "$MODE" = "rollback" ]; then
  [ -f "$V4.pre-egress" ] && [ -f "$V6.pre-egress" ] || { echo "no backups found"; exit 1; }
  cp -p "$V4.pre-egress" "$V4"
  cp -p "$V6.pre-egress" "$V6"
  ufw reload
  echo "rolled back"
  exit 0
fi

id alyx >/dev/null
if grep -q "$MARK" "$V4"; then
  echo "already installed (see $V4)"
  exit 0
fi

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
cp "$V4" "$WORK/v4"
cp "$V6" "$WORK/v6"

python3 - "$WORK/v4" "$WORK/v6" "$MARK" <<'PY'
import sys
v4, v6, mark = sys.argv[1:4]
own = "-m owner --uid-owner alyx"

def block(chain, nets, extra_allow):
    lines = [f"{mark} (S-4b) - begin",
             f"-A {chain} {own} -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT"]
    lines += [f"-A {chain} {own} {a} -j ACCEPT" for a in extra_allow]
    lines += [f"-A {chain} {own} -d {n} -j REJECT" for n in nets]
    lines.append(f"{mark} (S-4b) - end")
    return "\n".join(lines) + "\n"

def insert(path, chain, text):
    src = open(path).read()
    anchor = f"-A {chain} -o lo -j ACCEPT\n"
    assert src.count(anchor) == 1, f"anchor not found once in {path}"
    open(path, "w").write(src.replace(anchor, text + anchor))

insert(v4, "ufw-before-output", block("ufw-before-output",
    ["0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
     "172.16.0.0/12", "192.0.0.0/24", "192.168.0.0/16", "198.18.0.0/15"],
    ["-d 127.0.0.53 -p udp --dport 53", "-d 127.0.0.53 -p tcp --dport 53"]))
insert(v6, "ufw6-before-output", block("ufw6-before-output",
    ["::1/128", "::/128", "::ffff:0:0/96", "64:ff9b::/96", "fc00::/7", "fe80::/10"],
    []))
PY

# Syntax test against the kernel; nothing is committed.
iptables-restore --test < "$WORK/v4"
ip6tables-restore --test < "$WORK/v6"
echo "syntax OK"

if [ "$MODE" = "--dry-run" ]; then
  echo "--- rules that would be added (IPv4):"
  sed -n "/$MARK (S-4b) - begin/,/$MARK (S-4b) - end/p" "$WORK/v4"
  exit 0
fi

cp -p "$V4" "$V4.pre-egress"
cp -p "$V6" "$V6.pre-egress"
cp "$WORK/v4" "$V4"
cp "$WORK/v6" "$V6"
if ! ufw reload; then
  echo "ufw reload failed, restoring backups"
  cp -p "$V4.pre-egress" "$V4"; cp -p "$V6.pre-egress" "$V6"; ufw reload
  exit 1
fi

check() {  # check <label> <expect ok|blocked> <command...>
  local label=$1 want=$2; shift 2
  if "$@" >/dev/null 2>&1; then got=ok; else got=blocked; fi
  printf '%-40s %-8s %s\n' "$label" "$got" "$([ "$got" = "$want" ] && echo PASS || echo FAIL)"
}
echo "--- checks"
check "alyx -> 127.0.0.1:8001 (self)"       blocked sudo -u alyx curl -s -m 5 -o /dev/null http://127.0.0.1:8001/
check "alyx -> 169.254.169.254 (metadata)"  blocked sudo -u alyx curl -s -m 5 -o /dev/null http://169.254.169.254/
check "alyx -> DNS lookup"                  ok      sudo -u alyx getent hosts example.com
check "alyx -> https://example.com"         ok      sudo -u alyx curl -s -m 10 -o /dev/null https://example.com/
check "root -> 127.0.0.1:8001 (nginx path)" ok      curl -s -m 5 -o /dev/null http://127.0.0.1:8001/
check "public site via nginx"               ok      curl -s -m 10 -o /dev/null -f https://scraper.alyxlabs.tech/
echo "rollback: bash deploy/egress-guard.sh rollback"
