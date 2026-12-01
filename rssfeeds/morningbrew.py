"""Morning Brew daily emails (IMAP) -> feeds/morningbrew.xml

Each run reads the newest issues from crew@morningbrew.com in a dedicated
mailbox and rebuilds the feed from the last MAX_ITEMS of them. Messages are
fetched with BODY.PEEK, so they are not marked as read.

Credentials live outside the repo, in ~/.config/rss-feeds/morningbrew.ini
(or the file named by $RSS_FEEDS_MB_CONFIG):

    [imap]
    host = imap.gmail.com
    user = brew-box@example.com
    # password = ...   (optional; otherwise the Keychain item below is used)
    # keychain_service = rss-feeds-morningbrew
    # folder = INBOX
    # sender = crew@morningbrew.com

    python3 -m rssfeeds.morningbrew                 # from the mailbox
    python3 -m rssfeeds.morningbrew --eml a.eml ... --out /tmp/test.xml
"""
from __future__ import annotations

import argparse
import configparser
import email
import email.policy
import email.utils
import hashlib
import imaplib
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from .common import FEEDS, PAGES_BASE, build_rss, log, write_feed
from .sanitize import clean_html

MAX_ITEMS = 30
FETCH = 45  # newest messages from the sender to look at
SENDER = "crew@morningbrew.com"
CONFIG = Path(os.environ.get("RSS_FEEDS_MB_CONFIG", Path.home() / ".config/rss-feeds/morningbrew.ini"))
FEED_FILE = FEEDS / "morningbrew.xml"
CHANNEL = dict(title="Morning Brew (daily email)", link="https://www.morningbrew.com/",
               description="Morning Brew's daily newsletter, converted from the email (unofficial feed).",
               self_url=f"{PAGES_BASE}/feeds/morningbrew.xml")


def load_config() -> dict | None:
    if not CONFIG.exists():
        return None
    mode = CONFIG.stat().st_mode & 0o077
    if mode:
        log(f"morningbrew: WARNING {CONFIG} is readable by other users; run: chmod 600 {CONFIG}")
    cp = configparser.ConfigParser()
    cp.read(CONFIG)
    s = cp["imap"]
    cfg = {
        "host": s.get("host"), "port": s.getint("port", 993), "user": s.get("user"),
        "password": s.get("password"), "folder": s.get("folder", "INBOX"),
        "sender": s.get("sender", SENDER).lower(),
        "keychain_service": s.get("keychain_service", "rss-feeds-morningbrew"),
    }
    if not cfg["host"] or not cfg["user"]:
        raise ValueError(f"{CONFIG}: host and user are required")
    if not cfg["password"]:
        r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", cfg["keychain_service"],
                            "-a", cfg["user"], "-w"], capture_output=True, text=True)
        if r.returncode != 0:
            raise ValueError(f"no password in {CONFIG} and no Keychain item "
                             f"service={cfg['keychain_service']} account={cfg['user']}")
        cfg["password"] = r.stdout.rstrip("\n")
    return cfg


def fetch_messages(cfg: dict) -> list[email.message.EmailMessage]:
    msgs = []
    with imaplib.IMAP4_SSL(cfg["host"], cfg["port"], timeout=60) as M:
        M.login(cfg["user"], cfg["password"])
        typ, _ = M.select(f'"{cfg["folder"]}"', readonly=True)
        if typ != "OK":
            raise RuntimeError(f"cannot open folder {cfg['folder']}")
        typ, data = M.uid("SEARCH", None, "FROM", f'"{cfg["sender"]}"')
        uids = data[0].split()[-FETCH:] if typ == "OK" and data and data[0] else []
        for uid in uids:
            typ, parts = M.uid("FETCH", uid, "(BODY.PEEK[])")
            raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
            if typ == "OK" and raw:
                msgs.append(email.message_from_bytes(raw, policy=email.policy.default))
    return msgs


def html_body(msg) -> str | None:
    part = msg.get_body(preferencelist=("html",))
    if part is not None:
        return part.get_content()
    part = msg.get_body(preferencelist=("plain",))
    if part is not None:
        import html
        paras = [p.strip() for p in part.get_content().split("\n\n") if p.strip()]
        return "".join(f"<p>{html.escape(p)}</p>" for p in paras)
    return None


def build_items(msgs, sender: str = SENDER, extra_recipients=()) -> list[dict]:
    items, seen = [], set()
    for msg in msgs:
        if email.utils.parseaddr(str(msg.get("From", "")))[1].lower() != sender:
            continue
        try:
            date = email.utils.parsedate_to_datetime(str(msg["Date"]))
        except (TypeError, ValueError):
            continue
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        msg_id = str(msg.get("Message-ID", "")).strip() or f"{msg['Subject']}|{msg['Date']}"
        guid = "morningbrew-" + hashlib.sha256(msg_id.encode()).hexdigest()[:20]
        if guid in seen:
            continue
        seen.add(guid)
        recipients = {a.lower() for _, a in email.utils.getaddresses(
            [str(msg.get(h, "")) for h in ("To", "Delivered-To", "X-Original-To", "Cc")]) if a}
        recipients |= {r.lower() for r in extra_recipients if r}
        body = html_body(msg)
        if not body:
            log(f"morningbrew: skipping {msg['Subject']!r}: no body")
            continue
        try:
            content, excerpt = clean_html(body, recipients)
        except ValueError as e:  # fail closed: never publish something that did not clean up
            log(f"morningbrew: skipping {msg['Subject']!r}: {e}")
            continue
        title = " ".join(str(msg.get("Subject", "Morning Brew")).split())
        items.append(dict(title=title, link=CHANNEL["link"], guid=guid, guid_permalink=False,
                          date=date.astimezone(timezone.utc), description=excerpt, content_html=content))
    items.sort(key=lambda it: (it["date"], it["guid"]), reverse=True)
    return items[:MAX_ITEMS]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--eml", nargs="+", type=Path, help="build from .eml files instead of IMAP (for tests)")
    ap.add_argument("--out", type=Path, default=FEED_FILE)
    ap.add_argument("--recipient", action="append", default=[], help="extra address to scrub")
    args = ap.parse_args(argv)

    if args.eml:
        msgs = [email.message_from_bytes(p.read_bytes(), policy=email.policy.default) for p in args.eml]
        sender, extra = SENDER, args.recipient
    else:
        cfg = load_config()
        if cfg is None:
            log(f"morningbrew: no credentials yet ({CONFIG} missing); skipping")
            if not args.out.exists():
                write_feed(args.out, build_rss(CHANNEL, []))
            return 0
        msgs = fetch_messages(cfg)
        sender, extra = cfg["sender"], [cfg["user"], *args.recipient]
        log(f"morningbrew: {len(msgs)} messages from {sender}")

    items = build_items(msgs, sender, extra)
    if not items and not args.eml and args.out.exists():
        log("morningbrew: no usable issues found; leaving the feed as it is")
        return 0
    changed = write_feed(args.out, build_rss(CHANNEL, items))
    log(f"morningbrew: {len(items)} items, {'feed updated' if changed else 'feed unchanged'} ({args.out})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
