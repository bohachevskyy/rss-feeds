"""Dario Amodei posts and essays -> feeds/dario.xml

darioamodei.com has no feed. Each run merges article links from the homepage,
the sitemap, llms.txt and the extra_urls list in the state file, fetches only
URLs not seen before, and rebuilds the feed from the state file.

    python3 -m rssfeeds.dario
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

from .common import FEEDS, PAGES_BASE, STATE, build_rss, http_get, log, write_atomic, write_feed

SITE = "https://darioamodei.com"
SOURCES = {
    "homepage": "https://www.darioamodei.com/",
    "sitemap": "https://www.darioamodei.com/sitemap.xml",
    "llms.txt": "https://darioamodei.com/llms.txt",
}
ARTICLE_PATH = re.compile(r"^/(post|essay)/[A-Za-z0-9][A-Za-z0-9_-]*$")
STATE_FILE = STATE / "dario.json"
FEED_FILE = FEEDS / "dario.xml"


def canonical(href: str) -> str | None:
    p = urlparse(urljoin(SITE + "/", href.strip()))
    if p.netloc not in ("darioamodei.com", "www.darioamodei.com"):
        return None
    path = p.path.rstrip("/")
    return SITE + path if ARTICLE_PATH.match(path) else None


def links_from_homepage(html: str) -> set[str]:
    # The "Essays" and "Short posts" lists are plain <a href="/essay/..."> and "/post/..." links.
    return {u for u in map(canonical, re.findall(r'href="([^"]+)"', html)) if u}


def links_from_sitemap(xml: str) -> set[str]:
    return {u for u in map(canonical, re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml)) if u}


def links_from_llms_txt(text: str) -> set[str]:
    if text.lstrip().lower().startswith(("<!doctype", "<html")):
        raise ValueError("served an HTML page, not llms.txt")
    found = re.findall(r"\]\(([^)\s]+)\)", text)
    found += re.findall(r"https?://(?:www\.)?darioamodei\.com/\S+", text)
    return {u for u in map(canonical, (f.rstrip(".,;)>") for f in found)) if u}


class ArticleParser(HTMLParser):
    """Pulls the <h1> title, the first <time datetime> and the first plain <p>
    after the title. Footnote markers (<sup>…</sup>) are skipped."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.og_title = ""
        self.date = ""
        self.paragraph = ""
        self._in = None
        self._buf = []
        self._sup = 0
        self._seen_h1 = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and a.get("property") == "og:title":
            self.og_title = a.get("content") or ""
        elif tag == "time" and not self.date:
            self.date = a.get("datetime") or ""
        elif tag == "sup":
            self._sup += 1
        elif self._in is None and tag == "h1" and not self.title:
            self._in, self._buf = "h1", []
        elif self._in is None and tag == "p" and self._seen_h1 and not self.paragraph and "class" not in a:
            self._in, self._buf = "p", []

    def handle_endtag(self, tag):
        if tag == "sup":
            self._sup = max(0, self._sup - 1)
        elif tag == self._in:
            text = " ".join("".join(self._buf).split())
            if tag == "h1":
                self.title, self._seen_h1 = text, True
            elif text:
                self.paragraph = text
            self._in = None

    def handle_data(self, data):
        if self._in and not self._sup:
            self._buf.append(data)


def fetch_article(url: str) -> dict:
    p = ArticleParser()
    p.feed(http_get(url))
    title = p.title or re.sub(r"^Dario Amodei\s*[—–-]\s*", "", p.og_title).strip()
    if not title:
        raise ValueError("no title found")
    date = ""
    if re.match(r"^\d{4}-\d{2}-\d{2}", p.date):
        date = p.date[:10]
    return {"title": title, "date": date, "summary": p.paragraph}


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"extra_urls": [], "items": {}}


def save_state(state: dict):
    write_atomic(STATE_FILE, (json.dumps(state, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode())


def build_feed(state: dict) -> bytes:
    def when(meta):
        return datetime.fromisoformat(meta.get("date") or meta["first_seen"]).replace(tzinfo=timezone.utc)

    entries = sorted(state["items"].items(), key=lambda kv: (when(kv[1]), kv[0]), reverse=True)
    items = [dict(title=m["title"], link=u, guid=u, guid_permalink=True, date=when(m),
                  description=m.get("summary") or "") for u, m in entries]
    return build_rss(dict(title="Dario Amodei — posts and essays", link=SITE + "/",
                          description="New posts and essays on darioamodei.com (unofficial feed).",
                          self_url=f"{PAGES_BASE}/feeds/dario.xml"), items)


def main() -> int:
    state = load_state()
    found, ok_sources = set(), 0
    parsers = {"homepage": links_from_homepage, "sitemap": links_from_sitemap, "llms.txt": links_from_llms_txt}
    for name, url in SOURCES.items():
        try:
            links = parsers[name](http_get(url))
            ok_sources += 1
            log(f"dario: {name}: {len(links)} article links")
            found |= links
        except Exception as e:  # one broken source must not stop the others
            log(f"dario: WARNING {name} ({url}): {e}")
    extra = {u for u in map(canonical, state.get("extra_urls", [])) if u}
    found |= extra
    if not ok_sources:
        log("dario: WARNING no source could be read; only extra_urls are checked")

    today = datetime.now(timezone.utc).date().isoformat()
    new = sorted(found - set(state["items"]))
    failed = 0
    for url in new:
        try:
            meta = fetch_article(url)
        except Exception as e:  # not marked as seen, so the next run retries
            failed += 1
            log(f"dario: WARNING could not read {url}: {e}")
            continue
        meta["first_seen"] = today
        state["items"][url] = meta
        log(f"dario: new {url} — {meta['title']} ({meta['date'] or 'no date'})")

    save_state(state)
    changed = write_feed(FEED_FILE, build_feed(state))
    log(f"dario: {len(state['items'])} items, {len(new) - failed} new, "
        f"{'feed updated' if changed else 'feed unchanged'}")
    return 1 if failed or not ok_sources else 0


if __name__ == "__main__":
    sys.exit(main())
