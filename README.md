# AlyxLabs Scraper

Alat riset untuk mengumpulkan berita, jurnal, forum, dan media sosial dari 17 platform dalam satu pencarian. Hasilnya bisa diekspor ke CSV, XLSX, JSON, Markdown, RIS, dan BibTeX, lengkap dengan sitasi dan catatan koleksi untuk bab Metodologi. Gratis, tanpa akun.

**Live:** https://scraper.alyxlabs.tech
**Kebijakan privasi:** https://scraper.alyxlabs.tech/privacy

---

## Sumber yang Didukung (17)

| Sumber | Kategori | Metode | API key |
|--------|----------|--------|---------|
| Google News | Berita | RSS feed | - |
| News Sites | Berita | Bing News RSS + feed RSS media Indonesia | - |
| GDELT | Berita | DOC 2.0 API (berita global, historis), coba ulang otomatis saat dibatasi | - |
| Kompas | Berita | RSS feed + pencarian situs | - |
| Liputan6 | Berita | RSS feed + pencarian situs | - |
| OpenAlex | Jurnal/Paper | Works API (judul, penulis, abstrak, DOI) | - |
| Semantic Scholar | Jurnal/Paper | Graph API | Opsional (rate limit lebih tinggi) |
| arXiv | Jurnal/Paper | Atom API (preprint) | - |
| Crossref | Jurnal/Paper | REST API (metadata DOI) | - |
| Wikipedia | Referensi | MediaWiki API (id.wikipedia) | - |
| YouTube | Video | Data API v3 | Wajib |
| Kaskus | Forum | API pencarian Kaskus (konten aman), cadangan DuckDuckGo/Google | - |
| GitHub | Kode | Search API v3 (repositori publik) | - |
| Reddit | Sosial | Layanan perantara, filter subreddit lewat Lokasi `r/nama` | - |
| Threads | Sosial | Browser emulation (curl_cffi) | - |
| Twitter/X | Sosial | Layanan perantara (API) | Wajib |
| TikTok | Sosial | Layanan perantara (API) | Wajib |

Setiap platform bisa dinyalakan atau dimatikan dari Admin Dashboard.

## API Keys

Semua key diisi di Admin, menu Settings, dan disimpan di `config.json` (tidak ikut ke repo).

| Key | Fungsi | Wajib |
|-----|--------|-------|
| YouTube Data API v3 | Pencarian video YouTube | Untuk YouTube |
| Layanan perantara Twitter/X | Pencarian tweet | Untuk Twitter/X |
| Layanan perantara TikTok | Pencarian TikTok | Untuk TikTok |
| Google Cloud Vision | Reverse image search (upload) | Tidak, tanpa key upload mencari lewat nama file |
| Semantic Scholar | Rate limit lebih tinggi | Tidak |
| Layanan AI (LLM) | Ringkasan otomatis hasil scraping (bagian Analisis AI) di email notifikasi | Tidak, email tetap terkirim tanpa bagian ini |

Key YouTube dibatasi per alamat IP di Google Cloud. Kalau server punya IPv4 dan IPv6, daftarkan keduanya, karena koneksi ke Google bisa keluar lewat IPv6.

---

## Fitur

- 17 sumber dalam empat grup: berita, akademik, sosial, dan tools
- Sitasi otomatis APA 7 dan format Mendikbud, salin dengan satu klik
- Teks lengkap artikel berita lewat trafilatura (opsional)
- Filter rentang tanggal untuk semua platform, filter relevansi, dan deduplikasi lintas sumber
- Catatan koleksi (kata kunci, sumber, waktu WIB) yang ikut di semua format export
- Analisis kata terbanyak dan distribusi waktu
- Image Scraper: cari gambar, scrape gambar dari URL, upload untuk reverse search
- Notifikasi email (dengan lampiran dan Analisis AI) atau webhook saat job selesai
- Dua bahasa (Indonesia, Inggris), tema terang dan gelap, tampilan HP dan tablet
- Admin Dashboard: nyala/mati platform, API key, log audit, statistik pemakaian, masukan pengguna

---

## Keamanan dan Operasional

- Content-Security-Policy tanpa `unsafe-inline` untuk script, SRI untuk aset CDN, header keamanan standar
- Proteksi CSRF untuk API admin, password admin di-hash, sesi admin kedaluwarsa saat password diganti
- Guard SSRF dengan cek DNS di setiap redirect (scrape gambar dan webhook)
- Rate limit per IP lewat flask-limiter
- Di server produksi, user aplikasi diblokir firewall dari alamat localhost dan jaringan privat
- `GET /healthz` mengembalikan `{"ok": true}` (200) kalau database bisa dibaca, `503` kalau tidak. Dipakai untuk uptime monitor
- Retensi data: setelah 90 hari, IP di log pemakaian diganti kode samaran (HMAC dari `SECRET_KEY`) dan user agent dihapus. IP di masukan dihapus setelah 90 hari, masukan yang sudah ditanggapi dihapus setelah 1 tahun. Berjalan otomatis sekali sehari (`purge_personal_data` di `database.py`)
- `deploy/scraper-backup.sh` membackup `alivyx.db` dan `config.json` setiap hari, disimpan 14 hari. Cara restore ada di header script

---

## Changelog

### v3.1.0 - Des 2026

**Platform baru:** GitHub, Reddit, Threads, Twitter/X, TikTok. Total 17 platform.

**Perbaikan sumber:**
- Kaskus kembali memberi hasil lewat API pencarian Kaskus sendiri. DuckDuckGo dan Google memblokir IP server, jadi keduanya tinggal sebagai cadangan
- GDELT mencoba ulang hingga 3 kali saat server GDELT mengembalikan 429, dengan pesan status yang jelas kalau tetap gagal
- YouTube kembali jalan setelah pembatasan key diganti dari HTTP referrer ke alamat IP server

**Keamanan:**
- Content-Security-Policy ketat, SRI, guard SSRF, proteksi CSRF admin, sesi admin kedaluwarsa saat password diganti
- Escape data hasil scraping di tampilan dan export (termasuk formula spreadsheet)
- Firewall egress untuk user aplikasi di server
- Dependensi rentan diperbarui (Flask, Werkzeug, requests, urllib3, soupsieve, lxml_html_clean); audit OSV 0 temuan

**Tampilan:**
- Redesign tanpa glassmorphism, gradient, dan glow; chip platform dikelompokkan
- Tampilan HP dan tablet untuk halaman utama, docs, login, reset password, dan admin
- Footer baru, OG image dan meta untuk 17 platform
- Versi aset otomatis (`?v=` dari waktu ubah file) supaya browser tidak memakai CSS/JS lama

**Baru:** halaman Kebijakan Privasi (`/privacy`), retensi data otomatis 90 hari untuk IP dan user agent, endpoint `/healthz`, backup harian.

### v3.0.1 - Okt 2026 (Email & kualitas hasil)

**Email notifikasi:**
- Logo di email sekarang pakai hosted PNG (`/static/brand_email.png`) - fix blank/pecah di Gmail
- Label "Rentang tanggal konten" diganti "Rentang tanggal publikasi artikel"
- Tambah section **Analisis AI** (Insight, Rekomendasi, Kesimpulan); email tetap terkirim normal jika layanan AI tidak tersedia

**Kualitas hasil scraping:**
- **Filter relevansi** - artikel dari sumber tier-2 (Kompas, Liputan6, News Sites) wajib mengandung token keyword di judul/konten; sumber terpercaya (Google News, GDELT, YouTube, jurnal) bypass filter
- **Filter tanggal post-processing** - `date_from`/`date_to` sekarang berlaku ke semua platform (sebelumnya hanya GDELT & jurnal); artikel tanpa tanggal tetap dipertahankan

**UI:**
- Toast notifikasi pindah ke kanan atas, slide-in dari kanan, loader bar 5 detik, auto-dismiss
- Hint filter tanggal dipindah ke bawah kedua field tanggal (full-width, tidak terpotong)
- Teks hint diupdate: "Filter diterapkan ke semua hasil. Kosongkan untuk ambil semua tanggal."

**API keys:**
- Tambah field API key untuk Analisis AI di `api_keys` config (Admin -> Settings)

### v3.0.0 - Sep 2026 (Fokus riset)

- **Rebrand** ke AlyxLabs (logo + favicon baru)
- **Sumber dirombak** jadi fokus riset: hapus Reddit (termasuk API resmi v2.1.0) + sosial (Twitter/IG/FB/Threads) + Quora; tambah **GDELT, YouTube, Wikipedia, OpenAlex, Semantic Scholar, arXiv, Crossref, Kompas, Liputan6** (total 12)
- **Teks lengkap artikel** (opt-in, trafilatura) untuk berita
- **Filter rentang tanggal** (GDELT + jurnal), **dedup** lintas-sumber
- **Catatan Koleksi + Salin sitasi**; metadata ikut di semua export
- **Export Markdown** (dropdown format + tombol download)
- **Analisis** kata terbanyak & **timeline** (panel collapsible)
- **Admin**: toggle nyala/mati platform, kunci API (Vision, Semantic Scholar, YouTube)
- Bug fix: relevansi hasil forum, filter tanggal audit, statistik platform, dedup

### v2.1.0 - Sep 2026 (Security hardening)

- Auth admin pindah ke **session-only** - tidak ada lagi `ADMIN_KEY` yang lewat di URL (`?key=`) atau disuntik ke HTML
- Password admin sekarang **di-hash** (werkzeug), bukan plaintext. Password plaintext lama otomatis di-upgrade ke hash saat login berikutnya
- **Endpoint `pip install` dari UI dihapus** - jalur RCE, install dependency lewat SSH saja
- Session admin punya **timeout 8 jam** (auto-logout)
- Rate-limit di `/api/forgot-password` (maks 1 request per IP per menit)
- `SECRET_KEY` & password admin wajib di-set lewat environment / config (lihat Setup)

**New:**
- Reverse image search asli untuk fitur upload via **Google Cloud Vision** (Web Detection). Set API key di Admin -> Settings -> Reverse Image Search. Tanpa key, upload jatuh ke pencarian nama file. Gratis s/d 1.000 request/bulan.
- Reddit via **API resmi (OAuth application-only)**. Set client_id + client_secret (script app) di Admin -> Settings -> Reddit API. Tanpa kredensial, jatuh ke metode scraping lama. Lebih stabil karena tidak kena blok IP.

**Bug fixes:**
- Statistik platform di admin dashboard sekarang dihitung per-platform (dulu string gabungan ke-`GROUP BY` utuh)
- Perbandingan QoQ dikelompokkan per kuartal beneran (dulu identik dengan bulanan)
- Filter `date_to` di audit log inklusif sampai akhir hari (dulu kelewat 1 hari)
- Simpan Settings tidak lagi menghapus username Twitter yang tersimpan
- Fitur upload gambar dilabel ulang "Upload & Cari" (mencari via nama file, bukan reverse image)
- Job scraper lama dibersihkan dari memori (cegah kebocoran memori)
- Hapus `analytics.py` (Streamlit lama yang sudah tidak terpakai) & `Procfile.txt`

### v2.0.0 - Mei 2026

**New Features:**
- UI/UX revamp total dengan desain modern berbasis glassmorphism
- Direct scraping dari Reddit (JSON API), Kaskus (HTML), X/Twitter (Nitter/twikit), Facebook (facebook-scraper), Threads, Quora, Instagram (instaloader)
- Image Scraper - cari gambar, scrape dari URL, upload & cari gambar mirip
- Related image search - temukan gambar serupa dari gambar yang dipilih
- Admin dashboard tersembunyi (`/alyx-control-panel`) dengan login & password
- Chart.js line chart usage by date
- Perbandingan WoW, MoM, QoQ, YoY di admin dashboard
- Light/Dark theme toggle (light sebagai default)
- Bilingual Indonesia/English dengan toggle bendera
- News Sites scraping worldwide termasuk Indonesia (Detik, Kompas, CNN, BBC, Reuters)
- Halaman Docs dengan sidebar navigasi, changelog, dan fitur baru
- Footer dengan link docs, repo GitHub, dan Saweria
- SQLite audit logging (IP, keyword, platform, durasi, lokasi) untuk semua aktivitas
- Forgot password via email (yagmail + Gmail App Password)
- Session-based Instagram login via Session ID atau password
- Twitter login via Auth Token (cookie) atau username/password (twikit)
- Multi-lokasi input - bisa isi lebih dari satu kota sekaligus
- Admin panel: platform status checker, test scraper per-platform, pip install dari UI

**Improvements:**
- Arsitektur backend direfactor ke modular (scraper.py, database.py, image_scraper_module.py)
- WSGI entry point (`wsgi.py`) untuk PythonAnywhere
- `.gitignore` yang proper - credentials & session files tidak ikut ke repo

### v1.0.0 - 2024

- Initial release sebagai Pet Scraper
- Google News RSS scraping
- Bing News scraping
- Forum & social media scraping via Google search
- Export ke Excel, CSV, JSON
- Flask web interface

---

## Setup Lokal

Butuh Python 3.10 atau lebih baru.

```bash
git clone https://github.com/AliveNata/alyx-scraper.git
cd alyx-scraper

python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp config.example.json config.json
# Isi admin_password di config.json (boleh plaintext, otomatis di-hash saat login pertama).
# API key diisi belakangan lewat Admin -> Settings.

export SECRET_KEY=$(python -c "import secrets; print(secrets.token_hex(32))")   # Windows: set SECRET_KEY=...
python app.py
```

Buka **http://localhost:5000**. Admin ada di `/alyx-control-panel`.

### Environment variables

| Var | Wajib | Fungsi |
|-----|-------|--------|
| `SECRET_KEY` | Ya | Kunci penanda cookie sesi. Aplikasi tidak mau jalan tanpa variabel ini. Pakai nilai acak panjang. |

### Produksi

Live di VPS: gunicorn (`127.0.0.1:8001`) di belakang nginx, dikelola systemd (`alyx-scraper`), berjalan sebagai user tanpa hak root. Update:

```bash
cd /opt/alyx-scraper && git pull && systemctl restart alyx-scraper
```

Kalau `requirements.txt` berubah, jalankan juga `venv/bin/pip install -r requirements.txt` sebelum restart.

---

## Dependensi Utama

| Lib | Fungsi |
|-----|--------|
| Flask, Werkzeug | Web framework, hashing password admin |
| gunicorn | WSGI server produksi |
| flask-limiter | Rate limit per IP |
| requests, beautifulsoup4, lxml | HTTP client dan parsing HTML/RSS |
| curl_cffi | Browser emulation untuk Threads |
| trafilatura | Teks lengkap artikel berita |
| pandas, openpyxl | Olah data dan export XLSX |
| Pillow, icrawler, playwright | Image Scraper |
| smtplib (bawaan Python) | Email notifikasi lewat Gmail SMTP |

Analisis AI di email hanya meringkas hasil: yang dikirim ke layanan AI adalah kata kunci dan maksimal 25 hasil teratas (judul, sumber, tanggal, cuplikan 200 karakter). Email penerima dan IP tidak ikut dikirim. Dipanggil langsung lewat `requests`, tanpa SDK.

---

## Lisensi

MIT. Gunakan dengan etika, hormati robots.txt, aturan platform asal, dan hak cipta konten yang kamu kumpulkan.
