import sqlite3
import os
import json
import hmac
import hashlib
from datetime import datetime, timedelta
from threading import Lock

DB_PATH = os.path.join(os.path.dirname(__file__), 'alivyx.db')
db_lock = Lock()

# created_at is stored in UTC (SQLite CURRENT_TIMESTAMP). The admin works in WIB, so
# day/week/month buckets, "today" and the date filters all shift by +7 hours.
WIB_TS = "datetime(created_at, '+7 hours')"


def _to_wib(rows):
    out = []
    for r in rows:
        d = dict(r)
        try:
            d['created_at'] = (datetime.strptime(d['created_at'], '%Y-%m-%d %H:%M:%S')
                               + timedelta(hours=7)).strftime('%Y-%m-%d %H:%M:%S')
        except (KeyError, TypeError, ValueError):
            pass
        out.append(d)
    return out


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    conn = get_db()
    try:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            username TEXT DEFAULT 'anonymous',
            action TEXT NOT NULL,
            keyword TEXT,
            platform TEXT,
            location TEXT,
            results_count INTEGER DEFAULT 0,
            duration_seconds REAL DEFAULT 0,
            ip_address TEXT,
            user_agent TEXT,
            geo_location TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at);
        CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_logs(action);
        CREATE INDEX IF NOT EXISTS idx_audit_ip ON audit_logs(ip_address);

        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT DEFAULT 'Anonim',
            email TEXT DEFAULT '',
            type TEXT NOT NULL CHECK(type IN ('saran','kritik','bug','lainnya')),
            message TEXT NOT NULL,
            ip_address TEXT,
            status TEXT DEFAULT 'baru' CHECK(status IN ('baru','dibaca','ditindaklanjuti')),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_feedback_created ON feedback(created_at);
        """)
        conn.commit()
    finally:
        conn.close()


def log_audit(session_id, action, keyword=None, platform=None, location=None,
              results_count=0, duration_seconds=0, ip_address=None,
              user_agent=None, geo_location=None, username='anonymous'):
    with db_lock:
        conn = get_db()
        try:
            conn.execute("""
                INSERT INTO audit_logs
                (session_id, username, action, keyword, platform, location,
                 results_count, duration_seconds, ip_address, user_agent, geo_location)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (session_id, username, action, keyword, platform, location,
                  results_count, duration_seconds, ip_address, user_agent, geo_location))
            conn.commit()
        finally:
            conn.close()


def get_audit_logs(limit=200, offset=0, action_filter=None, date_from=None, date_to=None):
    conn = get_db()
    try:
        query = "SELECT * FROM audit_logs WHERE 1=1"
        params = []

        if action_filter:
            query += " AND action = ?"
            params.append(action_filter)
        if date_from:
            query += " AND created_at >= datetime(?, '-7 hours')"
            params.append(date_from)
        if date_to:
            # inclusive of the whole date_to day (created_at carries a time component)
            query += " AND created_at < datetime(date(?, '+1 day'), '-7 hours')"
            params.append(date_to)

        query += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        rows = conn.execute(query, params).fetchall()
        return _to_wib(rows)
    finally:
        conn.close()


def get_usage_stats(period='daily', days=90):
    conn = get_db()
    try:
        cutoff = (datetime.utcnow() - timedelta(days=days)).strftime('%Y-%m-%d')

        if period == 'weekly':
            period_expr = f"strftime('%Y-W%W', {WIB_TS})"
        elif period == 'monthly':
            period_expr = f"strftime('%Y-%m', {WIB_TS})"
        elif period == 'quarterly':
            # SQLite has no quarter token: derive Q1-Q4 from the month
            period_expr = (f"strftime('%Y', {WIB_TS}) || '-Q' || "
                           f"((cast(strftime('%m', {WIB_TS}) as integer) + 2) / 3)")
        else:  # daily
            period_expr = f"strftime('%Y-%m-%d', {WIB_TS})"

        rows = conn.execute(f"""
            SELECT {period_expr} as period,
                   COUNT(*) as total_requests,
                   COUNT(DISTINCT ip_address) as unique_users,
                   SUM(results_count) as total_results,
                   AVG(duration_seconds) as avg_duration
            FROM audit_logs
            WHERE created_at >= ? AND action = 'scrape'
            GROUP BY period
            ORDER BY period
        """, (cutoff,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_top_keywords(limit=20, days=30):
    conn = get_db()
    try:
        cutoff = (datetime.utcnow() - timedelta(days=days)).strftime('%Y-%m-%d')
        rows = conn.execute("""
            SELECT keyword, COUNT(*) as count, SUM(results_count) as total_results
            FROM audit_logs
            WHERE created_at >= ? AND action = 'scrape' AND keyword IS NOT NULL
            GROUP BY keyword ORDER BY count DESC LIMIT ?
        """, (cutoff, limit)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_top_platforms(days=30):
    # platform is stored comma-joined per scrape (e.g. "Reddit,X/Twitter"),
    # so split and aggregate in Python instead of GROUP BY on the joined string.
    conn = get_db()
    try:
        cutoff = (datetime.utcnow() - timedelta(days=days)).strftime('%Y-%m-%d')
        rows = conn.execute("""
            SELECT platform, results_count
            FROM audit_logs
            WHERE created_at >= ? AND action = 'scrape' AND platform IS NOT NULL
        """, (cutoff,)).fetchall()
    finally:
        conn.close()

    agg = {}
    for r in rows:
        for p in (r['platform'] or '').split(','):
            p = p.strip()
            if not p:
                continue
            entry = agg.setdefault(p, {'platform': p, 'count': 0, 'total_results': 0})
            entry['count'] += 1
            entry['total_results'] += r['results_count'] or 0
    return sorted(agg.values(), key=lambda e: e['count'], reverse=True)


def get_summary_stats():
    conn = get_db()
    try:
        row = conn.execute("""
            SELECT
                COUNT(*) as total_scrapes,
                COUNT(DISTINCT ip_address) as unique_users,
                SUM(results_count) as total_results,
                AVG(duration_seconds) as avg_duration,
                COUNT(DISTINCT keyword) as unique_keywords,
                COUNT(CASE WHEN date(created_at, '+7 hours') = date('now', '+7 hours') THEN 1 END) as today_scrapes
            FROM audit_logs WHERE action = 'scrape'
        """).fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()


def submit_feedback(name, email, type_, message, ip_address=None):
    with db_lock:
        conn = get_db()
        try:
            conn.execute(
                "INSERT INTO feedback (name, email, type, message, ip_address) VALUES (?,?,?,?,?)",
                (name or 'Anonim', email or '', type_, message, ip_address)
            )
            conn.commit()
        finally:
            conn.close()


def get_feedback(limit=200, status_filter=None):
    conn = get_db()
    try:
        q = "SELECT * FROM feedback"
        params = []
        if status_filter:
            q += " WHERE status = ?"
            params.append(status_filter)
        q += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(q, params).fetchall()
        return _to_wib(rows)
    finally:
        conn.close()


def update_feedback_status(feedback_id, status):
    with db_lock:
        conn = get_db()
        try:
            conn.execute("UPDATE feedback SET status=? WHERE id=?", (status, feedback_id))
            conn.commit()
        finally:
            conn.close()

AUDIT_PII_DAYS = 90       # IP and user agent in usage logs
FEEDBACK_IP_DAYS = 90     # IP on feedback entries
FEEDBACK_KEEP_DAYS = 365  # handled feedback (not 'baru') is deleted after this


def purge_personal_data(secret):
    """Strip personal data from old rows. Safe to run repeatedly.

    Old audit rows keep their keyword/platform/counts for the admin stats, but the IP
    becomes an HMAC pseudonym (so unique-user counts per period still work) and the
    user agent is dropped. Unread feedback ('baru') is never deleted.
    """
    key = (secret or '').encode()

    def _pseudo(ip):
        if not ip or ip.startswith('h:'):
            return ip
        return 'h:' + hmac.new(key, ip.encode(), hashlib.sha256).hexdigest()[:16]

    def _cutoff(days):
        return (datetime.utcnow() - timedelta(days=days)).strftime('%Y-%m-%d %H:%M:%S')

    with db_lock:
        conn = get_db()
        try:
            conn.create_function('ip_pseudo', 1, _pseudo, deterministic=True)
            a = conn.execute("""
                UPDATE audit_logs
                SET ip_address = ip_pseudo(ip_address), user_agent = NULL, geo_location = NULL
                WHERE created_at < ?
                  AND ((ip_address IS NOT NULL AND ip_address NOT LIKE 'h:%')
                       OR user_agent IS NOT NULL OR geo_location IS NOT NULL)
            """, (_cutoff(AUDIT_PII_DAYS),)).rowcount
            f = conn.execute("UPDATE feedback SET ip_address = NULL WHERE created_at < ? AND ip_address IS NOT NULL",
                             (_cutoff(FEEDBACK_IP_DAYS),)).rowcount
            d = conn.execute("DELETE FROM feedback WHERE created_at < ? AND status != 'baru'",
                             (_cutoff(FEEDBACK_KEEP_DAYS),)).rowcount
            conn.commit()
            return {'audit_pseudonymized': a, 'feedback_ip_cleared': f, 'feedback_deleted': d}
        finally:
            conn.close()


init_db()
