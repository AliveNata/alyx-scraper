# Security Hardening Plan

## Context untuk eksekutor baru

- App: Flask scraper LIVE di `scraper.alyxlabs.tech`
- VPS: `root@187.77.157.107`, path `/opt/alyx-scraper`
- Service: `systemd` system-level, nama `alyx-scraper`, gunicorn port 8001
- Deploy: `git pull` di VPS lalu `systemctl restart alyx-scraper` (TANPA `--user`, TANPA `chown`)
- Repo lokal: `C:\Users\RATAMATE\Downloads\Alivyx\Alyx_scraper`
- Python: `python` atau `py` (bukan `python3`)
- Semua task ini INDEPENDENT satu sama lain kecuali Task 2 (butuh `utils.py` dulu)

Source: Miruku audit (Desember 2026)

## Status (13-Des-2026)

- Putaran 1 SELESAI di repo lokal, dites di salinan VPS: S-1..S-10 semua dikerjakan (S-6 dan S-9 tidak jadi ditunda), plus `threads_lib.py` masuk repo, `curl_cffi` di requirements, file sisa PythonAnywhere masuk `.gitignore`.
- Putaran 1 DEPLOYED 13-Des (commit 610d79f), `threads_lib.py` lama di VPS dipindah ke `/root/threads_lib.py.bak`, `config.json` sudah chmod 600.
- Putaran 2: CSP dicek di `/`, `/docs`, `/admin` (login page) - semua resource di dalam policy, tidak ada fetch ke domain luar. Header diganti jadi `Content-Security-Policy` (enforce). Perlu commit + deploy.
- Putaran 2 DEPLOYED 13-Des (commit ed6165c), CSP enforce. Diverifikasi live: halaman utama, docs, dashboard admin (Chart.js lolos SRI+CSP), tab Settings/Feedback 200, POST admin via halaman 200 dan tanpa header 403. SELESAI.
- Rapih-rapih (siap di lokal, belum deploy): hapus 23 fungsi mati di admin.js (Twitter/Nitter/twikit, Instagram, Reddit OAuth, saver key lama, loadPlatformStatus), dropdown Scraper Diagnostics diisi dari SCRAPERS via Jinja, backend buang cabang settings `twitter`/`reddit` + _DEFAULT_CONFIG Nitter, GET /api/admin/settings tidak lagi mengirim admin_password/reset_token/twitter/reddit/instagram.
- Nginx: hapus 3 `add_header` di /etc/nginx/sites-available/alyx-scraper (dobel dengan app). Perintah dijalankan user.

## Findings

| ID | Severity | Area | File | Line |
|----|----------|------|------|------|
| S-1 | HIGH | HTTP security headers missing | app.py | - |
| S-2 | MEDIUM | SSRF via webhook DNS rebinding | app.py | 143, 675 |
| S-3 | MEDIUM | fetch_full_text follows redirects without SSRF guard | scraper.py | 1331 |
| S-4 | LOW | Password reset URL uses wrong path (404) | app.py | 835 |
| S-5 | LOW | SMTP error details leaked to unauthenticated caller | app.py | 879 |
| S-6 | LOW | Unauthenticated job cancellation | app.py | 950 |
| S-7 | LOW | notify_email_addr exposed in unauthenticated status response | app.py | 971 |
| S-8 | LOW | Admin JSON POST endpoints: CSRF check skips JSON body | app.py | 59 |
| S-9 | INFO | CDN resources without SRI hashes | base.html, admin.html | - |
| S-10 | INFO | requirements.txt pins outdated (CVE-2024-49766, CVE-2024-49767) | requirements.txt | - |

---

## Task Breakdown

### Task 1 - HTTP security headers (S-1) [HIGH]
**Owner:** Kobayashi  
**File:** `app.py`  

Add `@app.after_request` hook after the `limiter` setup:

```python
@app.after_request
def set_security_headers(response):
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    response.headers['Content-Security-Policy'] = (
        "default-src 'self'; "
        "script-src 'self' cdn.jsdelivr.net 'unsafe-inline'; "
        "style-src 'self' cdn.jsdelivr.net fonts.googleapis.com 'unsafe-inline'; "
        "font-src 'self' fonts.gstatic.com cdn.jsdelivr.net; "
        "img-src 'self' data: *; "
        "connect-src 'self';"
    )
    return response
```

**Acceptance criteria:** `curl -I https://scraper.alyxlabs.tech/` returns all 4 headers.

---

### Task 2 - SSRF: DNS rebinding fix (S-2, S-3) [MEDIUM]
**Owner:** Kobayashi  
**File:** `app.py` (fix `_is_safe_url`), `scraper.py` (apply guard to `fetch_full_text`)  

Fix `_is_safe_url` at `app.py:143` - resolve hostname at validation time:

```python
def _is_safe_url(url: str) -> bool:
    import socket
    from urllib.parse import urlparse
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ('http', 'https'):
            return False
        host = parsed.hostname or ''
        if not host:
            return False
        if host.lower() in ('localhost', '0.0.0.0'):
            return False
        # Check IP literals
        try:
            addr = ipaddress.ip_address(host)
            if addr.is_loopback or addr.is_private or addr.is_link_local or addr.is_reserved:
                return False
        except ValueError:
            pass
        # Resolve hostname and check resolved IPs (DNS rebinding fix)
        try:
            results = socket.getaddrinfo(host, None)
            for _, _, _, _, sockaddr in results:
                addr = ipaddress.ip_address(sockaddr[0])
                if addr.is_loopback or addr.is_private or addr.is_link_local or addr.is_reserved:
                    return False
        except (socket.gaierror, ValueError):
            return False
        return True
    except Exception:
        return False
```

In `scraper.py`, add guard at the top of `fetch_full_text`:

```python
def fetch_full_text(url, timeout=12):
    from app import _is_safe_url
    if not url or not _is_safe_url(url):
        return ''
    ...
```

Note: circular import risk - move `_is_safe_url` to a shared `utils.py` module that both `app.py` and `scraper.py` import.

**Acceptance criteria:** `_is_safe_url("http://metadata.google.internal")` returns `False`. `fetch_full_text("http://10.0.0.1/secret")` returns `''`.

---

### Task 3 - Password reset URL bug (S-4) [LOW]
**Owner:** Kobayashi  
**File:** `app.py:835`  

Change:
```python
reset_url = f"{host}/alyx-control-panel/reset-password?token={token}"
```
To:
```python
reset_url = f"{host}/admin/reset-password?token={token}"
```

**Acceptance criteria:** password reset email contains a link that resolves to a real page.

---

### Task 4 - SMTP error masking (S-5) [LOW]
**Owner:** Kobayashi  
**File:** `app.py:879`  

Change:
```python
return jsonify({'ok': False, 'error': str(e)[:200]}), 500
```
To:
```python
app.logger.exception('SMTP error in forgot-password')
return jsonify({'ok': False, 'error': 'Email gagal dikirim.'}), 500
```

**Acceptance criteria:** SMTP failure returns generic message, full error only in server logs.

---

### Task 5 - Remove email from unauthenticated status (S-7) [LOW]
**Owner:** Kobayashi  
**File:** `app.py:971`  

Remove `notify_email_addr` from `/api/status/<job_id>` response. The browser already knows the address it submitted.

---

### Task 6 - Add X-Requested-With check on admin JSON endpoints (S-8) [LOW]
**Owner:** Kobayashi  
**File:** `app.py` - all `/api/admin/*` POST routes  

Add helper:
```python
def _xhr_ok():
    return request.headers.get('X-Requested-With') == 'XMLHttpRequest'
```

Apply at top of each admin POST handler. Ensure `admin.js` sets the header on all AJAX calls.

---

### Task 7 - Update requirements.txt pins (S-10) [INFO]
**Owner:** Kobayashi  
**File:** `requirements.txt`  

Update:
```
Flask>=3.1.3
Werkzeug>=3.1.8
```

Deploy: `pip install -r requirements.txt --upgrade` on VPS, restart service.

---

## Deferred (not in this sprint)

- **S-6** (unauthenticated cancel): needs session-scoped job ownership, minor UX impact, low exploit probability (UUID4 job IDs).
- **S-9** (SRI hashes): requires pinning CDN versions; deferred to next CDN upgrade.

## Deploy order

1. Task 7 (requirements) - no code change, fastest
2. Task 1 (security headers) - standalone, no dependencies
3. Task 2 (SSRF fix) - requires utils.py extraction
4. Tasks 3, 4, 5, 6 - independent, can be done together
