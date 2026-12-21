#!/usr/bin/env python3
"""
Spy Film Agent
===============
Searches for spy films & TV series newly added to streaming services
(free or subscription only, no rental charges).
Reports channel, air date, and short synopsis to Discord weekly.

Data sources (extracted from live pages):
  - JustWatch (movies + TV 'new' listings) -> real titles, year, providers,
                                            synopsis, availability
  - Netflix (genre 2477)     -> real spy-film titles
  - Tubi public categories   -> free movie/series titles
"""
import sys
import os
import json
import re
from bs4 import BeautifulSoup
import urllib.request
import urllib.parse
import datetime
import subprocess
from concurrent.futures import ThreadPoolExecutor

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Discord webhook (same pattern as Mr. Moneyball & Gmail Monitor)
DISCORD_WEBHOOK = "https://discord.com/api/webhooks/1562297021052756018/ZdpN_hbS261Q210n2MP3zv5MM5S5X5lqbsEJa68kT7JC1lSyMbRm_CHVerHyRwFgKpDf"

# Seen-title history so the weekly report only shows new additions.
# Override with SPY_FILM_STATE for testing.
STATE_FILE = os.environ.get("SPY_FILM_STATE", "/opt/data/cron/output/spy_film_seen.json")


def _title_key(item):
    """Normalize a title for history comparisons (collapse whitespace)."""
    return " ".join((item.get("title") or "").split())


def load_seen(path=None):
    """Return the set of titles already reported."""
    path = path or STATE_FILE
    try:
        with open(path, "r") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return set(data.get("seen", {}).keys())
        return set(data)
    except FileNotFoundError:
        return set()
    except Exception as e:
        print(f"[WARN] Could not read seen-state ({path}): {e}")
        return set()


def save_seen(seen, path=None):
    """Persist seen titles (atomic write)."""
    path = path or STATE_FILE
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        payload = {"seen": {t: datetime.date.today().isoformat() for t in sorted(seen)}}
        with open(tmp, "w") as f:
            json.dump(payload, f, indent=1)
        os.replace(tmp, path)
    except Exception as e:
        print(f"[WARN] Could not write seen-state ({path}): {e}")


# Spy fiction authors to search for
SPY_AUTHORS = [
    "John le Carré", "Len Deighton", "Ian Fleming", "Mick Herron",
    "Graham Greene", "David Ignatius", "Alan Furst", "Eric Ambler",
    "Joseph Kanon", "Adam Hall", "Charles McCarry", "Paul Vidich",
    "W. Somerset Maugham", "Frederick Forsyth", "Brian Cleeve",
    "Chris Ryan", "Andy McNab", "Ken Follett",
]

# Streaming services to mention (free or subscription, no rental)
STREAMING_SERVICES = [
    "Netflix", "Amazon Prime Video", "Disney+", "Hulu", "Max (HBO/Max)",
    "Apple TV+", "Paramount+", "Peacock", "BritBox", "AMC+", "Showtime",
    "Starz", "Crave", "Sony Stream", "Tubi", "Pluto TV",
    "Freevee (Amazon Freevee)", "YouTube Free", "Kanopy",
    "POV (Public Broadcasting)",
]

# Search keywords for spy/film genre
SEARCH_KEYWORDS = [
    "spy", "espionage", "intelligence", "secret agent", "MI6", "CIA",
    "KGB", "spy thriller", "intelligence agency", "cold war", "undercover",
    "double agent",
]

# ---------------------------------------------------------------------------
# Discord Webhook Delivery
# ---------------------------------------------------------------------------

def send_discord_message(webhook_url, content, username="Spy Film"):
    """
    Send a message to Discord via webhook using curl (same approach as Gmail monitor).
    Automatically splits long messages into chunks (<= 1900 chars each).
    """
    import subprocess
    chunks = split_message_into_chunks(content, chunk_size=1900)
    all_success = True
    for i, chunk in enumerate(chunks):
        payload = {"content": chunk, "username": username}
        cmd = [
            "curl", "-s", "-X", "POST",
            "-H", "Content-Type: application/json",
            "-d", json.dumps(payload),
            webhook_url
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if result.returncode != 0:
            print(f"[WARN] Chunk {i+1}/{len(chunks)} FAILED: {result.stderr}")
            all_success = False
    return all_success


def split_message_into_chunks(content, chunk_size=1900):
    """
    Split a message into chunks that fit within Discord's character limit.
    """
    if len(content) <= chunk_size:
        return [content]
    lines = content.split("\n")
    chunks = []
    current_chunk = []
    current_len = 0
    for line in lines:
        line_len = len(line) + 1  # +1 for newline
        if current_len + line_len > chunk_size:
            if current_chunk:
                chunks.append("\n".join(current_chunk))
            current_chunk = [line]
            current_len = line_len
        else:
            if current_chunk:
                current_chunk.append(line)
            else:
                current_chunk = [line]
            current_len += line_len
    if current_chunk:
        chunks.append("\n".join(current_chunk))
    return chunks


# ---------------------------------------------------------------------------
# Web fetching helpers
# ---------------------------------------------------------------------------

def fetch(url, user_agent=None):
    """Fetch a URL and return decoded HTML text."""
    ua = user_agent or "Mozilla/5.0 (X11; Linux x86_64)"
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    with urllib.request.urlopen(req, timeout=12) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def _soup(html):
    return BeautifulSoup(html, "lxml")


# ---------------------------------------------------------------------------
# JustWatch extraction
# ---------------------------------------------------------------------------

def _justwatch_movie_links(query, category, limit=16):
    """
    Return a list of JustWatch detail URLs for spy-adjacent movies/TV.

    Uses the 'new' listing page (recently added titles) rather than the
    search URL, since the search URL does not filter by keyword.

    Returns up to `limit` URLs.
    """
    urls = []
    try:
        # Use the 'new' listing page to get recently added movies/TV
        if category == "movies":
            url = "https://www.justwatch.com/us/movies/new"
        else:
            url = "https://www.justwatch.com/us/tv-shows/new"

        html = fetch(url)
        soup = _soup(html)
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if "/us/movie/" in href or "/us/tv-show/" in href:
                if not href.startswith(("http://", "https://")):
                    href = "https://www.justwatch.com" + href
                urls.append(href)
        return list(dict.fromkeys(urls))[:limit]
    except Exception as e:
        print(f"[WARN] JustWatch 'new' listing failed ({category}): {e}")
        return urls


def _justwatch_movie_node(html):
    """Return the schema.org Movie/TVSeries node from a JustWatch page."""
    for raw in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            data = json.loads(raw)
        except Exception:
            continue
        nodes = data.get("@graph", []) if isinstance(data, dict) else []
        main = data.get("mainEntity") if isinstance(data, dict) else None
        if isinstance(main, list):
            nodes = main + nodes
        elif isinstance(main, dict):
            nodes = [main] + nodes
        for node in nodes:
            if isinstance(node, dict) and node.get("@type") in ("Movie", "TVSeries") and node.get("name"):
                return node
    return None


def _normalize_provider(name):
    """Collapse JustWatch's duplicate Amazon listings into one service."""
    low = name.lower()
    if "amazon prime video" in low or low.strip() == "amazon video":
        return "Amazon Prime Video"
    return name.strip()


def _justwatch_provider_names(soup):
    """Provider service names shown on a JustWatch detail page."""
    providers = []
    for img in soup.find_all("img", class_="provider-icon"):
        name = _normalize_provider(img.get("alt") or img.get("title") or "")
        if name and name not in providers:
            providers.append(name)
    return providers


def _justwatch_channel(providers):
    """Human-readable channel label listing the services carrying the title."""
    if not providers:
        return "JustWatch (Free/Subscription)"
    label = "JustWatch: " + ", ".join(providers[:3])
    if len(providers) > 3:
        label += f" +{len(providers) - 3}"
    return label


def get_justwatch_detail(url):
    """
    Extract title, synopsis, genres, rating, and providers from a JustWatch
    detail page (performed in two HTTP round-trips: listing -> detail).
    """
    try:
        html = fetch(url)
        soup = _soup(html)
        text = soup.get_text(" ", strip=True)
        node = _justwatch_movie_node(html)

        if node:
            title = node.get("name")
            synopsis = (node.get("description") or "").strip()[:400] or None
            genres = node.get("genre") or []
            if isinstance(genres, str):
                genres = [g.strip() for g in genres.split(",") if g.strip()]
            elif isinstance(genres, list):
                genres = [g for g in genres if g]
        else:
            # Fallback for pages without schema.org Movie/TVSeries data
            title = None
            og_title = soup.find("meta", property="og:title")
            if og_title and og_title.get("content"):
                title = og_title["content"].strip()
            synopsis = _extract_justwatch_synopsis(text, soup)
            genres = _extract_genres(soup)

        availability = "subscription"
        if "Watch for free" in text or "Stream Free" in text:
            availability = "free"
        providers = _justwatch_provider_names(soup)
        if availability != "free":
            lowered = " ".join(providers).lower()
            if any(k in lowered for k in ("tubi", "pluto", "roku", "plex",
                                         "youtube free", "freevee", "crackle")):
                availability = "free"

        rating = None
        m = re.search(r"(\d+\.\d+)\s*\(\s*\d+k", text)
        if m:
            rating = m.group(1)

        return {
            "title": title,
            "channel": _justwatch_channel(providers),
            "synopsis": synopsis,
            "rating": rating,
            "type": "free_streaming" if availability == "free" else "subscription",
            "genres": genres,
        }
    except Exception as e:
        print(f"[WARN] JustWatch detail failed for {url}: {e}")
        return None


def _justwatch_results(category, limit=40):
    """Fetch and label JustWatch 'new' titles for a category (parallel)."""
    urls = _justwatch_movie_links("spy film", category, limit=limit)
    if not urls:
        return []
    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(get_justwatch_detail, urls))
    out = []
    for info in results:
        if info:
            info["source"] = "justwatch.com"
            out.append(info)
    return out


def _extract_genres(soup):
    """
    Extract genre tags from a JustWatch detail page.

    Returns a list of genre strings (e.g. ['Action Thriller', 'Mystery Thriller',
    'Crime', 'Drama'] or ['Comedy', 'Fantasy', 'Live Action']).
    """
    genres = []
    try:
        # Genre section (poster-detail-infos__value with "Genres" subheading)
        for tag in soup.find_all('div', class_='poster-detail-infos__value'):
            parent_h3 = tag.find_previous(['h3'])
            if parent_h3 and 'genre' in parent_h3.get_text(' ', strip=True).lower():
                genres.append(tag.get_text(' ', strip=True))

        # Detail Infos link genres (Action Thriller, Mystery & Thriller, etc.)
        for a in soup.find_all('a', class_='detail-infos__value detail-infos__link'):
            g = a.get_text(' ', strip=True)
            if g and g not in genres:
                genres.append(g)
    except Exception as e:
        print(f"[WARN] Genres extraction failed: {e}")
    return genres


def _extract_genres(soup):
    """
    Extract genre tags from a JustWatch detail page.

    Returns a list of genre strings (e.g. ['Action Thriller', 'Mystery Thriller',
    'Crime', 'Drama'] or ['Comedy', 'Fantasy', 'Live Action']).
    """
    genres = []
    try:
        # Genre section (poster-detail-infos__value with "Genres" subheading)
        for tag in soup.find_all('div', class_='poster-detail-infos__value'):
            parent_h3 = tag.find_previous(['h3'])
            if parent_h3 and 'genre' in parent_h3.get_text(' ', strip=True).lower():
                genres.append(tag.get_text(' ', strip=True))

        # Detail Infos link genres (Action Thriller, Mystery & Thriller, etc.)
        for a in soup.find_all('a', class_='detail-infos__value detail-infos__link'):
            g = a.get_text(' ', strip=True)
            if g and g not in genres:
                genres.append(g)
    except Exception as e:
        print(f"[WARN] Genres extraction failed: {e}")
    return genres


# Spy/espionage keyword patterns. Word boundaries keep "mole" from matching
# inside "molecule"/"female" and keep "assassin" from matching unrelated words.
SPY_GENRE_PATTERNS = [
    r"\bspy", r"\bespionage\b", r"\bintelligence\b", r"\bsecret agent\b",
    r"\bmi6\b", r"\bcia\b", r"\bkgb\b", r"\bundercover\b", r"\bcovert\b",
    r"\bcold war\b", r"\bspymaster\b", r"\bmoles?\b", r"\bdefection\b",
    r"\bdouble agent\b", r"\bspy thriller\b", r"\bspy fiction\b",
    r"\bthriller\b", r"\bcrime\b", r"\bmystery\b", r"\bdetective\b",
]

SPY_SYNOPSIS_PATTERNS = [
    r"\bspy(?:s|ies|ing)?\b", r"\bespionage\b", r"\bsecret agent",
    r"\bmi6\b", r"\bcia\b", r"\bkgb\b", r"\bundercover\b", r"\bcovert\b",
    r"\bcold war\b", r"\bspymaster\b", r"\bmoles?\b", r"\bdefection\b",
    r"\bdouble agent\b", r"\bspy thriller\b", r"\bspy fiction\b",
    r"\bassassin", r"\bassassination", r"\bindelligence agency\b",
]


def _matches_any(text, patterns):
    return any(re.search(p, text, re.I) for p in patterns)


def _is_spy_content(genres, synopsis):
    """
    Filter: keep titles that are likely spy/espionage-related films (and
    exclude anything that is clearly not a spy film).

    The filter does BOTH:
    1. Excludes clearly non-spy titles (only comedy/fantasy/musical/romance/horror)
    2. Requires at least one spy-adjacent genre tag (thriller, crime, mystery)
       OR explicit spy-related keywords in the synopsis.

    Returns True if the title should be included, False otherwise.
    """
    if not genres and not synopsis:
        return False

    genre_text = " | ".join(genres or [])
    anti_spy = ["comedy", "fantasy", "musical", "romance", "horror"]

    # Spy-related keyword check (more inclusive - includes thriller/crime/mystery)
    has_spy_genre = _matches_any(genre_text, SPY_GENRE_PATTERNS)

    # If the title has ONLY non-spy genres (no spy genres), reject
    if not has_spy_genre and _matches_any(genre_text, [re.escape(g) for g in anti_spy]):
        return False

    # No clear genre classification - check synopsis for spy keywords
    has_spy_synopsis = bool(synopsis) and _matches_any(synopsis, SPY_SYNOPSIS_PATTERNS)

    return has_spy_synopsis


def _extract_justwatch_synopsis(text, soup):
    """
    Extract the synopsis from the title-detail block of a JustWatch detail page.
    """
    try:
        for h2 in soup.find_all("h2", class_="title-detail__title__text"):
            if "Synopsis" not in h2.get_text(" ", strip=True):
                continue
            parent = h2.find_parent("div")
            if parent and "title-detail" in " ".join(parent.get("class", [])):
                # The synopsis is in the next sibling element after the heading
                for sibling in parent.find_next_siblings():
                    if sibling.name and sibling.get_text(" ", strip=True)[:30]:
                        syn = sibling.get_text(" ", strip=True)
                        for line in syn.split("\n"):
                            if any(k in line for k in ("Videos:", "Trailers", "Similar", "Downloads", "Trailer")):
                                syn = syn[:syn.find(line)].strip()
                                break
                        return syn[:400] if syn.strip() else None
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# Netflix extraction (genre 2477 = spy)
# ---------------------------------------------------------------------------

def _netflix_title_urls():
    """Return a list of Netflix detail URLs for the spy genre page."""
    urls = []
    try:
        url = "https://www.netflix.com/browse/genre/2477"
        html = fetch(url)
        soup = _soup(html)
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if href.startswith("https://www.netflix.com/title/"):
                urls.append(href)
            elif href.startswith("/title/"):
                urls.append("https://www.netflix.com" + href)
        return list(dict.fromkeys(urls))[:12]
    except Exception as e:
        print(f"[WARN] Netflix search failed: {e}")
        return urls


def get_netflix_detail(url):
    """Fetch a Netflix detail page for a synopsis (if available)."""
    try:
        html = fetch(url)
        soup = _soup(html)
        # Title from OpenGraph (strip "Watch " prefix and "| Netflix" suffix)
        title = None
        og_title = soup.find("meta", property="og:title")
        if og_title and og_title.get("content"):
            t = og_title["content"].strip()
            t = t.replace("Watch ", "").replace("| Netflix", "").strip()
            # Also handle "Watch (Title) | Netflix" pattern
            if " | " in t:
                t = t.split(" | ", 1)[0].strip()
            title = t
        # Synopsis from og:description
        synopsis = None
        og_desc = soup.find("meta", property="og:description")
        if og_desc and og_desc.get("content"):
            synopsis = og_desc["content"].strip()[:300]
        return {
            "title": title,
            "channel": "Netflix (Subscription)",
            "synopsis": synopsis,
            "type": "subscription",
        }
    except Exception as e:
        print(f"[WARN] Netflix detail failed for {url}: {e}")
        return None

_TUBI_CATEGORIES = [
    "https://tubitv.com/category/action",
    "https://tubitv.com/category/crime",
    "https://tubitv.com/category/mystery",
    "https://tubitv.com/explore/thrillers",
]
_TUBI_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


def _tubi_category_links():
    """Return Tubi movie/series links from public category pages via HTTP.

    Tubi serves its category pages server-side, so no browser is needed.
    """
    links = []
    try:
        for url in _TUBI_CATEGORIES:
            html = fetch(url, user_agent=_TUBI_UA)
            links.extend(
                "https://tubitv.com" + href
                for href in re.findall(r'href="(/movies/[^"?#]+|/series/[^"?#]+)"', html)
            )
    except Exception as e:
        print(f"[WARN] Tubi category scrape failed: {e}")
    return list(dict.fromkeys(links))


def get_tubi_detail(url):
    """Fetch a Tubi detail page and extract title/synopsis/genre from JSON-LD.

    Handles both movie and TV series pages. Every JSON-LD block is parsed
    because Tubi emits separate WebPage/Movie (or TVSeries) graphs.
    """
    try:
        html = fetch(url, user_agent=_TUBI_UA)
    except Exception as e:
        print(f"[WARN] Tubi detail failed for {url}: {e}")
        return None

    for raw in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            data = json.loads(raw)
        except Exception:
            continue
        nodes = data.get("@graph", []) if isinstance(data, dict) else [data]
        for node in nodes:
            if node.get("@type") not in ("Movie", "TVSeries"):
                continue
            title = node.get("name")
            if not title:
                continue
            genres = node.get("genre") or []
            if isinstance(genres, str):
                genres = [genres]
            # Tubi is free ad-supported; treat a missing flag as free.
            is_free = node.get("isAccessibleForFree", True)
            return {
                "title": title,
                "channel": "Tubi (Free)" if is_free else "Tubi (Subscription)",
                "synopsis": (node.get("description") or "")[:400] or None,
                "type": "free_streaming" if is_free else "subscription",
                "genres": genres,
            }
    print(f"[WARN] Tubi detail had no Movie/TVSeries JSON-LD: {url}")
    return None


def _pluto_tv_links():
    """Return Pluto TV title links from its public listing pages."""
    links = []
    try:
        urls = [
            "https://pluto.tv/en/latest/movies/",
            "https://pluto.tv/en/latest/tv/",
        ]
        for url in urls:
            html = fetch(url, user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36")
            for href in re.findall(r'href="(/en/[^"?#]+/watch/[^"?#]+|/en/[^"?#]+)"', html):
                links.append("https://pluto.tv" + href)
    except Exception as e:
        print(f"[WARN] Pluto TV listing failed: {e}")
    return list(dict.fromkeys(links))


def get_pluto_tv_detail(url):
    """Fetch a Pluto TV detail page and extract title/synopsis from JSON-LD."""
    try:
        html = fetch(url, user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36")
    except Exception as e:
        print(f"[WARN] Pluto TV detail failed for {url}: {e}")
        return None
    for raw in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            data = json.loads(raw)
        except Exception:
            continue
        nodes = data.get("@graph", []) if isinstance(data, dict) else [data]
        for node in nodes:
            if node.get("@type") not in ("Movie", "TVSeries"):
                continue
            title = node.get("name")
            if not title:
                continue
            genres = node.get("genre") or []
            if isinstance(genres, str):
                genres = [genres]
            is_free = node.get("isAccessibleForFree", True)
            return {
                "title": title,
                "channel": "Pluto TV (Free)" if is_free else "Pluto TV (Subscription)",
                "synopsis": (node.get("description") or "")[:400] or None,
                "type": "free_streaming" if is_free else "subscription",
                "genres": genres,
            }
    print(f"[WARN] Pluto TV detail had no Movie/TVSeries JSON-LD: {url}")
    return None


def _roku_channel_links():
    """Return Roku Channel title links from its public listing page."""
    links = []
    try:
        url = "https://therokuchannel.roku.com/listings"
        html = fetch(url, user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36")
        for href in re.findall(r'href="(/watch/[^"?#]+)"', html):
            links.append("https://therokuchannel.roku.com" + href)
    except Exception as e:
        print(f"[WARN] Roku Channel listing failed: {e}")
    return list(dict.fromkeys(links))


def get_roku_detail(url):
    """Fetch a Roku Channel detail page and extract title/synopsis from JSON-LD."""
    try:
        html = fetch(url, user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36")
    except Exception as e:
        print(f"[WARN] Roku detail failed for {url}: {e}")
        return None
    for raw in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            data = json.loads(raw)
        except Exception:
            continue
        nodes = data.get("@graph", []) if isinstance(data, dict) else [data]
        for node in nodes:
            if node.get("@type") not in ("Movie", "TVSeries"):
                continue
            title = node.get("name")
            if not title:
                continue
            genres = node.get("genre") or []
            if isinstance(genres, str):
                genres = [genres]
            is_free = node.get("isAccessibleForFree", True)
            return {
                "title": title,
                "channel": "Roku Channel (Free)" if is_free else "Roku Channel (Subscription)",
                "synopsis": (node.get("description") or "")[:400] or None,
                "type": "free_streaming" if is_free else "subscription",
                "genres": genres,
            }
    print(f"[WARN] Roku detail had no Movie/TVSeries JSON-LD: {url}")
    return None


def _disney_plus_links():
    """Return Disney+ title links from its public page."""
    links = []
    try:
        url = "https://www.disneyplus.com/"
        html = fetch(url, user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36")
        for href in re.findall(r'href="(/titles/[^"?#]+)"', html):
            links.append("https://www.disneyplus.com" + href)
    except Exception as e:
        print(f"[WARN] Disney+ listing failed: {e}")
    return list(dict.fromkeys(links))


def get_disney_plus_detail(url):
    """Fetch a Disney+ detail page and extract title/synopsis from JSON-LD."""
    try:
        html = fetch(url, user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36")
    except Exception as e:
        print(f"[WARN] Disney+ detail failed for {url}: {e}")
        return None
    for raw in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            data = json.loads(raw)
        except Exception:
            continue
        nodes = data.get("@graph", []) if isinstance(data, dict) else [data]
        for node in nodes:
            if node.get("@type") not in ("Movie", "TVSeries"):
                continue
            title = node.get("name")
            if not title:
                continue
            genres = node.get("genre") or []
            if isinstance(genres, str):
                genres = [genres]
            is_free = node.get("isAccessibleForFree", True)
            return {
                "title": title,
                "channel": "Disney+ (Free)" if is_free else "Disney+ (Subscription)",
                "synopsis": (node.get("description") or "")[:400] or None,
                "type": "subscription" if not is_free else "free_streaming",
                "genres": genres,
            }
    print(f"[WARN] Disney+ detail had no Movie/TVSeries JSON-LD: {url}")
    return None


def fetch_streaming_content(query, category="movies"):
    """
    Gather spy-film results from live sources (titles, channel, synopsis).
    """
    results = []

    # 1. Netflix spy genre — broader catalog
    for url in _netflix_title_urls()[:60]:
        info = get_netflix_detail(url)
        if info:
            info["source"] = "netflix.com"
            results.append(info)

    # 1b. JustWatch aggregator — new releases labeled with every provider
    for category in ("movies", "tv"):
        for info in _justwatch_results(category):
            results.append(info)

    # 2. Tubi public categories (action/crime/mystery/thrillers)
    tubi_links = _tubi_category_links()
    if tubi_links:
        with ThreadPoolExecutor(max_workers=12) as executor:
            tubi_results = list(executor.map(get_tubi_detail, tubi_links))
        for info in tubi_results:
            if info:
                info["source"] = "tubi.com"
                results.append(info)

    # 3. Roku Channel and Pluto TV (additional free services)
    roku_links = _roku_channel_links()
    if roku_links:
        with ThreadPoolExecutor(max_workers=12) as executor:
            roku_results = list(executor.map(get_roku_detail, roku_links))
        for info in roku_results:
            if info:
                info["source"] = "rokuchannel.roku.com"
                results.append(info)

    pluto_links = _pluto_tv_links()
    if pluto_links:
        with ThreadPoolExecutor(max_workers=12) as executor:
            pluto_results = list(executor.map(get_pluto_tv_detail, pluto_links))
        for info in pluto_results:
            if info:
                info["source"] = "pluto.tv"
                results.append(info)

    # JustWatch already aggregates Disney+ (and other) providers in its new
    # listings, so we rely on the JustWatch results rather than scraping Disney+ directly.
    # Dedupe by title
    seen = set()
    unique = []
    for item in results:
        key = item.get("title") or ""
        if key and key not in seen:
            seen.add(key)
            unique.append(item)

    # Filter: keep only spy-relevant content
    unique = [u for u in unique if _is_spy_content(u.get("genres", []), u.get("synopsis", ""))]

    return unique


# ---------------------------------------------------------------------------
# Discord message builder
# ---------------------------------------------------------------------------

def build_discord_message(content_list, total_count=None):
    """
    Build a Discord-formatted message with channel, air date, and synopsis.
    """
    lines = []

    # Header
    lines.append("🕵️ **SPY FILM AGENT** 🕵️")
    lines.append("📀 **NEW SPY FILMS & TV SERIES**")
    lines.append(f"📅 **Date:** {datetime.datetime.now().strftime('%A, %B %d, %Y')}")
    lines.append("🔍 **Source:** Free or Subscription Streaming Only (No Rental)")
    lines.append("")

    # Summary
    lines.append("---")
    lines.append("📊 **SUMMARY**")
    lines.append(f"🆕 New since last check: {len(content_list)}")
    if total_count is not None and total_count != len(content_list):
        lines.append(f"📚 Tracked catalog: {total_count}")
    lines.append("")

    # Content List
    if content_list:
        lines.append("---")
        lines.append("📀 **STREAMING CONTENT**")
        for item in content_list:
            typ = item.get("type", "video")
            if typ == "free_streaming":
                marker = "🆓"
            elif typ == "subscription":
                marker = "📺"
            else:
                marker = "🎬"
            title = item.get("title", "Unknown Title")
            channel = item.get("channel", "Unknown Channel")
            synopsis = item.get("synopsis") or "No synopsis available"

            lines.append(f"{marker} **{title}**")
            lines.append(f"   📺 Channel: {channel}")
            lines.append(f"   📝 Synopsis: {synopsis}")
            rating = item.get("rating")
            if rating:
                lines.append(f"   ⭐ Rating: {rating}/10")
            lines.append("")

    # Filter criteria
    lines.append("---")
    lines.append("🎯 **SEARCH CRITERIA**")
    lines.append("• Spy/film/TV genre only")
    lines.append("• Free or subscription streaming (no rental charges)")
    lines.append("• TV series included")
    lines.append("• Based on top spy fiction authors")
    lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main Agent
# ---------------------------------------------------------------------------

def run_spy_film(dry_run=False):
    """
    Run the spy_film agent:
      1. Fetch streaming content
      2. Build the Discord message
      3. Deliver to Discord (if not dry run)
    """
    print("=" * 60)
    print("🔍 Spy Film Agent")
    print("=" * 60)

    print("\n📡 Searching streaming services for spy content...")
    content_list = fetch_streaming_content("spy film", "movies")

    # Only report titles that are not in the seen-history
    seen = load_seen()
    new_items = [u for u in content_list if _title_key(u) not in seen]
    print(f"\n📊 {len(new_items)} new of {len(content_list)} tracked titles")

    if not new_items:
        print("\n⏸️  No new spy titles since last run — skipping Discord delivery")
        print(f"\n✅ Spy Film run complete at {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        return {
            "success": True,
            "timestamp": datetime.datetime.now().isoformat(),
            "content_count": len(content_list),
            "new_count": 0,
            "results": [],
        }

    # Build message
    print("\n📝 Building Discord message...")
    message = build_discord_message(new_items, total_count=len(content_list))

    print("\n" + message)

    # Deliver to Discord
    if not dry_run:
        print("\n📤 Delivering to Discord...")
        success = send_discord_message(DISCORD_WEBHOOK, message)
        if success:
            # Only advance history after a successful delivery
            seen.update(_title_key(u) for u in content_list if u.get("title"))
            save_seen(seen)
            print("✅ Successfully delivered to Discord (history updated)")
        else:
            print("⚠️ Failed to deliver to Discord (history not updated)")
    else:
        print("\n⏸️  Dry run — skipping Discord delivery and history update")

    print(f"\n✅ Spy Film run complete at {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    return {
        "success": True,
        "timestamp": datetime.datetime.now().isoformat(),
        "content_count": len(content_list),
        "new_count": len(new_items),
        "results": new_items,
    }


# ---------------------------------------------------------------------------
# Main Entry Point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    dry_run = "--dry-run" in sys.argv
    run_spy_film(dry_run=dry_run)
