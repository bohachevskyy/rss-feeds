"""Shared helpers: HTTP fetch, RSS 2.0 writing and validation."""
from __future__ import annotations

import email.utils
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
FEEDS = ROOT / "feeds"
STATE = ROOT / "state"
PAGES_BASE = "https://bohachevskyy.github.io/rss-feeds"
USER_AGENT = "rss-feeds/1.0 (+https://github.com/bohachevskyy/rss-feeds)"

ATOM = "http://www.w3.org/2005/Atom"
CONTENT = "http://purl.org/rss/1.0/modules/content/"
ET.register_namespace("atom", ATOM)
ET.register_namespace("content", CONTENT)


def log(*args):
    print(*args, file=sys.stderr, flush=True)


def http_get(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        return resp.read().decode(charset, errors="replace")


def rfc822(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return email.utils.format_datetime(dt.astimezone(timezone.utc), usegmt=True)


def build_rss(channel: dict, items: list[dict]) -> bytes:
    """channel: title, link, description, self_url. items: title, link, guid,
    guid_permalink, date (datetime), description, content_html (optional).
    The output only depends on the inputs, so unchanged feeds give identical bytes."""
    rss = ET.Element("rss", {"version": "2.0"})
    ch = ET.SubElement(rss, "channel")
    ET.SubElement(ch, "title").text = channel["title"]
    ET.SubElement(ch, "link").text = channel["link"]
    ET.SubElement(ch, "description").text = channel["description"]
    ET.SubElement(ch, "language").text = channel.get("language", "en")
    ET.SubElement(ch, f"{{{ATOM}}}link",
                  {"href": channel["self_url"], "rel": "self", "type": "application/rss+xml"})
    dates = [it["date"] for it in items if it.get("date")]
    if dates:
        ET.SubElement(ch, "lastBuildDate").text = rfc822(max(dates))
    for it in items:
        el = ET.SubElement(ch, "item")
        ET.SubElement(el, "title").text = it["title"]
        if it.get("link"):
            ET.SubElement(el, "link").text = it["link"]
        ET.SubElement(el, "guid", {"isPermaLink": "true" if it.get("guid_permalink") else "false"}).text = it["guid"]
        if it.get("date"):
            ET.SubElement(el, "pubDate").text = rfc822(it["date"])
        if it.get("description"):
            ET.SubElement(el, "description").text = it["description"]
        if it.get("content_html"):
            ET.SubElement(el, f"{{{CONTENT}}}encoded").text = it["content_html"]
    ET.indent(rss, space="  ")
    return b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(rss, encoding="utf-8") + b"\n"


def _is_http_url(s: str | None) -> bool:
    p = urlparse(s or "")
    return p.scheme in ("http", "https") and bool(p.netloc)


def validate_rss(data: bytes) -> list[str]:
    """Return a list of problems; empty means the document is valid RSS 2.0."""
    errors = []
    if shutil.which("xmllint"):
        r = subprocess.run(["xmllint", "--noout", "-"], input=data, capture_output=True)
        if r.returncode != 0:
            errors.append("xmllint: " + r.stderr.decode(errors="replace").strip()[:500])
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        return errors + [f"not well-formed XML: {e}"]
    if root.tag != "rss" or root.get("version") != "2.0":
        errors.append("root element must be <rss version=\"2.0\">")
    channels = root.findall("channel")
    if len(channels) != 1:
        return errors + [f"expected exactly one <channel>, found {len(channels)}"]
    ch = channels[0]
    for tag in ("title", "link", "description"):
        if not (ch.findtext(tag) or "").strip():
            errors.append(f"channel <{tag}> is missing or empty")
    if not _is_http_url(ch.findtext("link")):
        errors.append("channel <link> is not an http(s) URL")
    for tag in ("lastBuildDate", "pubDate"):
        if ch.find(tag) is not None and not _parse_date(ch.findtext(tag)):
            errors.append(f"channel <{tag}> is not an RFC 822 date")
    guids = set()
    for i, it in enumerate(ch.findall("item"), 1):
        if not ((it.findtext("title") or "").strip() or (it.findtext("description") or "").strip()):
            errors.append(f"item {i}: needs a <title> or <description>")
        if it.find("link") is not None and not _is_http_url(it.findtext("link")):
            errors.append(f"item {i}: <link> is not an http(s) URL")
        if it.find("pubDate") is not None and not _parse_date(it.findtext("pubDate")):
            errors.append(f"item {i}: <pubDate> is not an RFC 822 date")
        g = it.find("guid")
        if g is not None:
            if g.text in guids:
                errors.append(f"item {i}: duplicate <guid> {g.text}")
            guids.add(g.text)
            if g.get("isPermaLink", "true") == "true" and not _is_http_url(g.text):
                errors.append(f"item {i}: permalink <guid> is not an http(s) URL")
    return errors


def _parse_date(s: str | None):
    try:
        return email.utils.parsedate_to_datetime(s or "")
    except (TypeError, ValueError):
        return None


def write_feed(path: Path, data: bytes) -> bool:
    """Validate and atomically replace `path`. Returns True when the file changed."""
    errors = validate_rss(data)
    if errors:
        raise ValueError(f"{path.name} failed validation:\n  " + "\n  ".join(errors))
    if path.exists() and path.read_bytes() == data:
        return False
    write_atomic(path, data)
    return True


def write_atomic(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)
