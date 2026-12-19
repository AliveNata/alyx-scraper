import requests
from bs4 import BeautifulSoup
import time
import random
import re
import os
import json
import threading
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus, quote, urljoin
from concurrent.futures import ThreadPoolExecutor

from utils import is_safe_url, safe_get

WIB = timezone(timedelta(hours=7))

# Message of the RuntimeError app.py's progress callback raises when a job is cancelled.
CANCELLED = '__CANCELLED__'

_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config.json')


def _load_scraper_config():
    """Read config.json directly -- avoids any circular import with app.py."""
    try:
        with open(_CONFIG_PATH) as _f:
            return json.load(_f)
    except Exception:
        return {}

BROWSER_UA = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/124.0.0.0 Safari/537.36'
)


def _parse_rss(content):
    """Parse RSS/Atom feed. Returns (soup, items_list)."""
    if isinstance(content, str):
        content = content.encode('utf-8', errors='replace')

    # BeautifulSoup with multiple parsers (most resilient for real-world feeds)
    for parser in ('xml', 'lxml-xml', 'lxml', 'html.parser'):
        try:
            soup = BeautifulSoup(content, parser)
            items = soup.find_all('item') or soup.find_all('entry')
            if items:
                return soup, items
        except Exception:
            continue

    return BeautifulSoup(content, 'html.parser'), []


def _rss_link(item):
    """Extract URL from an RSS <item> regardless of parser quirks."""
    # 1. Try <link> text / next_sibling (html.parser makes <link> self-closing)
    link_el = item.find('link')
    if link_el:
        txt = (link_el.string or '').strip()
        if txt.startswith('http'):
            return txt
        # html.parser puts the URL as next text sibling
        sib = link_el.next_sibling
        if sib and isinstance(sib, str):
            candidate = sib.strip()
            if candidate.startswith('http'):
                return candidate
        # Try href attribute (Atom feeds)
        href = link_el.get('href', '')
        if href.startswith('http'):
            return href

    # 2. Try <guid> which often IS the URL
    guid = item.find('guid')
    if guid:
        txt = (guid.string or guid.get_text()).strip()
        if txt.startswith('http'):
            return txt

    # 3. Try any element with an href/url attribute
    for el in item.find_all(True):
        for attr in ('href', 'url', 'link'):
            val = el.get(attr, '')
            if val.startswith('http'):
                return val

    return ''


class BaseScraper:
    def __init__(self, gui_callback=None):
        self.gui_callback = gui_callback
        self.date_from = None   # 'YYYY-MM-DD', used by historical sources
        self.date_to = None
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': BROWSER_UA,
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7',
            # Advertise only what requests can decode; 'br' (Brotli) needs the
            # brotli package or responses come back as undecodable bytes.
            'Accept-Encoding': 'gzip, deflate',
            'Connection': 'keep-alive',
            'DNT': '1',
        })

    def update_status(self, msg):
        if self.gui_callback:
            try:
                self.gui_callback(msg)
            except Exception as e:
                # The job runner raises this to stop a cancelled job; let it through.
                if str(e) == CANCELLED:
                    raise
                try:
                    self.gui_callback(msg.encode('ascii', errors='replace').decode('ascii'))
                except Exception:
                    pass

    def delay(self, lo=0.5, hi=1.2):
        time.sleep(random.uniform(lo, hi))

    def clean(self, text):
        if not text:
            return ''
        text = ' '.join(str(text).split())
        for old, new in {
            '&amp;': '&', '&lt;': '<', '&gt;': '>',
            '&quot;': '"', '&#39;': "'", '&nbsp;': ' ',
            '​': '', ' ': ' ',
        }.items():
            text = text.replace(old, new)
        return text.strip()

    def _parse_date(self, pub_el):
        """Return 'YYYY-MM-DD HH:MM' in WIB, or '' when the date is missing or unreadable.

        '' rather than "now": the date filter keeps undated items, and a fake
        "today" made old items look recent.
        """
        if not pub_el:
            return ''
        raw = pub_el.get_text().strip() if hasattr(pub_el, 'get_text') else str(pub_el).strip()
        if not raw:
            return ''
        dt = None
        try:
            dt = parsedate_to_datetime(raw)          # RSS: 'Sat, 13 Dec 2026 01:00:00 GMT'
        except (TypeError, ValueError, IndexError):
            try:                                     # ISO 8601, with or without offset
                dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))
            except ValueError:
                return ''
        if dt.tzinfo is not None:
            dt = dt.astimezone(WIB)                  # naive values are taken as site-local (WIB)
        return dt.strftime('%Y-%m-%d %H:%M')
        raw = pub_el.get_text().strip() if hasattr(pub_el, 'get_text') else str(pub_el).strip()
        for fmt in ('%a, %d %b %Y %H:%M:%S %z', '%a, %d %b %Y %H:%M:%S',
                    '%Y-%m-%dT%H:%M:%S%z', '%Y-%m-%d %H:%M:%S'):
            try:
                dt = datetime.strptime(raw[:len(fmt)+5].strip(), fmt)
                return dt.strftime('%Y-%m-%d %H:%M')
            except Exception:
                pass
        return date_str

    def _kw_matches(self, keyword, *texts):
        """All significant keyword words must appear somewhere in the texts."""
        words = [w for w in keyword.lower().split() if len(w) >= 3]
        if not words:
            return True
        combined = ' '.join(str(t).lower() for t in texts if t)
        return all(w in combined for w in words)

    def _ddg_fallback(self, query, platform, site_filter, max_results, keyword=None):
        """DuckDuckGo HTML search - usually bypasses rate-limits that block Google.
        When `keyword` is given, drop results that don't actually mention it
        (search engines rank navigational/homepage pages that aren't relevant)."""
        results = []
        try:
            from urllib.parse import unquote, parse_qs, urlparse as _up
            url = f"https://html.duckduckgo.com/html/?q={quote_plus(query + ' site:' + site_filter)}"
            headers = {
                'User-Agent': BROWSER_UA,
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                'Accept-Language': 'en-US,en;q=0.9',
                'Referer': 'https://duckduckgo.com/',
            }
            resp = requests.get(url, headers=headers, timeout=14)
            soup = BeautifulSoup(resp.content, 'html.parser')
            for item in soup.select('.result')[:max_results * 2]:
                title_el = item.select_one('.result__title a, .result__a')
                snip_el  = item.select_one('.result__snippet')
                if not title_el:
                    continue
                title = self.clean(title_el.get_text())
                href  = title_el.get('href', '')
                # DDG wraps URLs in redirect - extract the real one
                if 'uddg=' in href:
                    try:
                        href = unquote(parse_qs(_up(href).query).get('uddg', [href])[0])
                    except Exception:
                        pass
                if not href or not title:
                    continue
                content = self.clean(snip_el.get_text()) if snip_el else title
                if keyword and not self._kw_matches(keyword, title, content):
                    continue
                results.append({
                    'platform': platform,
                    'title':    title,
                    'content':  content,
                    'url':      href,
                    'date':     datetime.now().strftime('%Y-%m-%d %H:%M'),
                    'source':   platform,
                    'keyword':  query,
                    'location': '',
                })
                if len(results) >= max_results:
                    break
        except Exception:
            pass
        return results

    def _google_fallback(self, query, platform, site_filter, max_results, keyword=None):
        """Google site-search fallback. When `keyword` is given, drop results
        that don't mention it (filters out navigational/homepage hits)."""
        results = []
        try:
            url = f"https://www.google.com/search?q={quote_plus(query)}+site:{site_filter}&num=10"
            resp = self.session.get(url, timeout=12)
            soup = BeautifulSoup(resp.content, 'html.parser')
            for g in soup.select('div.g')[:max_results]:
                t = g.find('h3')
                a = g.find('a', href=True)
                if t and a:
                    sn = g.find(['span', 'div'], class_=lambda c: c and 'VwiC3b' in str(c))
                    title = self.clean(t.get_text())
                    content = self.clean(sn.get_text()) if sn else title
                    if keyword and not self._kw_matches(keyword, title, content):
                        continue
                    results.append({
                        'platform': platform,
                        'title': title,
                        'content': content,
                        'url': a['href'],
                        'date': datetime.now().strftime('%Y-%m-%d %H:%M'),
                        'source': platform,
                        'keyword': query,
                        'location': '',
                    })
        except Exception:
            pass
        return results


# ─────────────────────────────────────────────────────────────
# Google News - RSS (always works)
# ─────────────────────────────────────────────────────────────
class GoogleNewsScraper(BaseScraper):
    def scrape(self, keyword, location='', max_results=15):
        self.update_status(f"[Google News] Mencari '{keyword}'...")
        results = []
        try:
            query = f"{keyword} {location}".strip()
            url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=id&gl=ID&ceid=ID:id"
            resp = self.session.get(url, timeout=15)
            resp.raise_for_status()
            _, items = _parse_rss(resp.content)
            for item in items[:max_results]:
                title_el = item.find('title')
                link_el  = item.find('link')
                desc_el  = item.find('description')
                pub_el   = item.find('pubDate')
                src_el   = item.find('source')
                title = self.clean(title_el.text) if title_el else ''
                link  = link_el.text if link_el else ''
                desc  = self.clean(desc_el.text) if desc_el else ''
                if title:
                    results.append({
                        'platform': 'Google News',
                        'title': title,
                        'content': desc[:300],
                        'url': link,
                        'date': self._parse_date(pub_el),
                        'source': src_el.text if src_el else 'Google News',
                        'keyword': keyword,
                        'location': location,
                    })
            self.update_status(f"[Google News] {len(results)} artikel ditemukan")
        except Exception as e:
            self.update_status(f"[Google News] Error: {str(e)[:60]}")
        return results


# ─────────────────────────────────────────────────────────────
# News Sites - Bing RSS + 12 ID RSS feeds
# ─────────────────────────────────────────────────────────────
class NewsSitesScraper(BaseScraper):
    ID_RSS = [
        ('Detik Hot',     'https://hot.detik.com/rss'),
        ('Antara',        'https://www.antaranews.com/rss/terkini.xml'),
        ('Antara Metro',  'https://www.antaranews.com/rss/metro.xml'),
        ('Tribunnews',    'https://www.tribunnews.com/rss'),
        ('Tribun Jabar',  'https://jabar.tribunnews.com/rss'),
        ('CNN Indonesia', 'https://www.cnnindonesia.com/rss'),
        ('Tempo',         'https://rss.tempo.co/'),
        ('SINDOnews',     'https://sindonews.com/rss'),
        ('Republika',     'https://www.republika.co.id/rss/'),
        ('JPNN',          'https://www.jpnn.com/rss'),
        ('iNews',         'https://www.inews.id/feed'),
        ('Okezone',       'https://economy.okezone.com/rss'),
    ]

    def scrape(self, keyword, location='', max_results=15):
        self.update_status(f"[News Sites] Mencari '{keyword}'...")
        results = []
        seen_urls = set()
        query = f"{keyword} {location}".strip()

        # ── 1. Bing News RSS
        for bing_url in [
            f"https://www.bing.com/news/search?q={quote_plus(query)}&format=rss",
            f"https://www.bing.com/news/search?q={quote_plus(query)}&cc=ID&setlang=id&format=rss",
        ]:
            if len(results) >= max_results:
                break
            try:
                resp = self.session.get(bing_url, timeout=12)
                if resp.status_code != 200:
                    continue
                _, items = _parse_rss(resp.content)
                for item in items[:max_results]:
                    title_el = item.find('title')
                    title = self.clean(title_el.text if title_el else '')
                    if not title:
                        continue
                    link = _rss_link(item)
                    desc_el = item.find('description')
                    desc = self.clean(desc_el.text if desc_el else '')
                    if link in seen_urls:
                        continue
                    seen_urls.add(link)
                    source = 'News'
                    for s in ['detik','kompas','liputan6','cnn','bbc','reuters','tempo',
                              'antara','tribun','sindo','republika','okezone','jpnn','viva']:
                        if s in (link+title).lower():
                            source = s.capitalize()
                            break
                    results.append({
                        'platform': 'News Sites',
                        'title': title,
                        'content': desc[:300],
                        'url': link,
                        'date': self._parse_date(item.find('pubDate')),
                        'source': source,
                        'keyword': keyword,
                        'location': location,
                    })
            except Exception as e:
                self.update_status(f"[News Sites] Bing error: {str(e)[:40]}")

        # ── 2. Indonesian RSS feeds (flexible keyword match)
        if len(results) < max_results:
            for source_name, rss_url in self.ID_RSS:
                if len(results) >= max_results:
                    break
                try:
                    resp = self.session.get(rss_url, timeout=8)
                    if resp.status_code != 200:
                        continue
                    _, items = _parse_rss(resp.content)
                    for item in items[:80]:
                        title_el = item.find('title')
                        if not title_el:
                            continue
                        title = self.clean(title_el.text)
                        desc_el = item.find('description')
                        desc = self.clean(desc_el.text if desc_el else '')
                        if not self._kw_matches(keyword, title, desc):
                            continue
                        link = _rss_link(item)
                        if not link or link in seen_urls:
                            continue
                        seen_urls.add(link)
                        results.append({
                            'platform': 'News Sites',
                            'title': title,
                            'content': desc[:300],
                            'url': link,
                            'date': self._parse_date(item.find('pubDate')),
                            'source': source_name,
                            'keyword': keyword,
                            'location': location,
                        })
                        if len(results) >= max_results:
                            break
                except Exception:
                    continue

        self.update_status(f"[News Sites] {len(results)} artikel ditemukan")
        return results[:max_results]


# ─────────────────────────────────────────────────────────────
# Kaskus - DuckDuckGo / Google search engine first
# NOTE: Modern Kaskus is a React SPA. requests.get() returns an empty
#       HTML shell with no thread content, so HTML parsing never works.
#       We skip straight to search-engine indexing which DOES have the
#       content cached/indexed.
# ─────────────────────────────────────────────────────────────
class KaskusScraper(BaseScraper):
    def scrape(self, keyword, location='', max_results=15):
        self.update_status(f"[Kaskus] Mencari '{keyword}'...")
        query = f"{keyword} {location}".strip()

        # Strategy 1: Kaskus' own thread search (the JSON endpoint its search page uses).
        # DuckDuckGo and Google both block datacenter IPs, so they are fallbacks only.
        results = self._kaskus_api(query, max_results)
        if results:
            self.update_status(f"[Kaskus] Pencarian Kaskus: {len(results)} hasil")

        # Strategy 2: DuckDuckGo
        if not results:
            self.update_status("[Kaskus] Coba DuckDuckGo...")
            results = self._ddg_fallback(query, 'Kaskus', 'kaskus.co.id', max_results, keyword=keyword)
            if results:
                self.update_status(f"[Kaskus] DuckDuckGo: {len(results)} hasil")

        # Strategy 3: Google
        if not results:
            self.update_status("[Kaskus] Coba Google fallback...")
            results = self._google_fallback(query, 'Kaskus', 'kaskus.co.id', max_results, keyword=keyword)
            if results:
                self.update_status(f"[Kaskus] Google: {len(results)} hasil")

        for r in results:
            r['keyword'] = keyword
            r['location'] = location

        self.update_status(f"[Kaskus] {len(results)} thread ditemukan")
        return results[:max_results]

    def _kaskus_api(self, query, max_results):
        """Thread search via www.kaskus.co.id/api/search/threads, with Kaskus'
        own safe-content filter on. Date range is applied to the thread start date."""
        out = []
        try:
            resp = requests.get(
                'https://www.kaskus.co.id/api/search/threads',
                params={'searchterm': query, 'page': 1, 'limit': min(max(max_results * 2, 20), 50),
                        'order': 'desc', 'content_safety': 'safe'},
                headers={'User-Agent': BROWSER_UA, 'Accept': 'application/json'}, timeout=15)
            if resp.status_code != 200:
                self.update_status(f"[Kaskus] Pencarian Kaskus HTTP {resp.status_code}")
                return out
            for t in resp.json().get('data', []) or []:
                tid, title = t.get('id', ''), self.clean(t.get('title', ''))
                if not tid or not title:
                    continue
                try:
                    dt = datetime.fromtimestamp(int(t.get('dateline') or 0), tz=WIB)
                except (TypeError, ValueError):
                    dt = None
                day = dt.strftime('%Y-%m-%d') if dt else ''
                if day and self.date_from and day < self.date_from:
                    continue
                if day and self.date_to and day > self.date_to:
                    continue
                body = t.get('content') or {}
                text = body.get('text', '') if isinstance(body, dict) else str(body)
                community = self.clean((t.get('community') or {}).get('name', '')) if isinstance(t.get('community'), dict) else ''
                slug = t.get('slug', '')
                out.append({
                    'platform': 'Kaskus',
                    'title': title,
                    'content': self.clean(text)[:500] or title,
                    'url': f"https://www.kaskus.co.id/thread/{tid}/{slug}" if slug else f"https://www.kaskus.co.id/thread/{tid}",
                    'date': dt.strftime('%Y-%m-%d %H:%M') if dt else '',
                    'source': f"Kaskus - {community}" if community else 'Kaskus',
                })
                if len(out) >= max_results:
                    break
        except Exception as e:
            self.update_status(f"[Kaskus] Pencarian Kaskus error: {str(e)[:60]}")
        return out


# ─────────────────────────────────────────────────────────────
# Kompas - Google News RSS (site:kompas.com) tier 1, HTML search tier 2
# ─────────────────────────────────────────────────────────────
class KompasScraper(BaseScraper):
    RSS_FEEDS = [
        'https://rss.kompas.com/',
        'https://nasional.kompas.com/rss/',
    ]
    GNEWS_BASE = 'https://news.google.com/rss/search?hl=id&gl=ID&ceid=ID:id&q='

    def scrape(self, keyword, location='', max_results=15):
        self.update_status(f"[Kompas] Mencari '{keyword}'...")
        query = f"{keyword} {location}".strip() if location else keyword
        results = []
        seen_urls = set()

        # Tier 1: Google News RSS site:kompas.com - already keyword-filtered by Google
        try:
            feed_url = self.GNEWS_BASE + quote_plus(f"{query} site:kompas.com")
            resp = self.session.get(feed_url, timeout=12)
            if resp.status_code == 200:
                _, items = _parse_rss(resp.content)
                for item in items[:max_results * 3]:
                    title_el = item.find('title')
                    if not title_el:
                        continue
                    title = self.clean(title_el.text)
                    # skip Google News placeholder items (title == query or too short)
                    if not title or len(title) < 15 or title.lower().strip() == query.lower().strip():
                        continue
                    link = _rss_link(item)
                    if not link:
                        continue
                    if link in seen_urls:
                        continue
                    desc_el = item.find('description')
                    desc = self.clean(desc_el.text if desc_el else '')
                    seen_urls.add(link)
                    results.append({
                        'platform': 'Kompas',
                        'title': title,
                        'content': desc[:300],
                        'url': link,
                        'date': self._parse_date(item.find('pubDate')),
                        'source': 'Kompas',
                        'keyword': keyword,
                        'location': location,
                    })
                    if len(results) >= max_results:
                        break
        except Exception:
            pass

        # Tier 2: HTML search page
        if len(results) < max_results:
            try:
                url = f"https://search.kompas.com/search/?q={quote_plus(query)}&sort=latest"
                resp = self.session.get(url, timeout=12)
                if resp.status_code == 200:
                    soup = BeautifulSoup(resp.content, 'html.parser')
                    candidates = soup.select('article') or soup.select('[class*="article"]')
                    for el in candidates:
                        if len(results) >= max_results:
                            break
                        a = el.find('a', href=True)
                        if not a:
                            continue
                        link = a.get('href', '')
                        if not link.startswith('http') or 'kompas.com' not in link:
                            continue
                        if link in seen_urls:
                            continue
                        title_el = el.find(['h1', 'h2', 'h3', 'h4'])
                        title = self.clean(title_el.get_text() if title_el else a.get_text())
                        if not title:
                            continue
                        snip_el = el.find('p')
                        content = self.clean(snip_el.get_text() if snip_el else '')
                        date_el = el.find(attrs={'class': lambda c: c and any(
                            x in str(c).lower() for x in ('date', 'time', 'ago'))})
                        seen_urls.add(link)
                        results.append({
                            'platform': 'Kompas',
                            'title': title,
                            'content': content[:300],
                            'url': link,
                            'date': self._parse_date(date_el),
                            'source': 'Kompas',
                            'keyword': keyword,
                            'location': location,
                        })
            except Exception:
                pass

        self.update_status(f"[Kompas] {len(results)} artikel ditemukan")
        return results[:max_results]


# ─────────────────────────────────────────────────────────────
# Liputan6 - Google News RSS (site:liputan6.com) tier 1, HTML search tier 2
# ─────────────────────────────────────────────────────────────
class Liputan6Scraper(BaseScraper):
    RSS_FEEDS = [
        'https://www.liputan6.com/rss/',
    ]
    GNEWS_BASE = 'https://news.google.com/rss/search?hl=id&gl=ID&ceid=ID:id&q='

    def scrape(self, keyword, location='', max_results=15):
        self.update_status(f"[Liputan6] Mencari '{keyword}'...")
        query = f"{keyword} {location}".strip() if location else keyword
        results = []
        seen_urls = set()

        # Tier 1: Google News RSS site:liputan6.com - already keyword-filtered by Google
        try:
            feed_url = self.GNEWS_BASE + quote_plus(f"{query} site:liputan6.com")
            resp = self.session.get(feed_url, timeout=12)
            if resp.status_code == 200:
                _, items = _parse_rss(resp.content)
                for item in items[:max_results * 3]:
                    title_el = item.find('title')
                    if not title_el:
                        continue
                    title = self.clean(title_el.text)
                    # skip Google News placeholder items (title == query or too short)
                    if not title or len(title) < 15 or title.lower().strip() == query.lower().strip():
                        continue
                    link = _rss_link(item)
                    if not link:
                        continue
                    if link in seen_urls:
                        continue
                    desc_el = item.find('description')
                    desc = self.clean(desc_el.text if desc_el else '')
                    seen_urls.add(link)
                    results.append({
                        'platform': 'Liputan6',
                        'title': title,
                        'content': desc[:300],
                        'url': link,
                        'date': self._parse_date(item.find('pubDate')),
                        'source': 'Liputan6',
                        'keyword': keyword,
                        'location': location,
                    })
                    if len(results) >= max_results:
                        break
        except Exception:
            pass

        # Tier 2: HTML search page
        if len(results) < max_results:
            try:
                url = f"https://www.liputan6.com/search?q={quote_plus(query)}"
                resp = self.session.get(url, timeout=12)
                if resp.status_code == 200:
                    soup = BeautifulSoup(resp.content, 'html.parser')
                    candidates = soup.select('article') or soup.select('[class*="articles-list"] li')
                    for el in candidates:
                        if len(results) >= max_results:
                            break
                        a = el.find('a', href=True)
                        if not a:
                            continue
                        link = a.get('href', '')
                        if not link.startswith('http') or 'liputan6.com' not in link:
                            continue
                        if link in seen_urls:
                            continue
                        title_el = el.find(['h1', 'h2', 'h3', 'h4'])
                        title = self.clean(title_el.get_text() if title_el else a.get_text())
                        if not title:
                            continue
                        snip_el = el.find('p')
                        content = self.clean(snip_el.get_text() if snip_el else '')
                        date_el = el.find(attrs={'class': lambda c: c and any(
                            x in str(c).lower() for x in ('date', 'time', 'ago'))})
                        seen_urls.add(link)
                        results.append({
                            'platform': 'Liputan6',
                            'title': title,
                            'content': content[:300],
                            'url': link,
                            'date': self._parse_date(date_el),
                            'source': 'Liputan6',
                            'keyword': keyword,
                            'location': location,
                        })
            except Exception:
                pass

        self.update_status(f"[Liputan6] {len(results)} artikel ditemukan")
        return results[:max_results]


# ─────────────────────────────────────────────────────────────
# GDELT - global news index (DOC 2.0 API, free, no key).
#         Research-grade coverage; rate limit is 1 request / 5s.
# ─────────────────────────────────────────────────────────────
# Protects _gdelt_last so two concurrent threads cannot both pass the
# rate-limit check simultaneously and hammer the GDELT API.
_gdelt_last = [0.0]
_gdelt_lock = threading.Lock()


class GDELTScraper(BaseScraper):
    def scrape(self, keyword, location='', max_results=15):
        self.update_status(f"[GDELT] Mencari '{keyword}'...")
        results = []
        # Serialise GDELT callers: only one thread may sleep+reserve the slot.
        with _gdelt_lock:
            gap = time.time() - _gdelt_last[0]
            if gap < 5.5:
                time.sleep(5.5 - gap)
            # Mark the slot as taken before releasing the lock so the next
            # waiter measures from this moment, not from request completion.
            _gdelt_last[0] = time.time()
        try:
            params = {
                'query': keyword, 'mode': 'ArtList', 'format': 'json',
                'maxrecords': min(max_results, 75), 'sort': 'DateDesc',
            }
            if self.date_from and self.date_to:
                params['startdatetime'] = self.date_from.replace('-', '') + '000000'
                params['enddatetime'] = self.date_to.replace('-', '') + '235959'
            else:
                params['timespan'] = '3m'
            url = 'https://api.gdeltproject.org/api/v2/doc/doc?' + '&'.join(
                f"{k}={quote_plus(str(v))}" for k, v in params.items())
            # GDELT answers 429 to many requests even when paced (seen Dec 2026, from
            # every IP tried); the same call often passes on a later attempt.
            resp = None
            for attempt in range(3):
                if attempt:
                    self.update_status(f"[GDELT] Dibatasi server GDELT, coba lagi ({attempt + 1}/3)...")
                    with _gdelt_lock:
                        wait = 8 * attempt - (time.time() - _gdelt_last[0])
                        if wait > 0:
                            time.sleep(wait)
                        _gdelt_last[0] = time.time()
                resp = requests.get(url, headers={'User-Agent': BROWSER_UA}, timeout=25)
                if resp.status_code != 429:
                    break
            if resp.status_code == 429:
                self.update_status("[GDELT] Server GDELT sedang membatasi akses, coba beberapa menit lagi")
                return results
            if not resp.text.strip().startswith('{'):
                self.update_status("[GDELT] Tidak ada data")
                return results
            for a in resp.json().get('articles', [])[:max_results]:
                title = self.clean(a.get('title', ''))
                link = a.get('url', '')
                if not title or not link:
                    continue
                results.append({
                    'platform': 'GDELT',
                    'title': title,
                    'content': f"{a.get('domain', '')} ({a.get('sourcecountry', '')})".strip(),
                    'url': link,
                    'date': self._gdelt_date(a.get('seendate', '')),
                    'source': a.get('domain', 'GDELT'),
                    'keyword': keyword,
                    'location': location,
                })
            self.update_status(f"[GDELT] {len(results)} artikel ditemukan")
        except Exception as e:
            self.update_status(f"[GDELT] Error: {str(e)[:60]}")
        return results

    def _gdelt_date(self, s):
        try:
            return datetime.strptime(s, '%Y%m%dT%H%M%SZ').strftime('%Y-%m-%d %H:%M')
        except Exception:
            return datetime.now().strftime('%Y-%m-%d %H:%M')


# ─────────────────────────────────────────────────────────────
# Wikipedia - MediaWiki search API (id.wikipedia, free, no key).
#             Reference/background + generous limits (scales well).
# ─────────────────────────────────────────────────────────────
class WikipediaScraper(BaseScraper):
    def scrape(self, keyword, location='', max_results=15):
        self.update_status(f"[Wikipedia] Mencari '{keyword}'...")
        results = []
        try:
            params = {
                'action': 'query', 'list': 'search', 'srsearch': keyword,
                'format': 'json', 'srlimit': min(max_results, 20), 'utf8': 1,
                'srprop': 'snippet|timestamp',
            }
            url = 'https://id.wikipedia.org/w/api.php?' + '&'.join(
                f"{k}={quote_plus(str(v))}" for k, v in params.items())
            resp = requests.get(url, headers={
                'User-Agent': 'alyx-scraper/1.0 (research tool; +https://scraper.alyxlabs.tech)'
            }, timeout=15)
            for item in resp.json().get('query', {}).get('search', []):
                title = item.get('title', '')
                snippet = re.sub(r'<[^>]+>', '', item.get('snippet', '') or '')
                if not title:
                    continue
                results.append({
                    'platform': 'Wikipedia',
                    'title': title,
                    'content': self.clean(snippet),
                    'url': 'https://id.wikipedia.org/wiki/' + quote(title.replace(' ', '_')),
                    'date': self._wiki_date(item.get('timestamp', '')),
                    'source': 'Wikipedia ID',
                    'keyword': keyword,
                    'location': location,
                })
            self.update_status(f"[Wikipedia] {len(results)} artikel ditemukan")
        except Exception as e:
            self.update_status(f"[Wikipedia] Error: {str(e)[:60]}")
        return results

    def _wiki_date(self, s):
        try:
            return datetime.strptime(s, '%Y-%m-%dT%H:%M:%SZ').strftime('%Y-%m-%d %H:%M')
        except Exception:
            return ''


# ─────────────────────────────────────────────────────────────
# OpenAlex - scholarly works API (free, no key). Journals/papers.
# ─────────────────────────────────────────────────────────────
class OpenAlexScraper(BaseScraper):
    def scrape(self, keyword, location='', max_results=15):
        self.update_status(f"[OpenAlex] Mencari '{keyword}'...")
        results = []
        try:
            url = ('https://api.openalex.org/works?search=' + quote_plus(keyword)
                   + f'&per-page={min(max_results, 25)}')
            if self.date_from or self.date_to:
                parts = []
                if self.date_from:
                    parts.append('from_publication_date:' + self.date_from)
                if self.date_to:
                    parts.append('to_publication_date:' + self.date_to)
                url += '&filter=' + quote_plus(','.join(parts))
            resp = requests.get(url, headers={
                'User-Agent': 'AlyxScraper/2.0 (research tool)'}, timeout=15)
            for w in resp.json().get('results', []):
                title = self.clean(w.get('title') or w.get('display_name') or '')
                if not title:
                    continue
                abstract = self._abstract(w.get('abstract_inverted_index'))
                authors = [(a.get('author') or {}).get('display_name', '')
                           for a in (w.get('authorships') or [])][:4]
                venue = ((w.get('primary_location') or {}).get('source') or {}).get('display_name', '') or 'OpenAlex'
                link = w.get('doi') or (w.get('open_access') or {}).get('oa_url') or w.get('id', '')
                byline = ', '.join(a for a in authors if a)
                content = (byline + '. ' if byline else '') + abstract
                results.append({
                    'platform': 'OpenAlex',
                    'title': title,
                    'content': self.clean(content)[:1000],
                    'url': link,
                    'date': str(w.get('publication_year') or ''),
                    'source': venue,
                    'keyword': keyword,
                    'location': location,
                })
                if len(results) >= max_results:
                    break
            self.update_status(f"[OpenAlex] {len(results)} paper ditemukan")
        except Exception as e:
            self.update_status(f"[OpenAlex] Error: {str(e)[:60]}")
        return results

    def _abstract(self, inv):
        """Reconstruct abstract text from OpenAlex inverted-index format."""
        if not inv:
            return ''
        pos = {}
        for word, idxs in inv.items():
            for i in idxs:
                pos[i] = word
        return ' '.join(pos[i] for i in sorted(pos))


# ─────────────────────────────────────────────────────────────
# Semantic Scholar - academic graph API (free, no key). Papers.
# ─────────────────────────────────────────────────────────────
class SemanticScholarScraper(BaseScraper):
    def scrape(self, keyword, location='', max_results=15):
        self.update_status(f"[Semantic Scholar] Mencari '{keyword}'...")
        results = []
        try:
            fields = 'title,abstract,year,publicationDate,venue,authors,externalIds,openAccessPdf,url'
            url = ('https://api.semanticscholar.org/graph/v1/paper/search?query='
                   + quote_plus(keyword) + f'&limit={min(max_results, 20)}&fields={fields}')
            # Year-only dates can't be filtered afterwards, so let the API apply the range.
            df, dt = getattr(self, 'date_from', None), getattr(self, 'date_to', None)
            if df or dt:
                url += '&publicationDateOrYear=' + quote_plus(f"{(df or '')[:10]}:{(dt or '')[:10]}")
            headers = {'User-Agent': 'AlyxScraper/2.0 (research tool)'}
            key = (_load_scraper_config().get('api_keys', {}).get('semantic_scholar', '').strip()
                   or os.environ.get('SEMANTIC_SCHOLAR_KEY', ''))
            if key:
                headers['x-api-key'] = key
            # Retry up to 3 times on 429 with exponential backoff (2s, 4s).
            resp = None
            for attempt in range(3):
                resp = requests.get(url, headers=headers, timeout=15)
                if resp.status_code == 429:
                    if attempt < 2:
                        time.sleep(2 ** (attempt + 1))  # 2s, 4s
                        continue
                break
            if resp is None or resp.status_code != 200:
                self.update_status(f"[Semantic Scholar] HTTP {resp.status_code if resp else '?'} (rate limit?)")
                return results
            for p in resp.json().get('data', []):
                title = self.clean(p.get('title') or '')
                if not title:
                    continue
                abstract = p.get('abstract') or ''
                authors = [a.get('name', '') for a in (p.get('authors') or [])][:4]
                doi = (p.get('externalIds') or {}).get('DOI')
                link = ((p.get('openAccessPdf') or {}).get('url')
                        or (('https://doi.org/' + doi) if doi else '')
                        or p.get('url', ''))
                byline = ', '.join(a for a in authors if a)
                content = (byline + '. ' if byline else '') + abstract
                results.append({
                    'platform': 'Semantic Scholar',
                    'title': title,
                    'content': self.clean(content)[:1000],
                    'url': link,
                    'date': p.get('publicationDate') or str(p.get('year') or ''),
                    'source': self.clean(p.get('venue') or '') or 'Semantic Scholar',
                    'keyword': keyword,
                    'location': location,
                })
                if len(results) >= max_results:
                    break
            self.update_status(f"[Semantic Scholar] {len(results)} paper ditemukan")
        except Exception as e:
            self.update_status(f"[Semantic Scholar] Error: {str(e)[:60]}")
        return results


# ─────────────────────────────────────────────────────────────
# YouTube - Data API v3 video search (needs a free API key).
# ─────────────────────────────────────────────────────────────
class YouTubeScraper(BaseScraper):
    def scrape(self, keyword, location='', max_results=15):
        self.update_status(f"[YouTube] Mencari '{keyword}'...")
        results = []
        key = (_load_scraper_config().get('api_keys', {}).get('youtube', '').strip()
               or os.environ.get('YOUTUBE_API_KEY', ''))
        if not key:
            self.update_status("[YouTube] API key belum di-set (Admin -> Settings)")
            return results
        try:
            params = {
                'part': 'snippet', 'q': keyword, 'type': 'video',
                'maxResults': min(max_results, 25), 'key': key,
                'regionCode': 'ID', 'relevanceLanguage': 'id', 'order': 'relevance',
            }
            if self.date_from:
                params['publishedAfter'] = self.date_from + 'T00:00:00Z'
            if self.date_to:
                params['publishedBefore'] = self.date_to + 'T23:59:59Z'
            url = 'https://www.googleapis.com/youtube/v3/search?' + '&'.join(
                f"{k}={quote_plus(str(v))}" for k, v in params.items())
            resp = requests.get(url, timeout=15)
            if resp.status_code != 200:
                self.update_status(f"[YouTube] HTTP {resp.status_code} (cek key/kuota)")
                return results
            for it in resp.json().get('items', []):
                sn = it.get('snippet', {})
                vid = (it.get('id') or {}).get('videoId', '')
                title = self.clean(sn.get('title', ''))
                if not title or not vid:
                    continue
                results.append({
                    'platform': 'YouTube',
                    'title': title,
                    'content': self.clean(sn.get('description', '')),
                    'url': f'https://www.youtube.com/watch?v={vid}',
                    'date': (sn.get('publishedAt', '') or '')[:10],
                    'source': self.clean(sn.get('channelTitle', '')) or 'YouTube',
                    'keyword': keyword,
                    'location': location,
                })
            self.update_status(f"[YouTube] {len(results)} video ditemukan")
        except Exception as e:
            self.update_status(f"[YouTube] Error: {str(e)[:60]}")
        return results


# ─────────────────────────────────────────────────────────────
# arXiv - preprint server (physics, cs, math, bio, etc.) via Atom XML
# Free, no key. Uses urllib.parse, xml.etree.ElementTree.
# ─────────────────────────────────────────────────────────────
class ArxivScraper(BaseScraper):
    _NS = 'http://www.w3.org/2005/Atom'

    def scrape(self, keyword, location='', max_results=15):
        self.update_status(f"[arXiv] Mencari '{keyword}'...")
        results = []
        try:
            import xml.etree.ElementTree as ET
            n = min(max_results, 25)
            url = ('http://export.arxiv.org/api/query?search_query=all:'
                   + quote_plus(keyword)
                   + f'&max_results={n}&sortBy=relevance&sortOrder=descending')
            resp = requests.get(url, headers={
                'User-Agent': 'AlyxScraper/2.0 (mailto:alivenata@alyxlabs.tech)'
            }, timeout=20)
            resp.raise_for_status()
            root = ET.fromstring(resp.text)
            ns = self._NS
            for entry in root.findall(f'{{{ns}}}entry'):
                title_el = entry.find(f'{{{ns}}}title')
                title = self.clean(title_el.text or '') if title_el is not None else ''
                if not title:
                    continue
                summary_el = entry.find(f'{{{ns}}}summary')
                abstract = self.clean(summary_el.text or '') if summary_el is not None else ''
                id_el = entry.find(f'{{{ns}}}id')
                link = (id_el.text or '').strip() if id_el is not None else ''
                published_el = entry.find(f'{{{ns}}}published')
                date = (published_el.text or '')[:10] if published_el is not None else ''
                # An Element with no children is falsy, so test 'is not None', never 'or'.
                authors = []
                for a in entry.findall(f'{{{ns}}}author')[:4]:
                    name_el = a.find(f'{{{ns}}}name')
                    authors.append(self.clean(name_el.text or '') if name_el is not None else '')
                byline = ', '.join(a for a in authors if a)
                content = (byline + '. ' if byline else '') + abstract
                # Post-filter by date if set
                if self.date_from and date and date < self.date_from:
                    continue
                if self.date_to and date and date > self.date_to:
                    continue
                results.append({
                    'platform': 'arXiv',
                    'title': title,
                    'content': self.clean(content)[:1000],
                    'url': link,
                    'date': date,
                    'source': 'arXiv',
                    'keyword': keyword,
                    'location': location,
                })
                if len(results) >= max_results:
                    break
            self.update_status(f"[arXiv] {len(results)} paper ditemukan")
        except Exception as e:
            self.update_status(f"[arXiv] Error: {str(e)[:60]}")
        return results


# ─────────────────────────────────────────────────────────────
# Crossref - DOI registry, 130M+ works. JSON API, no key.
# Uses polite pool (mailto header) for higher rate limits.
# ─────────────────────────────────────────────────────────────
class CrossrefScraper(BaseScraper):
    def scrape(self, keyword, location='', max_results=15):
        self.update_status(f"[Crossref] Mencari '{keyword}'...")
        results = []
        try:
            n = min(max_results, 20)
            url = ('https://api.crossref.org/works?query=' + quote_plus(keyword)
                   + f'&rows={n}&sort=relevance')
            if self.date_from or self.date_to:
                df = self.date_from or '1900-01-01'
                dt = self.date_to or '2100-12-31'
                url += f'&filter=from-pub-date:{df},until-pub-date:{dt}'
            resp = requests.get(url, headers={
                'User-Agent': 'AlyxScraper/2.0 (mailto:alivenata@alyxlabs.tech)'
            }, timeout=20)
            resp.raise_for_status()
            items = resp.json().get('message', {}).get('items', [])
            for w in items:
                title_parts = w.get('title') or []
                title = self.clean(title_parts[0] if title_parts else '')
                if not title:
                    continue
                abstract = self.clean(w.get('abstract') or '')
                # Strip JATS XML tags from abstract if present
                import re as _re
                abstract = _re.sub(r'<[^>]+>', ' ', abstract).strip()
                authors_raw = w.get('author') or []
                authors = [
                    ((a.get('given', '') + ' ' + a.get('family', '')).strip())
                    for a in authors_raw[:4]
                ]
                byline = ', '.join(a for a in authors if a)
                doi = w.get('DOI', '')
                link = ('https://doi.org/' + doi) if doi else (w.get('URL') or '')
                # Date: prefer published-print, then published-online, then issued
                date = ''
                for key in ('published-print', 'published-online', 'issued'):
                    parts = (w.get(key) or {}).get('date-parts')
                    if parts and parts[0]:
                        p = parts[0]
                        date = '-'.join(str(x).zfill(2) for x in p[:3])
                        break
                venue = ''
                container = w.get('container-title') or []
                if container:
                    venue = container[0]
                content = (byline + '. ' if byline else '') + abstract
                results.append({
                    'platform': 'Crossref',
                    'title': title,
                    'content': self.clean(content)[:1000],
                    'url': link,
                    'date': date,
                    'source': venue or 'Crossref',
                    'keyword': keyword,
                    'location': location,
                })
                if len(results) >= max_results:
                    break
            self.update_status(f"[Crossref] {len(results)} paper ditemukan")
        except Exception as e:
            self.update_status(f"[Crossref] Error: {str(e)[:60]}")
        return results


# ─────────────────────────────────────────────────────────────
# GitHub - repository search via REST API v3. No auth = 10 req/min.
# ─────────────────────────────────────────────────────────────
class GitHubScraper(BaseScraper):
    _API = 'https://api.github.com/search/repositories'
    _HEADERS = {
        'Accept': 'application/vnd.github.v3+json',
        'User-Agent': 'AlyxScraper/1.0',
    }

    def scrape(self, keyword, location='', max_results=20):
        if not keyword:
            return []
        self.update_status(f"[GitHub] Mencari '{keyword}'...")
        results = []
        try:
            # +in:readme broadens match without hurting relevance much
            query = quote_plus(keyword + ' in:readme')
            url = f"{self._API}?q={query}&sort=stars&per_page={min(max_results, 30)}"
            resp = self.session.get(url, headers=self._HEADERS, timeout=20)
            # 403 = forbidden or rate-limit exceeded
            if resp.status_code == 403:
                self.update_status('[GitHub] rate limit, partial results')
                return results
            # Also check the rate-limit remaining header proactively
            remaining = resp.headers.get('x-ratelimit-remaining', '1')
            resp.raise_for_status()
            data = resp.json()
            for item in data.get('items', []):
                title = item.get('full_name', '')
                if not title:
                    continue
                results.append({
                    'platform': 'GitHub',
                    'title': title,
                    'content': self.clean(item.get('description') or ''),
                    'url': item.get('html_url', ''),
                    'date': (item.get('updated_at') or '')[:16].replace('T', ' '),
                    'source': 'GitHub',
                    'keyword': keyword,
                    'location': location,
                })
                if len(results) >= max_results:
                    break
            if remaining == '0':
                self.update_status('[GitHub] rate limit, partial results')
            else:
                self.update_status(f"[GitHub] {len(results)} repo ditemukan")
        except Exception as e:
            self.update_status(f"[GitHub] Error: {str(e)[:60]}")
        return results


# ─────────────────────────────────────────────────────────────
# Reddit via PullPush (free, no key, no proxy needed from datacenter IPs).
# If location looks like a subreddit name (no spaces, <30 chars), restrict to it.
# PullPush covers Reddit posts up to a few months ago; not real-time.
# ─────────────────────────────────────────────────────────────
class RedditScraper(BaseScraper):
    _API = 'https://api.pullpush.io/reddit/search/submission/'
    _HEADERS = {'User-Agent': 'AlyxScraper/1.0 (research tool)'}

    def scrape(self, keyword, location='', max_results=25):
        if not keyword:
            return []
        self.update_status(f"[Reddit] Mencari '{keyword}'...")
        results = []
        # Only an explicit "r/name" narrows to a subreddit; a plain city name is not one.
        loc = (location or '').strip()
        is_subreddit = loc.lower().startswith('r/') and ' ' not in loc and len(loc) < 30
        try:
            params = {
                'q': keyword,
                'size': min(max_results, 25),
                'sort': 'created_utc',
                'order': 'desc',
            }
            if is_subreddit:
                params['subreddit'] = loc[2:]
            resp = self.session.get(self._API, params=params, headers=self._HEADERS, timeout=45)
            if resp.status_code != 200:
                self.update_status(f"[Reddit] HTTP {resp.status_code}")
                return []
            posts = resp.json().get('data', [])
            for post in posts:
                title = post.get('title', '')
                if not title:
                    continue
                created = post.get('created_utc')
                date = (
                    datetime.utcfromtimestamp(float(created)).strftime('%Y-%m-%d %H:%M')
                    if created else ''
                )
                link = post.get('full_link') or (
                    f"https://reddit.com{post.get('permalink', '')}"
                )
                results.append({
                    'platform': 'Reddit',
                    'title': self.clean(title),
                    'content': self.clean(post.get('selftext', '') or '')[:500],
                    'url': link,
                    'date': date,
                    'source': 'r/' + post.get('subreddit', ''),
                    'keyword': keyword,
                    'location': location,
                })
                if len(results) >= max_results:
                    break
            self.update_status(f"[Reddit] {len(results)} post ditemukan")
        except Exception as e:
            self.update_status(f"[Reddit] Error: {str(e)[:60]}")
        return results


class ThreadsScraper(BaseScraper):
    def scrape(self, keyword, location='', max_results=25):
        if not keyword:
            return []
        self.update_status(f"[Threads] Mencari '{keyword}'...")
        results = []
        try:
            import sys, os
            scraper_dir = os.path.dirname(os.path.abspath(__file__))
            if scraper_dir not in sys.path:
                sys.path.insert(0, scraper_dir)
            from threads_lib import Threads, ScrapeError as ThreadsScrapeError
            threads = Threads()
            posts = threads.search(keyword, limit=min(max_results, 25))
            for post in posts:
                text = post.get('text', '') or ''
                username = post.get('username', '')
                code = post.get('code', '')
                date_raw = post.get('created_at', '')
                date = date_raw[:16].replace('T', ' ') if date_raw else ''
                results.append({
                    'platform': 'Threads',
                    'title': self.clean(text)[:120],
                    'content': self.clean(text)[:500],
                    'url': post.get('url') or f"https://www.threads.com/@{username}/post/{code}",
                    'date': date,
                    'source': f"@{username}",
                    'keyword': keyword,
                    'location': location,
                })
            self.update_status(f"[Threads] {len(results)} post ditemukan")
        except Exception as e:
            self.update_status(f"[Threads] Error: {str(e)[:80]}")
        return results


# Twitter/X: BLIPBIRD_API_KEY opts into paid search and bypasses the legacy key.
# API key stored in config.json under api_keys.twitter_api_io,
# or env var TWITTER_API_IO_KEY.
# ─────────────────────────────────────────────────────────────
class TwitterScraper(BaseScraper):
    _API = 'https://api.twitterapi.io/twitter/tweet/advanced_search'

    def scrape(self, keyword, location='', max_results=20):
        if not keyword:
            return []
        blipbird_key = os.environ.get('BLIPBIRD_API_KEY', '').strip()
        key = blipbird_key or (
            _load_scraper_config().get('api_keys', {}).get('twitter_api_io', '').strip()
            or os.environ.get('TWITTER_API_IO_KEY', '')
        )
        if not key:
            self.update_status('[Twitter] API key belum dikonfigurasi')
            return []
        self.update_status(f"[Twitter] Mencari '{keyword}'...")
        results = []
        try:
            query = keyword
            if location:
                query += f' {location}'
            params = {
                'query': query,
                'queryType': 'Latest',
            }
            if not blipbird_key:
                params['count'] = min(max_results, 20)
            resp = self.session.get(
                'https://api.blipbird.com/twitter/tweet/advanced_search' if blipbird_key else self._API,
                params=params,
                allow_redirects=False,
                headers={'X-API-Key': key},
                timeout=20,
            )
            if resp.status_code == 401:
                self.update_status('[Twitter] API key tidak valid')
                return []
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict) or payload.get('status') == 'error' or not isinstance(payload.get('tweets'), list):
                self.update_status('[Twitter] Respons pencarian tidak valid')
                return []
            tweets = payload['tweets']
            for t in tweets:
                author = t.get('author', {})
                username = author.get('userName', '') or author.get('name', '')
                created = t.get('createdAt', '')
                date = self._parse_date(created)  # ISO/legacy formats, converted to WIB
                text = t.get('text', '')
                url = t.get('url', '') or f"https://x.com/{username}/status/{t.get('id', '')}"
                results.append({
                    'platform': 'Twitter',
                    'title': self.clean(text)[:120],
                    'content': self.clean(text)[:500],
                    'url': url,
                    'date': date,
                    'source': f'@{username}',
                    'keyword': keyword,
                    'location': location,
                })
                if len(results) >= max_results:
                    break
            self.update_status(f"[Twitter] {len(results)} tweet ditemukan")
        except Exception as e:
            self.update_status(f"[Twitter] Error: {str(e)[:60]}")
        return results


# TikTok via Apify clockworks/free-tiktok-scraper (managed, $1/1k results).
# API token stored in config.json under api_keys.apify,
# or env var APIFY_TOKEN.
# Runs the actor synchronously with a 60s timeout per request.
# ─────────────────────────────────────────────────────────────
class TikTokScraper(BaseScraper):
    _ACTOR = 'clockworks~free-tiktok-scraper'
    _API   = f'https://api.apify.com/v2/acts/{_ACTOR}/run-sync-get-dataset-items'

    def scrape(self, keyword, location='', max_results=20):
        if not keyword:
            return []
        token = (
            _load_scraper_config().get('api_keys', {}).get('apify', '').strip()
            or os.environ.get('APIFY_TOKEN', '')
        )
        if not token:
            self.update_status('[TikTok] API token belum dikonfigurasi')
            return []
        self.update_status(f"[TikTok] Mencari '{keyword}'...")
        results = []
        try:
            payload = {
                'searchQueries': [keyword],
                'resultsPerPage': min(max_results, 30),
                'shouldDownloadCovers': False,
                'shouldDownloadSlideshowImages': False,
                'shouldDownloadSubtitles': False,
                'shouldDownloadVideos': False,
            }
            resp = self.session.post(
                self._API,
                json=payload,
                params={'token': token, 'timeout': 60, 'memory': 256},
                timeout=90,
            )
            if resp.status_code == 401:
                self.update_status('[TikTok] API token tidak valid')
                return []
            resp.raise_for_status()
            items = resp.json()
            for item in items:
                text = item.get('text', '') or item.get('desc', '') or ''
                author = item.get('authorMeta', {}) or {}
                username = author.get('name', '') or item.get('author', {}).get('uniqueId', '')
                video_id = item.get('id', '')
                url = item.get('webVideoUrl', '') or f"https://www.tiktok.com/@{username}/video/{video_id}"
                created = item.get('createTimeISO', '') or ''
                date = self._parse_date(created)  # ISO/legacy formats, converted to WIB
                results.append({
                    'platform': 'TikTok',
                    'title': self.clean(text)[:120],
                    'content': self.clean(text)[:500],
                    'url': url,
                    'date': date,
                    'source': f'@{username}',
                    'keyword': keyword,
                    'location': location,
                })
                if len(results) >= max_results:
                    break
            self.update_status(f"[TikTok] {len(results)} video ditemukan")
        except Exception as e:
            self.update_status(f"[TikTok] Error: {str(e)[:60]}")
        return results


SCRAPERS = {
    'Google News': GoogleNewsScraper,
    'News Sites':  NewsSitesScraper,
    'GDELT':       GDELTScraper,
    'YouTube':     YouTubeScraper,
    'Wikipedia':   WikipediaScraper,
    'OpenAlex':    OpenAlexScraper,
    'Semantic Scholar': SemanticScholarScraper,
    'arXiv':       ArxivScraper,
    'Crossref':    CrossrefScraper,
    'Kaskus':      KaskusScraper,
    'Kompas':      KompasScraper,
    'Liputan6':    Liputan6Scraper,
    'GitHub':      GitHubScraper,
    'Reddit':      RedditScraper,
    'Threads':     ThreadsScraper,
    'Twitter':     TwitterScraper,
    'TikTok':      TikTokScraper,
}


# ─────────────────────────────────────────────────────────────
# Full-text article extraction (opt-in). trafilatura when available,
# BeautifulSoup paragraph fallback otherwise. News sources only.
# ─────────────────────────────────────────────────────────────
FULLTEXT_PLATFORMS = {'Google News', 'News Sites', 'GDELT'}


def _get_public(url, timeout, max_hops=5):
    """GET that re-checks the SSRF guard on every redirect hop."""
    return safe_get(url, timeout, max_hops=max_hops, headers={'User-Agent': BROWSER_UA})


def fetch_full_text(url, timeout=12):
    if not url:
        return ''
    try:
        resp = _get_public(url, timeout)
        if resp is None or resp.status_code != 200 or not resp.text:
            return ''
        html = resp.text
        try:
            import trafilatura
            txt = trafilatura.extract(html, include_comments=False, include_tables=False)
            if txt and len(txt) > 120:
                return txt.strip()
        except Exception:
            pass
        # Fallback: strip chrome, join meaningful paragraphs
        soup = BeautifulSoup(html, 'html.parser')
        for tag in soup(['script', 'style', 'nav', 'header', 'footer', 'aside', 'form', 'figure']):
            tag.decompose()
        root = soup.find('article') or soup.find('main') or soup.body
        if not root:
            return ''
        paras = [p.get_text(' ', strip=True) for p in root.find_all('p')]
        return '\n'.join(p for p in paras if len(p) > 40).strip()
    except Exception:
        return ''


def enrich_full_text(results, gui_callback=None, cap=40, workers=6):
    """Fetch full article text for news results, in parallel. Sets r['full_text']."""
    for r in results:
        r.setdefault('full_text', '')
    targets = [r for r in results
               if r.get('url') and r.get('platform') in FULLTEXT_PLATFORMS][:cap]
    if not targets:
        return results
    done = [0]
    stop = [False]

    def work(r):
        if stop[0]:
            return r
        r['full_text'] = fetch_full_text(r['url'])
        done[0] += 1
        if gui_callback and done[0] % 5 == 0:
            try:
                gui_callback(f"Teks lengkap: {done[0]}/{len(targets)}")
            except Exception as e:
                if str(e) != CANCELLED:
                    raise
                stop[0] = True  # queued fetches see this and skip
        return r

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(work, targets))
    if stop[0]:
        raise RuntimeError(CANCELLED)
    if gui_callback:
        got = sum(1 for r in targets if r.get('full_text'))
        gui_callback(f"Teks lengkap selesai: {got}/{len(targets)} artikel")
    return results


class UnifiedScraper:
    def __init__(self, gui_callback=None):
        self.gui_callback = gui_callback
        self.results = []

    def scrape_keywords(self, keywords, locations, selected_platforms, date_from=None, date_to=None):
        self.results = []
        total_kw = len(keywords)
        total_loc = len(locations)
        platform_counts = {}

        for ki, keyword in enumerate(keywords, 1):
            for li, location in enumerate(locations, 1):
                loc_label = f" [{location}]" if location else ""
                if self.gui_callback:
                    self.gui_callback(
                        f"Keyword {ki}/{total_kw}: '{keyword}'{loc_label} - "
                        f"memproses {len(selected_platforms)} platform..."
                    )
                for platform_name in selected_platforms:
                    scraper_cls = SCRAPERS.get(platform_name)
                    if not scraper_cls:
                        continue
                    try:
                        scraper = scraper_cls(gui_callback=self.gui_callback)
                        scraper.date_from = date_from
                        scraper.date_to = date_to
                        platform_results = scraper.scrape(keyword, location)
                        count = len(platform_results)
                        platform_counts[platform_name] = platform_counts.get(platform_name, 0) + count
                        for r in platform_results:
                            r['id'] = len(self.results) + 1
                            self.results.append(r)
                        if self.gui_callback:
                            self.gui_callback(
                                f"✓ {platform_name}: {count} hasil | Total: {len(self.results)}"
                            )
                        scraper.delay(0.4, 1.0)
                    except Exception as e:
                        platform_counts[platform_name] = platform_counts.get(platform_name, 0)
                        if self.gui_callback:
                            self.gui_callback(
                                f"✗ {platform_name}: {str(e)[:60]}"
                            )

        # Dedup across sources (same URL or identical title)
        before = len(self.results)
        self.results = self._dedup(self.results)

        # Relevance filter: artikel harus mengandung >=1 token keyword di title/content
        self.results = self._filter_relevant(self.results)

        for i, r in enumerate(self.results, 1):
            r['id'] = i

        summary = " | ".join(f"{p}: {c}" for p, c in platform_counts.items())
        removed = before - len(self.results)
        if self.gui_callback:
            extra = f" ({removed} duplikat+irrelevant dibuang)" if removed else ""
            self.gui_callback(f"Selesai! {len(self.results)} hasil{extra} - {summary}")
        return self.results

    # Platforms whose results are already keyword-filtered by the source engine
    # (API/search-query-based) — skip relevance check for them.
    _TRUSTED_PLATFORMS = {
        'Google News', 'GDELT', 'Reddit', 'YouTube',
        'OpenAlex', 'Semantic Scholar', 'arXiv', 'Crossref',
        'GitHub',  # matched on README text, which the relevance check can't see
    }

    # Common Indonesian + English stopwords to ignore when tokenizing a keyword
    _STOPWORDS = {
        'dan','atau','yang','di','ke','dari','untuk','dengan','ini','itu',
        'pada','adalah','dalam','sebagai','tidak','akan','sudah','juga',
        'the','and','or','in','on','of','for','to','a','an','is','are',
        'was','were','with','as','at','by','from',
    }

    @classmethod
    def _kw_tokens(cls, keyword):
        """Return meaningful tokens from a keyword string."""
        return [
            t for t in re.findall(r'\w+', keyword.lower())
            if t not in cls._STOPWORDS and len(t) > 1
        ]

    @classmethod
    def _is_relevant(cls, r):
        """Return True if title or content contains at least one keyword token."""
        platform = r.get('platform', '')
        if platform in cls._TRUSTED_PLATFORMS:
            return True
        kw = r.get('keyword', '')
        tokens = cls._kw_tokens(kw)
        if not tokens:
            return True
        text = ((r.get('title') or '') + ' ' + (r.get('content') or '')).lower()
        return any(tok in text for tok in tokens)

    def _filter_relevant(self, results):
        return [r for r in results if self._is_relevant(r)]

    @staticmethod
    def _norm(s):
        return re.sub(r'\s+', ' ', re.sub(r'[^\w\s]', '', (s or '').lower())).strip()

    def _dedup(self, results):
        seen_url, seen_title, out = set(), set(), []
        for r in results:
            url = (r.get('url') or '').strip().rstrip('/').lower()
            tkey = self._norm(r.get('title'))
            if (url and url in seen_url) or (tkey and tkey in seen_title):
                continue
            if url:
                seen_url.add(url)
            if tkey:
                seen_title.add(tkey)
            out.append(r)
        return out
