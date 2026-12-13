#!/bin/bash
# Daily backup of the scraper's state that lives outside git:
#   alivyx.db   - audit log and feedback (SQLite, WAL mode)
#   config.json - admin password hash, SMTP settings, platform toggles
# Install:  install -m 700 deploy/scraper-backup.sh /usr/local/bin/scraper-backup.sh
# Cron:     35 3 * * * /usr/local/bin/scraper-backup.sh >> /var/log/scraper-backup.log 2>&1
# Restore:  systemctl stop alyx-scraper
#           tar -xzf /var/backups/alyx-scraper/scraper_<STAMP>.tar.gz -C /tmp/restore
#           install -o alyx -g alyx -m 600 /tmp/restore/alivyx.db /tmp/restore/config.json /opt/alyx-scraper/
#           systemctl start alyx-scraper
set -uo pipefail
APP=/opt/alyx-scraper
DEST=/var/backups/alyx-scraper
KEEP_DAYS=14
STAMP=$(date +%F_%H%M)
umask 077
mkdir -p "$DEST"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# sqlite3 CLI is not installed, so use Python's backup API: it copies a
# consistent snapshot even while the app is writing (WAL mode).
"$APP/venv/bin/python" - "$APP/alivyx.db" "$WORK/alivyx.db" <<'EOF' || { echo "$(date -Is) ERROR db backup failed"; exit 1; }
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
dst.close(); src.close()
EOF

cp -p "$APP/config.json" "$WORK/config.json" || { echo "$(date -Is) ERROR config copy failed"; exit 1; }
tar -czf "$DEST/scraper_$STAMP.tar.gz" -C "$WORK" alivyx.db config.json || { echo "$(date -Is) ERROR tar failed"; exit 1; }

find "$DEST" -name 'scraper_*.tar.gz' -mtime +"$KEEP_DAYS" -delete
echo "$(date -Is) OK $DEST/scraper_$STAMP.tar.gz $(stat -c %s "$DEST/scraper_$STAMP.tar.gz") bytes"
