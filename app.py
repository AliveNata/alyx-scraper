from flask import Flask, render_template, request, jsonify, send_file, session, redirect, url_for
from threading import Thread, Lock, Semaphore
from functools import wraps
from datetime import datetime, timezone, timedelta
from collections import Counter
import ipaddress
import uuid
import io
import time
import json
import os
import hmac
import secrets
import hashlib
import re
import html as _html

from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import generate_password_hash, check_password_hash
import pandas as pd
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

# Load .env in dev; production uses systemd Environment= directives instead.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

import requests as _requests

from scraper import UnifiedScraper, SCRAPERS
from utils import is_safe_url
from image_scraper_module import ImageScraper
from database import (get_db, log_audit, get_audit_logs, get_usage_stats, get_top_keywords,
                       get_top_platforms, get_summary_stats,
                       submit_feedback, get_feedback, update_feedback_status,
                       purge_personal_data)

app = Flask(__name__, static_folder='static', template_folder='templates')
# ProxyFix lets request.remote_addr reflect the real client IP when behind nginx.
# x_host stays 0: nginx passes the client's X-Forwarded-Host through untouched.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=0)
PUBLIC_BASE_URL = os.environ.get('PUBLIC_BASE_URL', 'https://scraper.alyxlabs.tech').rstrip('/')
# Admin pages live under this prefix. Set ADMIN_PATH in the server environment so the
# real URL stays out of the public repo; '/admin' is only the local-dev default.
ADMIN_PATH = '/' + (os.environ.get('ADMIN_PATH', 'admin').strip().strip('/') or 'admin')


# Cache busting: url_for('static', ...) gets ?v=<file mtime>, so a deploy that
# changes a CSS or JS file changes its URL and browsers fetch the new copy.
@app.url_defaults
def _static_version(endpoint, values):
    if endpoint != 'static' or 'v' in values or 'filename' not in values:
        return
    try:
        values['v'] = int(os.stat(os.path.join(app.static_folder, values['filename'])).st_mtime)
    except OSError:
        pass

# Per-IP rate limiter. ProxyFix resolves X-Forwarded-For into remote_addr before
# flask-limiter reads it, so get_remote_address sees the real client IP.
limiter = Limiter(app=app, key_func=get_remote_address, default_limits=[])
# KeyError is intentional: app must not start without a secret key set.
app.secret_key = os.environ['SECRET_KEY']
app.permanent_session_lifetime = timedelta(hours=8)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=True,   # served over HTTPS in prod; disabled for local dev in __main__
    MAX_CONTENT_LENGTH=5 * 1024 * 1024,  # 5 MB upload cap
)

# ── CSRF ─────────────────────────────────────────────────────────────────────
def _csrf_token():
    if '_csrf' not in session:
        session['_csrf'] = secrets.token_hex(32)
    return session['_csrf']

def _csrf_ok():
    tok = session.get('_csrf', '')
    return bool(tok) and hmac.compare_digest(tok, request.form.get('_csrf', ''))

app.jinja_env.globals['csrf_token'] = _csrf_token


@app.before_request
def _admin_api_xhr_guard():
    # Cross-site forms cannot set custom headers, so this blocks CSRF on JSON admin endpoints.
    if (request.method == 'POST' and request.path.startswith('/api/admin/')
            and request.headers.get('X-Requested-With') != 'XMLHttpRequest'):
        return jsonify({'ok': False, 'error': 'Forbidden'}), 403


@app.after_request
def _security_headers(resp):
    resp.headers.setdefault('X-Frame-Options', 'DENY')
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    resp.headers.setdefault('Content-Security-Policy', (
        "default-src 'self'; "
        "script-src 'self' https://cdn.jsdelivr.net; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
        "font-src 'self' data: https://fonts.gstatic.com https://cdn.jsdelivr.net; "
        "img-src 'self' data: blob: https:; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    ))
    return resp
# ─────────────────────────────────────────────────────────────────────────────

CONFIG_PATH = os.path.join(os.path.dirname(__file__), 'config.json')

_DEFAULT_CONFIG = {}

# Single lock for all config.json reads and writes so concurrent requests
# cannot interleave a partial write with a read.
_config_lock = Lock()


def load_config():
    with _config_lock:
        try:
            with open(CONFIG_PATH) as f:
                return json.load(f)
        except Exception:
            return _DEFAULT_CONFIG.copy()


def save_config(cfg):
    with _config_lock:
        with open(CONFIG_PATH, 'w') as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)


def enabled_platforms():
    """Platforms the admin has left on (not in config 'platforms_disabled')."""
    disabled = set(load_config().get('platforms_disabled', []))
    return [p for p in SCRAPERS.keys() if p not in disabled]

jobs = {}
jobs_lock = Lock()

# Hard cap on concurrent scraping jobs; the 6th request gets a 429.
_job_semaphore = Semaphore(5)

# Rate-limit state for /api/forgot-password (per-IP, in-memory)
_forgot_hits = {}
_forgot_lock = Lock()

# Brute-force guard for admin login (per-IP failed attempts, in-memory)
_login_fails = {}
_login_lock = Lock()
_LOGIN_MAX_FAILS = 5
_LOGIN_WINDOW = 300  # seconds


def _login_blocked(ip):
    now = time.time()
    with _login_lock:
        fails = [t for t in _login_fails.get(ip, []) if now - t < _LOGIN_WINDOW]
        _login_fails[ip] = fails
        return len(fails) >= _LOGIN_MAX_FAILS


def _record_login_fail(ip):
    with _login_lock:
        _login_fails.setdefault(ip, []).append(time.time())


def _clear_login_fails(ip):
    with _login_lock:
        _login_fails.pop(ip, None)


def get_client_ip():
    # ProxyFix already resolved X-Forwarded-For into remote_addr.
    return request.remote_addr or '127.0.0.1'


_is_safe_url = is_safe_url


@app.errorhandler(413)
def too_large(e):
    return jsonify({'error': 'File terlalu besar, maksimum 5MB'}), 413


@app.errorhandler(429)
def too_many(e):
    # The frontend reads JSON from /api/*; the default HTML page made r.json() throw.
    if request.path.startswith('/api/'):
        return jsonify({'ok': False, 'error': 'Terlalu banyak permintaan. Coba lagi nanti.'}), 429
    return e


def _prune_jobs(max_age=3600, stuck_age=7200):
    """Drop finished jobs older than max_age, and stuck running/pending jobs older than stuck_age."""
    now = time.time()
    with jobs_lock:
        stale = [
            jid for jid, r in jobs.items()
            if (r.get('finished_at') and now - r['finished_at'] > max_age)
            or (not r.get('finished_at')
                and r.get('started_at') and now - r['started_at'] > stuck_age)
            or (not r.get('finished_at')
                and not r.get('started_at')
                and r.get('created_at') and now - r['created_at'] > stuck_age)
        ]
        for jid in stale:
            jobs.pop(jid, None)


_last_purge = 0.0
_purge_lock = Lock()


@app.before_request
def _maybe_purge_personal_data():
    """Run the retention cleanup at most once a day per worker. Every other request only compares a timestamp; the uptime monitor on /healthz keeps it running on quiet days."""
    global _last_purge
    if time.time() - _last_purge < 86400 or not _purge_lock.acquire(blocking=False):
        return
    try:
        _last_purge = time.time()
        purge_personal_data(app.secret_key)
    except Exception as e:
        print(f'[retention] purge failed: {e}')
    finally:
        _purge_lock.release()


def create_job_record():
    _prune_jobs()
    job_id = str(uuid.uuid4())
    rec = {
        'status': 'queued',
        'message': 'Job queued',
        'results': [],
        'created_at': time.time(),
        'started_at': None,
        'finished_at': None,
        'keywords': [],
        'locations': [''],
        'location': '',
        'platforms': [],
        'cancelled': False,
        'notify_email': '',
        'notify_webhook': '',
        'notify_format': 'csv',
    }
    with jobs_lock:
        jobs[job_id] = rec
    return job_id


def run_scraper_job(job_id, keywords, locations, platforms, ip, ua, full_text=False, date_from=None, date_to=None):
    with jobs_lock:
        jobs[job_id]['status'] = 'running'
        jobs[job_id]['message'] = 'Starting scraper...'
        jobs[job_id]['started_at'] = time.time()

    try:
        def cb(msg):
            with jobs_lock:
                if jobs[job_id].get('cancelled'):
                    raise RuntimeError('__CANCELLED__')
                jobs[job_id]['message'] = msg

        scraper = UnifiedScraper(gui_callback=cb)
        results = scraper.scrape_keywords(keywords, locations, platforms,
                                          date_from=date_from, date_to=date_to)

        if date_from or date_to:
            from datetime import date as _date
            def _parse_date(s):
                try:
                    return _date.fromisoformat(s[:10])
                except Exception:
                    return None
            df = _parse_date(date_from) if date_from else None
            dt = _parse_date(date_to) if date_to else None
            filtered = []
            for r in results:
                rd = _parse_date(r.get('date', '') or '')
                if rd is None:
                    filtered.append(r)
                    continue
                if df and rd < df:
                    continue
                if dt and rd > dt:
                    continue
                filtered.append(r)
            results = filtered

        if full_text:
            cb('Mengambil teks lengkap artikel...')
            from scraper import enrich_full_text
            enrich_full_text(results, gui_callback=cb)

        with jobs_lock:
            jobs[job_id]['results'] = results
            jobs[job_id]['status'] = 'finished'
            jobs[job_id]['message'] = f'Finished: {len(results)} results'
            jobs[job_id]['finished_at'] = time.time()
            # Read inside the same lock so we never touch jobs outside a lock.
            duration = jobs[job_id]['finished_at'] - jobs[job_id]['started_at']
            _notify_email   = jobs[job_id].get('notify_email', '')
            _notify_webhook = jobs[job_id].get('notify_webhook', '')
            _notify_format  = jobs[job_id].get('notify_format', 'csv')
        location_str = ', '.join(loc for loc in locations if loc)
        for kw in keywords:
            log_audit(
                session_id=job_id, action='scrape',
                keyword=kw, platform=','.join(platforms),
                # Per-keyword count; the job total on every row inflated "total results".
                location=location_str,
                results_count=sum(1 for r in results if r.get('keyword') == kw),
                duration_seconds=round(duration, 2),
                ip_address=ip, user_agent=ua
            )
        if _notify_email or _notify_webhook:
            _send_notification(_notify_email, _notify_webhook, len(results), keywords,
                               results=results, notify_format=_notify_format, job_id=job_id)
    except Exception as e:
        with jobs_lock:
            if jobs[job_id].get('cancelled'):
                jobs[job_id]['status'] = 'cancelled'
                jobs[job_id]['message'] = 'Scraping dihentikan'
            else:
                jobs[job_id]['status'] = 'error'
                jobs[job_id]['message'] = f'Error: {str(e)}'
            jobs[job_id]['finished_at'] = time.time()
    finally:
        # Always release the slot so new jobs can be accepted.
        _job_semaphore.release()


def _send_email_smtp(sender, password, recipient, subject, html_body, attachments=None):
    """Send email via SMTP with optional attachments.
    attachments: list of (filename, bytes, mimetype) tuples.
    Supports port 587 (STARTTLS) and 465/others (SSL)."""
    import smtplib, ssl
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from email.mime.base import MIMEBase
    from email import encoders as _enc
    from email.utils import formataddr
    cfg_email = load_config().get('email', {})
    host = cfg_email.get('smtp_host', 'smtp.gmail.com').strip() or 'smtp.gmail.com'
    port = int(cfg_email.get('smtp_port', 465) or 465)
    msg = MIMEMultipart('mixed')
    msg['Subject'] = subject
    msg['From'] = formataddr(('No Reply - AlyxLabs Support', sender))
    msg['To'] = recipient
    msg.attach(MIMEText(html_body, 'html'))
    for fname, fbytes, fmime in (attachments or []):
        part = MIMEBase(*fmime.split('/', 1))
        part.set_payload(fbytes)
        _enc.encode_base64(part)
        part.add_header('Content-Disposition', 'attachment', filename=fname)
        msg.attach(part)
    ctx = ssl.create_default_context()
    if port == 587:
        with smtplib.SMTP(host, port, timeout=15) as s:
            s.ehlo(); s.starttls(context=ctx); s.ehlo()
            s.login(sender, password)
            s.sendmail(sender, recipient, msg.as_string())
    else:
        with smtplib.SMTP_SSL(host, port, context=ctx, timeout=15) as s:
            s.login(sender, password)
            s.sendmail(sender, recipient, msg.as_string())


_FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')


def _cell_safe(v):
    """Stop Excel/Sheets from running scraped text as a formula (CSV/XLSX injection)."""
    if isinstance(v, str) and v.startswith(_FORMULA_PREFIXES):
        return "'" + v
    return v


def _spreadsheet_rows(rows):
    return [{k: _cell_safe(v) for k, v in r.items()} for r in rows]


def _meta_rows_safe(meta):
    return [(k, _cell_safe(' '.join(str(v).split()))) for k, v in _meta_rows(meta)]


def _bib_url(u):
    """BibTeX url fields are read verbatim (url/hyperref), so LaTeX escapes would end up
    in the link. Percent-encode only what can break the entry itself."""
    return _one_line(u).replace('\\', '%5C').replace('{', '%7B').replace('}', '%7D')


def _one_line(v):
    """RIS is line-based: a newline inside a field would start a forged tag."""
    return ' '.join(str(v).split())


def _generate_export_bytes(results, meta, fmt):
    """Return (file_bytes, filename, mimetype) for the chosen export format."""
    import csv as _csv, io as _io
    stamp = 'scraping'
    if fmt == 'json':
        content = json.dumps({'metadata': meta, 'data': results}, ensure_ascii=False, indent=2)
        return content.encode('utf-8'), f'hasil_{stamp}.json', 'application/json'
    elif fmt == 'xlsx':
        import pandas as _pd
        buf = _io.BytesIO()
        meta_df = _pd.DataFrame(_meta_rows_safe(meta), columns=['Field', 'Value'])
        df = _pd.DataFrame(_spreadsheet_rows(results))
        with _pd.ExcelWriter(buf, engine='openpyxl') as writer:
            meta_df.to_excel(writer, index=False, sheet_name='Metadata')
            df.to_excel(writer, index=False, sheet_name='Hasil')
        return buf.getvalue(), f'hasil_{stamp}.xlsx', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    elif fmt == 'md':
        lines = ['# Hasil Scraping - AlyxLabs', '']
        for k, v in _meta_rows(meta):
            lines.append(f'- **{k}:** {v}')
        lines += ['', '---', '']
        for i, r in enumerate(results, 1):
            lines.append(f"## {i}. {r.get('title', '')}")
            meta_line = f"**Platform:** {r.get('platform', '')}"
            if r.get('source'): meta_line += f" | **Sumber:** {r.get('source')}"
            if r.get('date'):   meta_line += f" | **Tanggal:** {r.get('date')}"
            lines.append(meta_line)
            if r.get('url'):     lines.append(f"URL: {r.get('url')}")
            lines.append('')
            if r.get('content'): lines.append(r.get('content'))
            lines += ['', '---', '']
        return '\n'.join(lines).encode('utf-8'), f'hasil_{stamp}.md', 'text/markdown'
    elif fmt == 'ris':
        academic = {'OpenAlex', 'Semantic Scholar'}
        lines = []
        for r in results:
            ty = 'JOUR' if r.get('platform', '') in academic else 'NEWS'
            lines += [f'TY  - {ty}']
            if r.get('title'):   lines.append(f"TI  - {_one_line(r['title'])}")
            if r.get('source'):  lines.append(f"AU  - {_one_line(r['source'])}")
            dv = _one_line(r.get('date', '') or '')
            if dv and len(dv) >= 4 and dv[:4].isdigit(): lines.append(f'PY  - {dv[:4]}')
            if dv: lines.append(f'DA  - {dv}')
            if r.get('url'):     lines.append(f"UR  - {_one_line(r['url'])}")
            snip = r.get('content') or r.get('full_text') or ''
            if snip: lines.append(f"AB  - {' '.join(snip.split())[:500]}")
            lines += ['DP  - AlyxLabs Scraper', 'ER  - ', '']
        return '\n'.join(lines).encode('utf-8'), f'hasil_{stamp}.ris', 'application/x-research-info-systems'
    elif fmt == 'bibtex':
        _ESC = str.maketrans({'\\':'\\\\','{':'\\{','}':'\\}','&':'\\&','%':'\\%','#':'\\#','_':'\\_','^':'\\^','~':'\\~'})
        entries = []
        for i, r in enumerate(results, 1):
            raw = (r.get('source') or r.get('platform') or 'item').split()[0]
            key = (''.join(c for c in raw if c.isalnum()).lower() or 'item') + f'_{i}'
            dv = r.get('date', '')
            yr = dv[:4] if dv and len(dv) >= 4 and dv[:4].isdigit() else ''
            flds = [f'  title = {{{(r.get("title","")).translate(_ESC)}}}']
            if r.get('source'): flds.append(f'  author = {{{r["source"].translate(_ESC)}}}')
            if yr: flds.append(f'  year = {{{yr}}}')
            if r.get('url'):    flds.append(f'  url = {{{_bib_url(r["url"])}}}')
            snip = (r.get('content') or r.get('full_text') or '')
            if snip: flds.append(f'  abstract = {{{(" ".join(snip.split())[:400]).translate(_ESC)}}}')
            flds.append('  note = {Scraped via AlyxLabs Scraper}')
            entries.append('@article{' + key + ',\n' + ',\n'.join(flds) + '\n}')
        return ('\n\n'.join(entries) + '\n').encode('utf-8'), f'hasil_{stamp}.bib', 'application/x-bibtex'
    else:  # csv default
        buf = _io.StringIO()
        writer = _csv.DictWriter(buf, fieldnames=['title','url','content','date','platform','source','keyword'], extrasaction='ignore')
        writer.writeheader()
        for r in results:
            writer.writerow({k: _cell_safe(r.get(k,'')) for k in ['title','url','content','date','platform','source','keyword']})
        return buf.getvalue().encode('utf-8-sig'), f'hasil_{stamp}.csv', 'text/csv'


def _groq_insights(keywords, results):
    """Call Groq API to generate insight, recommendation, and conclusion from scraped articles."""
    try:
        import json as _json
        key = (load_config().get('api_keys', {}).get('groq', '').strip()
               or os.environ.get('GROQ_API_KEY', ''))
        if not key:
            return None

        kw_str = ', '.join(keywords)
        # Build a compact article list (max 25 articles)
        lines = []
        for i, r in enumerate(results[:25], 1):
            title = (r.get('title') or '').strip()[:120]
            src   = r.get('platform') or r.get('source') or ''
            date  = (r.get('date') or '')[:10]
            snippet = (r.get('content') or '')[:200].strip()
            lines.append(f"{i}. [{src} | {date}] {title}" + (f" - {snippet}" if snippet else ""))

        articles_text = '\n'.join(lines)
        prompt = (
            f"Kamu adalah analis riset media. Berikut {len(results)} artikel hasil scraping "
            f"untuk keyword: \"{kw_str}\".\n\n"
            f"{articles_text}\n\n"
            f"Berikan analisis singkat dalam format berikut (gunakan bahasa Indonesia, "
            f"masing-masing 2-4 kalimat, TANPA header markdown, langsung isinya):\n\n"
            f"INSIGHT:\n(temuan utama dari artikel-artikel ini, tren atau pola yang terlihat)\n\n"
            f"REKOMENDASI:\n(saran konkret untuk riset atau tindak lanjut berdasarkan temuan)\n\n"
            f"KESIMPULAN:\n(ringkasan keseluruhan dalam 2-3 kalimat)"
        )

        import requests as _requests

        def _call(model):
            body = {
                'model': model,
                'messages': [{'role': 'user', 'content': prompt}],
                'max_tokens': 500,
                'temperature': 0.5,
            }
            resp = _requests.post(
                'https://api.groq.com/openai/v1/chat/completions',
                json=body,
                headers={'Authorization': f'Bearer {key}'},
                timeout=20,
            )
            resp.raise_for_status()
            return resp.json()

        models = ['qwen/qwen3.8-27b', 'openai/gpt-oss-20b']
        last_err = None
        for model in models:
            try:
                data = _call(model)
                return data['choices'][0]['message']['content'].strip()
            except Exception as e:
                # 429 rate limit or model unavailable -> try next model
                if '429' in str(e) or '503' in str(e):
                    last_err = e
                    continue
                raise
        print(f'[groq_insights] all models rate-limited: {last_err}')
        return None
    except Exception as e:
        print(f'[groq_insights] error: {e}')
        return None


def _build_scrape_email(keywords, results, fmt='csv'):
    """Build rich HTML email body + export file bytes from scraping results."""
    import collections
    import io as _io

    kw_str = ', '.join(keywords)
    total  = len(results)

    # --- AI insights via Groq (best-effort, skipped if key missing or error) ---
    ai_raw = _groq_insights(keywords, results) if results else None

    # --- derive insights from real data ---
    platform_counts = collections.Counter(r.get('platform','') for r in results if r.get('platform'))
    source_counts   = collections.Counter(r.get('source','')   for r in results if r.get('source'))
    top_platform    = platform_counts.most_common(1)[0] if platform_counts else None
    top_source      = source_counts.most_common(1)[0]   if source_counts   else None
    dates = [r.get('date','') for r in results if r.get('date','')]
    date_range = f"{min(dates)[:10]} - {max(dates)[:10]}" if len(dates) >= 2 else (dates[0][:10] if dates else '-')
    platform_breakdown = ', '.join(f"{p} ({c})" for p, c in platform_counts.most_common(4))

    def esc(s):
        return _html.escape(str(s), quote=True) if s else ''

    # Scraped values (source names, dates, titles) are untrusted: escape all of them.
    insights = []
    if top_platform:
        insights.append(f"Platform terbanyak: <strong>{esc(top_platform[0])}</strong> ({top_platform[1]} hasil dari {total})")
    if top_source and (not top_platform or top_source[0] != top_platform[0]):
        insights.append(f"Sumber teratas: <strong>{esc(top_source[0])}</strong> ({top_source[1]} artikel)")
    if len(keywords) > 1:
        insights.append(f"Rata-rata per keyword: <strong>{total // len(keywords)}</strong> hasil")
    if dates:
        insights.append(f"Rentang tanggal publikasi artikel: <strong>{esc(date_range)}</strong>")
    if len(platform_counts) > 1:
        insights.append(f"Distribusi platform: {esc(platform_breakdown)}")

    preview_rows = ''
    for r in results[:8]:
        title = esc(r.get('title','') or '')[:90]
        src   = esc(r.get('source', r.get('platform','')) or '')
        date  = esc((r.get('date','') or '')[:10])
        url   = r.get('url','') or ''
        if not url.lower().startswith(('http://', 'https://')):
            url = ''
        preview_rows += (
            f'<tr>'
            f'<td style="padding:10px 0;border-bottom:1px solid #f1f5f9;vertical-align:top">'
            f'<div style="font-size:13px;font-weight:600;color:#0f172a;line-height:1.4;margin-bottom:3px">'
            f'{"<a href=" + chr(34) + esc(url) + chr(34) + " style=" + chr(34) + "color:#6366f1;text-decoration:none" + chr(34) + ">" + title + "</a>" if url else title}'
            f'</div>'
            f'<div style="font-size:11px;color:#94a3b8">{src}{" &middot; " + date if date else ""}</div>'
            f'</td></tr>'
        )

    insight_items = ''.join(f'<li style="padding:4px 0;font-size:13px;color:#334155">{i}</li>' for i in insights)

    # --- parse AI response into 3 blocks ---
    def _parse_ai_block(raw, label):
        """Extract text after LABEL: up to the next label or end."""
        import re as _re
        pattern = rf'{label}:\s*(.*?)(?=\n(?:INSIGHT|REKOMENDASI|KESIMPULAN):|$)'
        m = _re.search(pattern, raw, _re.DOTALL | _re.IGNORECASE)
        return m.group(1).strip() if m else ''

    ai_section_html = ''
    if ai_raw:
        ai_insight  = esc(_parse_ai_block(ai_raw, 'INSIGHT'))
        ai_rekom    = esc(_parse_ai_block(ai_raw, 'REKOMENDASI'))
        ai_concl    = esc(_parse_ai_block(ai_raw, 'KESIMPULAN'))

        def _ai_block(label, color, text):
            return (
                f'<div style="margin-bottom:14px">'
                f'<div style="font-size:10px;font-weight:700;color:{color};letter-spacing:1px;'
                f'text-transform:uppercase;margin-bottom:5px">{label}</div>'
                f'<div style="font-size:13px;color:#334155;line-height:1.6">{text}</div>'
                f'</div>'
            ) if text else ''

        blocks = (
            _ai_block('Insight', '#0ea5e9', ai_insight) +
            _ai_block('Rekomendasi', '#10b981', ai_rekom) +
            _ai_block('Kesimpulan', '#6366f1', ai_concl)
        )
        if blocks:
            ai_section_html = (
                f'<div style="margin-top:20px;padding:18px 20px;background:#f0f9ff;'
                f'border-left:3px solid #0ea5e9;border-radius:0 8px 8px 0">'
                f'<div style="font-size:11px;font-weight:700;color:#0ea5e9;letter-spacing:1px;'
                f'text-transform:uppercase;margin-bottom:14px">Analisis AI</div>'
                f'{blocks}'
                f'</div>'
            )

    html = f'''<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f8fafc;font-family:Arial,Helvetica,sans-serif">
<table width="100%" cellpadding="0" cellspacing="0" style="background:#f8fafc;padding:32px 0">
<tr><td align="center">
<table width="560" cellpadding="0" cellspacing="0" style="max-width:560px;width:100%">

  <!-- header -->
  <tr><td style="background:#0f172a;border-radius:12px 12px 0 0;padding:24px 28px">
    <table cellpadding="0" cellspacing="0" width="100%"><tr>
      <td style="width:56px;vertical-align:middle;padding-right:14px">
        <img src="https://scraper.alyxlabs.tech/static/brand_email.png" width="48" height="48" alt="AlyxLabs" style="display:block">
      </td>
      <td style="vertical-align:middle">
        <div style="font-size:11px;font-weight:700;letter-spacing:1.5px;color:#6366f1;text-transform:uppercase;margin-bottom:4px">AlyxLabs Scraper</div>
        <div style="font-size:20px;font-weight:700;color:#f1f5f9">Scraping Selesai</div>
        <div style="font-size:13px;color:#64748b;margin-top:3px">{esc(kw_str)}</div>
      </td>
    </tr></table>
  </td></tr>

  <!-- stat strip -->
  <tr><td style="background:#6366f1;padding:0">
    <table width="100%" cellpadding="0" cellspacing="0"><tr>
      <td style="padding:16px 28px;text-align:center;border-right:1px solid rgba(255,255,255,.15)">
        <div style="font-size:28px;font-weight:800;color:#fff;line-height:1">{total}</div>
        <div style="font-size:11px;color:rgba(255,255,255,.75);margin-top:3px;text-transform:uppercase;letter-spacing:.5px">Hasil</div>
      </td>
      <td style="padding:16px 28px;text-align:center;border-right:1px solid rgba(255,255,255,.15)">
        <div style="font-size:14px;font-weight:700;color:#fff;line-height:1.2">{esc(top_platform[0]) if top_platform else "-"}</div>
        <div style="font-size:11px;color:rgba(255,255,255,.75);margin-top:3px;text-transform:uppercase;letter-spacing:.5px">Platform Utama</div>
      </td>
      <td style="padding:16px 28px;text-align:center">
        <div style="font-size:14px;font-weight:700;color:#fff;line-height:1.2">{len(keywords)}</div>
        <div style="font-size:11px;color:rgba(255,255,255,.75);margin-top:3px;text-transform:uppercase;letter-spacing:.5px">Keyword</div>
      </td>
    </tr></table>
  </td></tr>

  <!-- body -->
  <tr><td style="background:#fff;padding:28px">

    <!-- preview -->
    <div style="font-size:11px;font-weight:700;color:#94a3b8;letter-spacing:1px;text-transform:uppercase;margin-bottom:12px">Pratinjau Hasil ({min(8,total)} dari {total})</div>
    <table width="100%" cellpadding="0" cellspacing="0">{preview_rows}</table>
    {f'<div style="font-size:12px;color:#94a3b8;margin-top:8px">+{total-8} hasil lainnya ada di file lampiran.</div>' if total > 8 else ''}

    <!-- insights -->
    <div style="margin-top:24px;padding:16px 18px;background:#f8fafc;border-left:3px solid #6366f1;border-radius:0 8px 8px 0">
      <div style="font-size:11px;font-weight:700;color:#6366f1;letter-spacing:1px;text-transform:uppercase;margin-bottom:8px">Ringkasan</div>
      <ul style="margin:0;padding-left:18px">{insight_items}</ul>
    </div>

    {ai_section_html}

    <!-- cta -->
    <div style="text-align:center;margin-top:24px">
      <a href="https://scraper.alyxlabs.tech" style="display:inline-block;background:#6366f1;color:#fff;font-size:13px;font-weight:600;padding:12px 28px;border-radius:8px;text-decoration:none">Buka Scraper</a>
    </div>

  </td></tr>

  <!-- footer -->
  <tr><td style="background:#f8fafc;border-radius:0 0 12px 12px;padding:16px 28px;border-top:1px solid #e2e8f0">
    <div style="font-size:11px;color:#94a3b8;text-align:center">File CSV terlampir berisi semua {total} hasil. &middot; AlyxLabs Scraper &middot; scraper.alyxlabs.tech</div>
  </td></tr>

</table>
</td></tr></table>
</body></html>'''

    # --- update footer line to reflect actual format ---
    fmt_label = {'csv':'CSV','json':'JSON','xlsx':'Excel','md':'Markdown','ris':'RIS','bibtex':'BibTeX'}.get(fmt, fmt.upper())
    html = html.replace('File CSV terlampir berisi semua', f'File {fmt_label} terlampir berisi semua')

    # --- build export bytes for the chosen format ---
    meta = {
        'tool': 'AlyxLabs Scraper',
        'keywords': keywords,
        'location': '',
        'date_range': date_range,
        'sources': list({r.get('platform','') for r in results if r.get('platform')}),
        'collected_at': '',
        'duration_seconds': None,
        'total_results': total,
        'per_source': dict(platform_counts),
        'note': 'Snapshot koleksi; hasil scraping dapat berubah seiring waktu.',
    }
    file_bytes, filename, mimetype = _generate_export_bytes(results, meta, fmt)

    return html, file_bytes, filename, mimetype


def _send_notification(notify_email, notify_webhook, results_count, keywords,
                       results=None, notify_format='csv', job_id=None):
    """Fire email and/or webhook after a scraping job finishes. Best-effort only."""
    email_ok = None
    if notify_email:
        cfg = load_config()
        em = cfg.get('email', {})
        sender = em.get('gmail_user', '').strip()
        app_pw = em.get('gmail_app_password', '').strip()
        if sender and app_pw:
            try:
                html_body, file_bytes, filename, mimetype = _build_scrape_email(
                    keywords, results or [], fmt=notify_format)
                _send_email_smtp(sender, app_pw, notify_email,
                                 f'Scraping selesai: {results_count} hasil - AlyxLabs',
                                 html_body,
                                 attachments=[(filename, file_bytes, mimetype)])
                email_ok = True
            except Exception:
                app.logger.exception('notify email failed')
                email_ok = False
        else:
            email_ok = False  # SMTP not configured: say so instead of leaving the user waiting
    if notify_webhook and _is_safe_url(notify_webhook):
        try:
            import requests as _req_n
            _req_n.post(notify_webhook, json={
                'event': 'scraping_finished',
                'results_count': results_count,
                'keywords': keywords,
                'format': notify_format,
                'results': (results or [])[:500],
            }, timeout=10, allow_redirects=False)  # a 307 would re-send the body to an unchecked host
        except Exception:
            pass
    if job_id is not None and email_ok is not None:
        with jobs_lock:
            if job_id in jobs:
                jobs[job_id]['notify_result'] = 'sent' if email_ok else 'failed'


# ─── Pages ───────────────────────────────────────────────────────────
@app.route('/healthz')
@limiter.exempt
def healthz():
    """Uptime probe: 200 when the app answers and the SQLite DB opens, 503 otherwise.
    Returns no details so it leaks nothing to the public."""
    try:
        conn = get_db()
        try:
            conn.execute('SELECT 1').fetchone()
        finally:
            conn.close()
        resp = jsonify(ok=True)
    except Exception:
        resp = jsonify(ok=False)
        resp.status_code = 503
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/')
def index():
    return render_template('index.html', enabled_platforms=enabled_platforms())


@app.route('/docs')
def docs():
    return render_template('docs.html')


@app.route('/privacy')
def privacy():
    return render_template('privacy.html')


@app.route(ADMIN_PATH)
def admin_login():
    if session.get('admin_auth'):
        return redirect(url_for('admin_dashboard'))
    return render_template('admin_login.html', error=None)


def _password_ok(pw, cfg):
    """Verify pw against the stored hash in config (set after a password reset),
    or against ADMIN_PASSWORD env var for fresh installs before any reset."""
    stored = cfg.get('admin_password', '')
    if stored:
        if stored.startswith(('pbkdf2:', 'scrypt:')):
            return check_password_hash(stored, pw)
        # Legacy plaintext in config - upgrade to hash on success.
        if hmac.compare_digest(pw, stored):
            cfg['admin_password'] = generate_password_hash(pw)
            save_config(cfg)
            return True
        return False
    # No hash in config yet - check the env var (initial deployment).
    env_pw = os.environ.get('ADMIN_PASSWORD', '')
    return bool(env_pw) and hmac.compare_digest(pw, env_pw)


@app.route(f'{ADMIN_PATH}/login', methods=['POST'])
@limiter.limit("5 per 15 minutes")
def admin_login_post():
    if not _csrf_ok():
        return render_template('admin_login.html', error='Invalid request. Refresh dan coba lagi.'), 403
    ip = get_client_ip()
    if _login_blocked(ip):
        return render_template('admin_login.html',
                               error='Terlalu banyak percobaan gagal. Coba lagi dalam 5 menit.'), 429
    pw = request.form.get('password', '')
    cfg = load_config()
    if pw and _password_ok(pw, cfg):
        _clear_login_fails(ip)
        session.permanent = True
        session['admin_auth'] = True
        session['pw_fp'] = _pw_fingerprint(cfg)
        return redirect(url_for('admin_dashboard'))
    _record_login_fail(ip)
    return render_template('admin_login.html', error='Password salah. Coba lagi.')


@app.route(f'{ADMIN_PATH}/dashboard')
def admin_dashboard():
    if not session.get('admin_auth'):
        return redirect(url_for('admin_login'))
    return render_template('admin.html', all_platforms=list(SCRAPERS.keys()))


def _token_ok(stored, token):
    return hmac.compare_digest(str(stored.get('token', '')), str(token))


def _pw_fingerprint(cfg=None):
    """Changes whenever the admin password changes, so older sessions stop working."""
    stored = (cfg or load_config()).get('admin_password', '') or os.environ.get('ADMIN_PASSWORD', '')
    return hashlib.sha256(stored.encode()).hexdigest()[:16]


@app.before_request
def _expire_stale_admin_session():
    if session.get('admin_auth') and session.get('pw_fp') != _pw_fingerprint():
        session.clear()


@app.route(f'{ADMIN_PATH}/reset-password')
def admin_reset_password():
    token = request.args.get('token', '')
    # Validate token exists and not expired
    cfg = load_config()
    stored = cfg.get('reset_token', {})
    valid = False
    if token and _token_ok(stored, token):
        issued = stored.get('issued_at', 0)
        valid = (time.time() - issued) < 3600  # 1 hour
    return render_template('reset_password.html', token=token, valid=valid)


@app.route(f'{ADMIN_PATH}/reset-password', methods=['POST'])
def admin_reset_password_post():
    if not _csrf_ok():
        return render_template('reset_password.html', token='', valid=False,
                               error='Invalid request. Refresh dan coba lagi.'), 403
    token = request.form.get('token', '')
    new_pw = request.form.get('password', '')
    confirm_pw = request.form.get('confirm_password', '')

    # Validate token
    cfg = load_config()
    stored = cfg.get('reset_token', {})
    if not (token and _token_ok(stored, token) and
            (time.time() - stored.get('issued_at', 0)) < 3600):
        return render_template('reset_password.html', token=token, valid=False,
                               error='Link reset tidak valid atau sudah kadaluarsa.')

    if not new_pw or len(new_pw) < 6:
        return render_template('reset_password.html', token=token, valid=True,
                               error='Password minimal 6 karakter.')
    if new_pw != confirm_pw:
        return render_template('reset_password.html', token=token, valid=True,
                               error='Password tidak cocok.')

    # Save new password (hashed) & clear token
    cfg['admin_password'] = generate_password_hash(new_pw)
    cfg.pop('reset_token', None)
    save_config(cfg)
    return render_template('reset_password.html', token='', valid=False, success=True)


@app.route('/api/forgot-password', methods=['POST'])
@limiter.limit("3 per hour")
def api_forgot_password():
    """Send reset email. Called from admin_login.html JS."""
    # Rate-limit: max 1 request per IP per 60s (blunts email spam / token churn)
    ip = get_client_ip()
    now = time.time()
    with _forgot_lock:
        if now - _forgot_hits.get(ip, 0) < 60:
            return jsonify({'ok': False, 'error': 'Terlalu sering. Coba lagi dalam 1 menit.'}), 429
        _forgot_hits[ip] = now

    cfg = load_config()
    email_cfg = cfg.get('email', {})
    sender = email_cfg.get('gmail_user', '').strip()
    app_pw = email_cfg.get('gmail_app_password', '').strip()
    recipient = email_cfg.get('reset_recipient', 'alivenata@gmail.com').strip()

    if not sender or not app_pw:
        return jsonify({'ok': False, 'error': 'Email belum dikonfigurasi (gmail_user + gmail_app_password di Settings)'}), 400

    # Generate token
    token = str(uuid.uuid4())
    cfg['reset_token'] = {'token': token, 'issued_at': time.time()}
    save_config(cfg)

    # Never build this from the request: Host/X-Forwarded-Host are client-controlled.
    reset_url = f"{PUBLIC_BASE_URL}{ADMIN_PATH}/reset-password?token={token}"

    try:
        subject = 'Reset Password - AlyxLabs Admin'
        body = f"""
<div style="font-family:system-ui,sans-serif;max-width:480px;margin:0 auto;padding:32px 24px">
  <div style="display:flex;align-items:center;gap:10px;margin-bottom:24px">
    <div style="width:36px;height:36px;border-radius:10px;background:linear-gradient(135deg,#6366f1,#8b5cf6);
      display:flex;align-items:center;justify-content:center;color:#fff;font-size:1.1rem;font-weight:700">A</div>
    <span style="font-weight:800;font-size:1.1rem;color:#6366f1">AlyxLabs Admin</span>
  </div>

  <h2 style="font-size:1.3rem;font-weight:700;color:#0f172a;margin:0 0 8px">Reset Password</h2>
  <p style="color:#64748b;font-size:.92rem;line-height:1.6;margin:0 0 24px">
    Kami menerima permintaan reset password untuk akun AlyxLabs Admin.<br>
    Klik tombol di bawah untuk membuat password baru.
  </p>

  <a href="{reset_url}" style="display:inline-block;padding:13px 28px;
    background:linear-gradient(135deg,#6366f1,#8b5cf6);color:#fff;text-decoration:none;
    border-radius:10px;font-weight:600;font-size:.95rem;
    box-shadow:0 4px 16px rgba(99,102,241,.35)">
    Reset Password Sekarang
  </a>

  <p style="color:#94a3b8;font-size:.78rem;margin-top:24px;line-height:1.6">
    Link ini berlaku selama <strong>1 jam</strong>.<br>
    Jika Anda tidak meminta reset password, abaikan email ini.<br><br>
    <a href="{reset_url}" style="color:#6366f1;word-break:break-all">{reset_url}</a>
  </p>

  <hr style="border:none;border-top:1px solid #e2e8f0;margin:20px 0">
  <p style="color:#cbd5e1;font-size:.75rem;margin:0">
    &copy; 2024-2026 AlyxLabs Scraper. Jangan balas email ini.
  </p>
</div>
"""
        _send_email_smtp(sender, app_pw, recipient, subject, body)
        return jsonify({'ok': True})
    except Exception:
        app.logger.exception('forgot-password email failed')
        cfg2 = load_config()
        cfg2.pop('reset_token', None)
        save_config(cfg2)
        return jsonify({'ok': False, 'error': 'Email gagal dikirim.'}), 500


@app.route(f'{ADMIN_PATH}/logout')
def admin_logout():
    session.pop('admin_auth', None)
    return redirect(url_for('admin_login'))


# ─── Scraper API ─────────────────────────────────────────────────────
MAX_KEYWORDS, MAX_LOCATIONS, MAX_INPUT_CHARS = 10, 5, 1000
_EMAIL_RE = re.compile(r'^[^@\s,;<>"]+@[^@\s,;<>"]+\.[^@\s,;<>"]+$')


def _no_notify_email():
    return not ((request.get_json(silent=True) or {}).get('notify_email') or '').strip()


@app.route('/api/start', methods=['POST'])
@limiter.limit("10 per minute")
# Jobs that send email go out through our SMTP account: keep them scarce per IP.
@limiter.limit("5 per hour", exempt_when=_no_notify_email)
def api_start():
    payload = request.json or {}
    keywords_text = payload.get('keywords', '').strip()
    location_raw  = payload.get('location', '').strip()
    platforms = payload.get('platforms', [])
    full_text = bool(payload.get('full_text', False))
    date_from = (payload.get('date_from') or '').strip() or None
    date_to = (payload.get('date_to') or '').strip() or None
    notify_email   = (payload.get('notify_email') or '').strip()[:254]
    notify_webhook = (payload.get('notify_webhook') or '').strip()
    notify_format  = (payload.get('notify_format') or 'csv').strip().lower()
    if notify_format not in ('csv', 'json', 'xlsx', 'md', 'ris', 'bibtex'):
        notify_format = 'csv'

    # Only allow platforms the admin has enabled
    _enabled = set(enabled_platforms())
    platforms = [p for p in platforms if p in _enabled]

    if not keywords_text or not platforms:
        return jsonify({'ok': False, 'error': 'Keywords and at least one platform required'}), 400
    if len(keywords_text) > MAX_INPUT_CHARS or len(location_raw) > MAX_INPUT_CHARS:
        return jsonify({'ok': False, 'error': f'Input terlalu panjang (maks {MAX_INPUT_CHARS} karakter)'}), 400
    if notify_email and not _EMAIL_RE.match(notify_email):
        return jsonify({'ok': False, 'error': 'Alamat email notifikasi tidak valid'}), 400

    keywords  = [k.strip() for k in keywords_text.split(',') if k.strip()]
    if not keywords:
        return jsonify({'ok': False, 'error': 'No valid keywords'}), 400

    # Multi-location: "Jakarta, Depok" → ['Jakarta', 'Depok']
    # Empty location → [''] (general, no location filter)
    locations = [l.strip() for l in location_raw.split(',') if l.strip()] if location_raw else ['']
    if len(keywords) > MAX_KEYWORDS or len(locations) > MAX_LOCATIONS:
        return jsonify({'ok': False,
                        'error': f'Maksimal {MAX_KEYWORDS} keyword dan {MAX_LOCATIONS} lokasi per job'}), 400

    if not _job_semaphore.acquire(blocking=False):
        return jsonify({'ok': False,
                        'error': 'Server sibuk. Maksimum 5 job berjalan bersamaan. Coba lagi nanti.'}), 429

    try:
        job_id = create_job_record()
        with jobs_lock:
            jobs[job_id]['keywords']  = keywords
            jobs[job_id]['locations'] = locations
            jobs[job_id]['location']  = location_raw
            jobs[job_id]['platforms'] = platforms
            jobs[job_id]['date_from']       = date_from
            jobs[job_id]['date_to']         = date_to
            jobs[job_id]['notify_email']    = notify_email
            jobs[job_id]['notify_webhook']  = notify_webhook
            jobs[job_id]['notify_format']   = notify_format
            cancel_token = secrets.token_urlsafe(24)
            jobs[job_id]['cancel_token']    = cancel_token

        ip = get_client_ip()
        ua = request.headers.get('User-Agent', '')

        t = Thread(target=run_scraper_job, args=(job_id, keywords, locations, platforms, ip, ua, full_text, date_from, date_to))
        t.daemon = True
        t.start()
    except Exception:
        _job_semaphore.release()
        raise

    return jsonify({'ok': True, 'job_id': job_id, 'cancel_token': cancel_token})


@app.route('/api/cancel/<job_id>', methods=['POST'])
def api_cancel(job_id):
    given = request.headers.get('X-Cancel-Token', '')
    with jobs_lock:
        rec = jobs.get(job_id)
        if not rec:
            return jsonify({'ok': False, 'error': 'Job not found'}), 404
        if not given or not hmac.compare_digest(given, rec.get('cancel_token', '')):
            return jsonify({'ok': False, 'error': 'Forbidden'}), 403
        rec['cancelled'] = True
    return jsonify({'ok': True})


@app.route('/api/status/<job_id>')
def api_status(job_id):
    with jobs_lock:
        rec = jobs.get(job_id)
        if not rec:
            return jsonify({'ok': False, 'error': 'Job not found'}), 404
        return jsonify({
            'ok': True,
            'status': rec['status'],
            'message': rec['message'],
            'count': len(rec.get('results', [])),
            'notify_result': rec.get('notify_result'),
        })


WIB = timezone(timedelta(hours=7))


def build_metadata(rec):
    """Collection provenance, for research/methodology documentation."""
    results = rec.get('results', [])
    per_source = dict(Counter(r.get('platform', '?') for r in results))
    fin = rec.get('finished_at') or rec.get('started_at')
    collected_at = (datetime.fromtimestamp(fin, WIB).strftime('%Y-%m-%d %H:%M:%S WIB')
                    if fin else '')
    duration = None
    if rec.get('finished_at') and rec.get('started_at'):
        duration = round(rec['finished_at'] - rec['started_at'], 1)
    return {
        'tool': 'AlyxLabs Scraper',
        'keywords': rec.get('keywords', []),
        'location': rec.get('location', ''),
        'date_range': ' s/d '.join(x for x in [rec.get('date_from'), rec.get('date_to')] if x),
        'sources': rec.get('platforms', []),
        'collected_at': collected_at,
        'duration_seconds': duration,
        'total_results': len(results),
        'per_source': per_source,
        'note': 'Snapshot koleksi; hasil scraping dapat berubah seiring waktu.',
    }


def _meta_rows(meta):
    """Ordered (label, value) pairs for the CSV/XLSX metadata block."""
    return [
        ('Tool', meta['tool']),
        ('Keyword', ', '.join(meta['keywords'])),
        ('Lokasi', meta['location'] or '-'),
        ('Rentang tanggal', meta.get('date_range') or '-'),
        ('Sumber', ', '.join(meta['sources'])),
        ('Waktu koleksi', meta['collected_at']),
        ('Durasi (detik)', meta['duration_seconds']),
        ('Total hasil', meta['total_results']),
        ('Per sumber', '; '.join(f'{k}: {v}' for k, v in meta['per_source'].items())),
        ('Catatan', meta['note']),
    ]


@app.route('/api/results/<job_id>')
def api_results(job_id):
    with jobs_lock:
        rec = jobs.get(job_id)
        if not rec:
            return jsonify({'ok': False, 'error': 'Job not found'}), 404
        return jsonify({'ok': True, 'results': rec['results'],
                        'metadata': build_metadata(rec)})


@app.route('/api/download/<job_id>/<fmt>')
def api_download(job_id, fmt):
    with jobs_lock:
        rec = jobs.get(job_id)
        if not rec:
            return "Job not found", 404
        data = rec.get('results', [])
        meta = build_metadata(rec)

    platform_filter = request.args.get('platform', '').strip()
    if platform_filter:
        data = [r for r in data if r.get('platform') == platform_filter]

    if not data:
        return "No data", 400

    df = pd.DataFrame(_spreadsheet_rows(data)) if fmt in ('csv', 'xlsx') else None
    stamp = job_id[:8]

    if fmt == 'csv':
        # Metadata as leading comment lines (parse with comment='#')
        header = ''.join(f'# {k}: {v}\n' for k, v in _meta_rows_safe(meta))
        buf = io.StringIO()
        df.to_csv(buf, index=False)
        content = header + buf.getvalue()
        return send_file(
            io.BytesIO(content.encode('utf-8-sig')),
            mimetype='text/csv', as_attachment=True,
            download_name=f'alyx_{stamp}.csv'
        )
    elif fmt == 'json':
        buf = io.BytesIO()
        buf.write(json.dumps({'metadata': meta, 'data': data},
                             ensure_ascii=False, indent=2).encode('utf-8'))
        buf.seek(0)
        return send_file(buf, mimetype='application/json', as_attachment=True,
                         download_name=f'alyx_{stamp}.json')
    elif fmt == 'xlsx':
        buf = io.BytesIO()
        meta_df = pd.DataFrame(_meta_rows_safe(meta), columns=['Field', 'Value'])
        with pd.ExcelWriter(buf, engine='openpyxl') as writer:
            meta_df.to_excel(writer, index=False, sheet_name='Metadata')
            df.to_excel(writer, index=False, sheet_name='Hasil')
        buf.seek(0)
        return send_file(buf,
                         mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                         as_attachment=True,
                         download_name=f'alyx_{stamp}.xlsx')
    elif fmt == 'md':
        lines = ['# Hasil Scraping - AlyxLabs', '']
        for k, v in _meta_rows(meta):
            lines.append(f'- **{k}:** {v}')
        lines += ['', '---', '']
        for i, r in enumerate(data, 1):
            lines.append(f"## {i}. {r.get('title', '')}")
            meta_line = f"**Platform:** {r.get('platform', '')}"
            if r.get('source'):
                meta_line += f" | **Sumber:** {r.get('source')}"
            if r.get('date'):
                meta_line += f" | **Tanggal:** {r.get('date')}"
            lines.append(meta_line)
            if r.get('url'):
                lines.append(f"URL: {r.get('url')}")
            lines.append('')
            if r.get('content'):
                lines.append(r.get('content'))
            if r.get('full_text'):
                lines += ['', '**Teks lengkap:**', '', r.get('full_text')]
            lines += ['', '---', '']
        content = '\n'.join(lines)
        return send_file(io.BytesIO(content.encode('utf-8')),
                         mimetype='text/markdown', as_attachment=True,
                         download_name=f'alyx_{stamp}.md')
    elif fmt == 'ris':
        # Academic platforms use JOUR type; news/other use NEWS
        academic = {'OpenAlex', 'Semantic Scholar'}
        lines = []
        for r in data:
            ty = 'JOUR' if r.get('platform', '') in academic else 'NEWS'
            lines.append(f'TY  - {ty}')
            if r.get('title'):
                lines.append(f"TI  - {_one_line(r['title'])}")
            if r.get('source'):
                lines.append(f"AU  - {_one_line(r['source'])}")
            # Year from the first 4 chars of date when available
            date_val = _one_line(r.get('date', '') or '')
            if date_val and len(date_val) >= 4 and date_val[:4].isdigit():
                lines.append(f'PY  - {date_val[:4]}')
            if date_val:
                lines.append(f'DA  - {date_val}')
            if r.get('url'):
                lines.append(f"UR  - {_one_line(r['url'])}")
            snippet = r.get('content') or r.get('full_text') or ''
            if snippet:
                # RIS abstract is single-line; collapse whitespace
                lines.append(f"AB  - {' '.join(snippet.split())[:500]}")
            lines.append('DP  - AlyxLabs Scraper')
            lines.append('ER  - ')
            lines.append('')
        content = '\n'.join(lines)
        return send_file(
            io.BytesIO(content.encode('utf-8')),
            mimetype='application/x-research-info-systems', as_attachment=True,
            download_name=f'alyx_{stamp}.ris'
        )
    elif fmt == 'bibtex':
        _BIB_ESCAPE = str.maketrans({
            '\\': '\\\\', '{': '\\{', '}': '\\}',
            '&': '\\&', '%': '\\%', '#': '\\#',
            '_': '\\_', '^': '\\^', '~': '\\~',
        })
        def bib_safe(s: str) -> str:
            return (s or '').translate(_BIB_ESCAPE)

        entries = []
        for i, r in enumerate(data, 1):
            # Build a clean key: alphanum only, lowercase
            raw_src = (r.get('source') or r.get('platform') or 'item').split()[0]
            key_base = ''.join(c for c in raw_src if c.isalnum()).lower() or 'item'
            key = f'{key_base}_{i}'

            date_val = r.get('date', '')
            year = date_val[:4] if date_val and len(date_val) >= 4 and date_val[:4].isdigit() else ''

            fields = [f'  title = {{{bib_safe(r.get("title", ""))}}}']
            if r.get('source'):
                fields.append(f'  author = {{{bib_safe(r["source"])}}}')
            if year:
                fields.append(f'  year = {{{year}}}')
            if r.get('url'):
                fields.append(f'  url = {{{_bib_url(r["url"])}}}')
            snippet = r.get('content') or r.get('full_text') or ''
            if snippet:
                short = ' '.join(snippet.split())[:400]
                fields.append(f'  abstract = {{{bib_safe(short)}}}')
            fields.append('  note = {Scraped via AlyxLabs Scraper}')

            entries.append('@article{' + key + ',\n' + ',\n'.join(fields) + '\n}')

        content = '\n\n'.join(entries) + '\n'
        return send_file(
            io.BytesIO(content.encode('utf-8')),
            mimetype='application/x-bibtex', as_attachment=True,
            download_name=f'alyx_{stamp}.bib'
        )
    return "Unsupported format", 400


# ─── Image Scraper API ───────────────────────────────────────────────
@app.route('/api/images/scrape-url', methods=['POST'])
@limiter.limit("20 per minute")
def api_images_scrape_url():
    payload = request.json or {}
    url = payload.get('url', '').strip()
    if not url:
        return jsonify({'ok': False, 'error': 'URL required'}), 400
    if not _is_safe_url(url):
        return jsonify({'ok': False, 'error': 'URL tidak diizinkan'}), 400

    ip = get_client_ip()
    ua = request.headers.get('User-Agent', '')
    start = time.time()

    scraper = ImageScraper()
    images = scraper.scrape_from_url(url, max_images=30)

    log_audit(session_id=str(uuid.uuid4()), action='image_scrape',
              keyword=url, platform='Image Scraper', results_count=len(images),
              duration_seconds=round(time.time() - start, 2), ip_address=ip, user_agent=ua)

    return jsonify({'ok': True, 'images': images})


@app.route('/api/images/search', methods=['POST'])
@limiter.limit("20 per minute")
def api_images_search():
    payload = request.json or {}
    query = payload.get('query', '').strip()
    if not query:
        return jsonify({'ok': False, 'error': 'Query required'}), 400

    ip = get_client_ip()
    ua = request.headers.get('User-Agent', '')
    start = time.time()

    scraper = ImageScraper()
    images = scraper.search_images(query, max_images=30)

    log_audit(session_id=str(uuid.uuid4()), action='image_search',
              keyword=query, platform='Image Scraper', results_count=len(images),
              duration_seconds=round(time.time() - start, 2), ip_address=ip, user_agent=ua)

    return jsonify({'ok': True, 'images': images})


@app.route('/api/images/related', methods=['POST'])
@limiter.limit("20 per minute")
def api_images_related():
    payload = request.json or {}
    image_url = payload.get('image_url', '').strip()
    if not image_url:
        return jsonify({'ok': False, 'error': 'Image URL required'}), 400
    if not _is_safe_url(image_url):
        return jsonify({'ok': False, 'error': 'URL tidak diizinkan'}), 400

    scraper = ImageScraper()
    images = scraper.find_related_images(image_url=image_url)
    return jsonify({'ok': True, 'images': images})


@app.route('/api/images/upload', methods=['POST'])
def api_images_upload():
    if not session.get('admin_auth'):
        return jsonify({'ok': False, 'error': 'Unauthorized'}), 401
    if 'file' not in request.files:
        return jsonify({'ok': False, 'error': 'No file uploaded'}), 400

    file = request.files['file']
    if not file.filename:
        return jsonify({'ok': False, 'error': 'No file selected'}), 400

    ip = get_client_ip()
    ua = request.headers.get('User-Agent', '')
    start = time.time()

    import base64
    data = file.read()
    b64 = base64.b64encode(data).decode('utf-8')
    content_type = file.content_type or 'image/jpeg'

    scraper = ImageScraper()
    vision_key = (load_config().get('api_keys', {}).get('google_vision', '').strip()
                  or os.environ.get('GOOGLE_VISION_KEY', '').strip())

    images = []
    method = 'filename'
    if vision_key:
        images = scraper.google_reverse_search(data, vision_key, max_images=30)
        if images:
            method = 'vision'
    if not images:
        # No Vision key or no visual match -> fall back to filename keyword search
        keywords = os.path.splitext(file.filename)[0].replace('-', ' ').replace('_', ' ')
        images = scraper.search_images(keywords, max_images=20)

    log_audit(session_id=str(uuid.uuid4()), action='image_upload',
              keyword=file.filename, platform='Image Scraper', results_count=len(images),
              duration_seconds=round(time.time() - start, 2), ip_address=ip, user_agent=ua)

    return jsonify({
        'ok': True,
        'method': method,
        'uploaded': {'data': b64, 'content_type': content_type, 'filename': file.filename},
        'related_images': images
    })


# ─── Ticker News API ──────────────────────────────────────────────────
_ticker_cache = {'items': [], 'ts': 0.0}
_TICKER_TTL = 900  # 15 minutes

def _fetch_ticker_news():
    import xml.etree.ElementTree as ET
    url = 'https://news.google.com/rss?hl=id&gl=ID&ceid=ID:id'
    try:
        r = _requests.get(url, timeout=8, headers={'User-Agent': 'Mozilla/5.0'})
        root = ET.fromstring(r.content)
        items = []
        for item in root.findall('./channel/item')[:20]:
            title_el = item.find('title')
            source_el = item.find('source')
            link_el = item.find('link')
            if title_el is None:
                continue
            raw = title_el.text or ''
            if ' - ' in raw:
                title, source = raw.rsplit(' - ', 1)
            else:
                title = raw
                source = source_el.text if source_el is not None else ''
            url = ''
            if link_el is not None and link_el.text:
                url = link_el.text.strip()
            elif source_el is not None:
                url = source_el.get('url', '')
            items.append({'title': title.strip(), 'source': source.strip(), 'url': url})
        return items
    except Exception:
        return []

@app.route('/api/ticker-news')
def api_ticker_news():
    global _ticker_cache
    now = time.time()
    if now - _ticker_cache['ts'] > _TICKER_TTL or not _ticker_cache['items']:
        items = _fetch_ticker_news()
        if items:
            _ticker_cache = {'items': items, 'ts': now}
    return jsonify(_ticker_cache['items'])


# ─── Feedback API ─────────────────────────────────────────────────────
@app.route('/api/feedback', methods=['POST'])
@limiter.limit("5 per hour")
def api_submit_feedback():
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()[:80]
    email = (data.get('email') or '').strip()[:120]
    type_ = data.get('type', 'saran')
    message = (data.get('message') or '').strip()[:2000]
    if type_ not in ('saran', 'kritik', 'bug', 'lainnya'):
        type_ = 'saran'
    if not message:
        return jsonify({'ok': False, 'error': 'Pesan tidak boleh kosong'}), 400
    ip = get_client_ip()
    submit_feedback(name, email, type_, message, ip)
    return jsonify({'ok': True})


@app.route('/api/admin/feedback')
def api_admin_feedback():
    if not session.get('admin_auth'):
        return jsonify({'error': 'unauthorized'}), 401
    status_filter = request.args.get('status')
    rows = get_feedback(limit=500, status_filter=status_filter or None)
    return jsonify(rows)


@app.route('/api/admin/feedback/<int:fid>/status', methods=['POST'])
def api_admin_feedback_status(fid):
    if not session.get('admin_auth'):
        return jsonify({'error': 'unauthorized'}), 401
    data = request.get_json(silent=True) or {}
    status = data.get('status', 'dibaca')
    if status not in ('baru', 'dibaca', 'ditindaklanjuti'):
        return jsonify({'error': 'invalid status'}), 400
    update_feedback_status(fid, status)
    return jsonify({'ok': True})


# ─── Admin API ────────────────────────────────────────────────────────
@app.route('/api/admin/logs')
def api_admin_logs():
    if not session.get('admin_auth'):
        return jsonify({'ok': False, 'error': 'Unauthorized'}), 401

    try:
        limit = min(int(request.args.get('limit', 100)), 500)
    except (ValueError, TypeError):
        limit = 100
    try:
        offset = int(request.args.get('offset', 0))
    except (ValueError, TypeError):
        offset = 0
    action = request.args.get('action')
    date_from = request.args.get('date_from')
    date_to = request.args.get('date_to')

    logs = get_audit_logs(limit=limit, offset=offset, action_filter=action,
                          date_from=date_from, date_to=date_to)
    return jsonify({'ok': True, 'logs': logs, 'count': len(logs)})


@app.route('/api/admin/stats')
def api_admin_stats():
    if not session.get('admin_auth'):
        return jsonify({'ok': False, 'error': 'Unauthorized'}), 401

    period = request.args.get('period', 'daily')
    try:
        days = max(1, min(int(request.args.get('days', 90)), 3650))
    except (TypeError, ValueError):
        days = 90

    usage = get_usage_stats(period=period, days=days)
    keywords = get_top_keywords(days=days)
    platforms = get_top_platforms(days=days)
    summary = get_summary_stats()

    return jsonify({
        'ok': True,
        'usage': usage,
        'top_keywords': keywords,
        'top_platforms': platforms,
        'summary': summary
    })


# ─── Settings API ─────────────────────────────────────────────────────
@app.route('/api/admin/settings', methods=['GET'])
def api_admin_settings_get():
    if not session.get('admin_auth'):
        return jsonify({'ok': False, 'error': 'Unauthorized'}), 401
    cfg = load_config()
    em = cfg.get('email', {})
    ak = cfg.get('api_keys', {})
    public = {k: v for k, v in cfg.items()
              if k not in ('admin_password', 'reset_token', 'twitter', 'reddit', 'instagram')}
    return jsonify({'ok': True, 'config': {
        **public,
        'email': {**em, 'gmail_app_password': '***' if em.get('gmail_app_password') else ''},
        'api_keys': {k: ('***' if v else '') for k, v in ak.items()},
    }})


@app.route('/api/admin/settings', methods=['POST'])
def api_admin_settings_post():
    if not session.get('admin_auth'):
        return jsonify({'ok': False, 'error': 'Unauthorized'}), 401
    data = request.json or {}
    cfg = load_config()
    # The GET handler sends secrets as '***'; a value that is only asterisks means "unchanged".
    def _is_mask(v):
        return bool(v) and set(str(v).strip()) <= {'*'}
    if 'email' in data:
        em = data['email']
        new_pw = em.get('gmail_app_password', '')
        if _is_mask(new_pw):
            new_pw = cfg.get('email', {}).get('gmail_app_password', '')
        cfg['email'] = {
            'gmail_user':         em.get('gmail_user', '').strip(),
            'reset_recipient':    em.get('reset_recipient', 'alivenata@gmail.com').strip(),
            'gmail_app_password': new_pw,
            # smtp_host/smtp_port support non-Gmail SMTP (e.g. cPanel hosting).
            # Key names gmail_user/gmail_app_password kept for backwards compatibility.
            'smtp_host': em.get('smtp_host', 'smtp.gmail.com').strip() or 'smtp.gmail.com',
            'smtp_port': int(em.get('smtp_port', 465) or 465),
        }
    if 'api_keys' in data:
        ak = data['api_keys']
        cfg.setdefault('api_keys', {})
        for k in ('semantic_scholar', 'youtube', 'google_vision'):
            if k in ak and not _is_mask(ak[k]):
                cfg['api_keys'][k] = ak[k].strip()
    if 'platforms_disabled' in data:
        cfg['platforms_disabled'] = [p for p in (data.get('platforms_disabled') or []) if p in SCRAPERS]
    save_config(cfg)
    return jsonify({'ok': True})


@app.route('/api/admin/test-email', methods=['POST'])
def api_admin_test_email():
    if not session.get('admin_auth'):
        return jsonify({'ok': False, 'error': 'Unauthorized'}), 401
    cfg = load_config()
    em = cfg.get('email', {})
    sender = em.get('gmail_user', '').strip()
    app_pw = em.get('gmail_app_password', '').strip()
    recipient = em.get('reset_recipient', 'alivenata@gmail.com').strip()
    if not sender or not app_pw:
        return jsonify({'ok': False, 'error': 'Email config belum diisi (gmail_user + gmail_app_password di Settings)'}), 400
    try:
        _send_email_smtp(
            sender, app_pw, recipient,
            'Test Email - AlyxLabs Admin',
            f'<p>Konfigurasi email AlyxLabs berhasil! Pengirim: <strong>{sender}</strong></p>'
        )
        return jsonify({'ok': True, 'recipient': recipient})
    except Exception as e:
        # SMTP errors can echo server banners and the login name; keep details in the log.
        app.logger.exception('test email failed')
        return jsonify({'ok': False, 'error': f'Email gagal dikirim ({type(e).__name__}). Cek log server.'}), 500


@app.route('/api/admin/rss-health', methods=['POST'])
def api_admin_rss_health():
    """Check reachability of all ID RSS feeds. Returns status + latency per feed."""
    if not session.get('admin_auth'):
        return jsonify({'ok': False, 'error': 'Unauthorized'}), 401

    from scraper import NewsSitesScraper, KompasScraper, Liputan6Scraper
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import requests as _req

    def check_feed(name, url):
        t0 = time.time()
        try:
            resp = _req.head(url, timeout=8, allow_redirects=True,
                             headers={'User-Agent': 'Mozilla/5.0 (feed-health-check)'})
            if resp.status_code >= 400:
                resp = _req.get(url, timeout=8, stream=True,
                                headers={'User-Agent': 'Mozilla/5.0 (feed-health-check)'})
                resp.close()
            latency = round((time.time() - t0) * 1000)
            ok = resp.status_code < 400
            return {'name': name, 'url': url, 'ok': ok,
                    'status_code': resp.status_code, 'latency_ms': latency, 'error': ''}
        except Exception as e:
            latency = round((time.time() - t0) * 1000)
            return {'name': name, 'url': url, 'ok': False,
                    'status_code': None, 'latency_ms': latency, 'error': str(e)[:120]}

    from urllib.parse import quote_plus as _qp
    feeds = list(NewsSitesScraper.ID_RSS) + [
        ('Kompas', KompasScraper.GNEWS_BASE + _qp('berita site:kompas.com')),
        ('Liputan6', Liputan6Scraper.GNEWS_BASE + _qp('berita site:liputan6.com')),
    ]
    results = [None] * len(feeds)
    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = {pool.submit(check_feed, name, url): i
                   for i, (name, url) in enumerate(feeds)}
        for fut in as_completed(futures):
            results[futures[fut]] = fut.result()

    ok_count = sum(1 for r in results if r and r['ok'])
    return jsonify({'ok': True, 'feeds': results,
                    'summary': {'total': len(results), 'healthy': ok_count}})


@app.route('/api/admin/test-scraper', methods=['POST'])
def api_admin_test_scraper():
    """Quick-test a single platform with a keyword. Returns count + sample."""
    if not session.get('admin_auth'):
        return jsonify({'ok': False, 'error': 'Unauthorized'}), 401

    data = request.json or {}
    platform = data.get('platform', '')
    keyword  = data.get('keyword', 'indonesia').strip()

    from scraper import SCRAPERS
    scraper_cls = SCRAPERS.get(platform)
    if not scraper_cls:
        return jsonify({'ok': False, 'error': f'Unknown platform: {platform}'}), 400

    log_msgs = []
    def cb(msg): log_msgs.append(msg)

    try:
        scraper = scraper_cls(gui_callback=cb)
        results = scraper.scrape(keyword, '', max_results=5)
        return jsonify({
            'ok': True,
            'platform': platform,
            'keyword': keyword,
            'count': len(results),
            'log': log_msgs,
            'sample': results[:3],
        })
    except Exception as e:
        # Admin-only diagnostics tool: the message is the point, but cap its size.
        app.logger.exception('test-scraper %s failed', platform)
        return jsonify({'ok': False, 'error': str(e)[:300], 'log': log_msgs}), 500


if __name__ == "__main__":
    # Local dev runs over http, so the Secure cookie flag would drop the session.
    app.config['SESSION_COOKIE_SECURE'] = False
    debug = os.environ.get('FLASK_DEBUG', '0') == '1'
    print("\n  AlyxLabs Scraper running at http://localhost:5000\n")
    app.run(host="0.0.0.0", port=5000, debug=debug)
