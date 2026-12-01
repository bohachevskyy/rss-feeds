"""Morning Brew daily emails (IMAP) -> feeds/morningbrew.xml

Each run reads the newest issues from crew@morningbrew.com and rebuilds the
feed from the last MAX_ITEMS of them. The mailbox can be a personal one:

- the folder is opened read-only (EXAMINE) and everything is fetched with
  BODY.PEEK, so nothing is marked as read or changed;
- the server-side search is limited to the sender, then only the From header
  of each hit is fetched and compared exactly; only exact matches have their
  body downloaded;
- no message is written to disk or logged; only the feed is written.

Settings live outside the repo, in ~/.config/rss-feeds/morningbrew.ini
(or the file named by $RSS_FEEDS_MB_CONFIG):

    [imap]
    host = imap.gmail.com
    user = you@gmail.com
    # password = ...   (optional; otherwise the Keychain item below is used)
    # keychain_service = rss-feeds-morningbrew
    # folder = auto    (Gmail "All Mail", so archived issues count; else INBOX)
    # sender = crew@morningbrew.com
    # scrub = Name, Other   (extra words; blocks containing them are dropped)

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
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .common import FEEDS, PAGES_BASE, build_rss, log, write_feed
from .sanitize import clean_html

MAX_ITEMS = 30
FETCH = 45  # newest messages from the sender to look at
SEARCH_DAYS = 90
SENDER = "crew@morningbrew.com"
CONFIG = Path(os.environ.get("RSS_FEEDS_MB_CONFIG", Path.home() / ".config/rss-feeds/morningbrew.ini"))
FEED_FILE = FEEDS / "morningbrew.xml"
CHANNEL = dict(title="Morning Brew (daily email)", link="https://www.morningbrew.com/",
               description="Morning Brew's daily newsletter, converted from the email (unofficial feed).",
               self_url=f"{PAGES_BASE}/feeds/morningbrew.xml")


class NotConfigured(Exception):
    pass


def load_config() -> dict:
    if not CONFIG.exists():
        raise NotConfigured(f"{CONFIG} missing")
    mode = CONFIG.stat().st_mode & 0o077
    if mode:
        log(f"morningbrew: WARNING {CONFIG} is readable by other users; run: chmod 600 {CONFIG}")
    cp = configparser.ConfigParser()
    cp.read(CONFIG)
    s = cp["imap"]
    cfg = {
        "host": s.get("host"), "port": s.getint("port", 993), "user": s.get("user"),
        "password": s.get("password"), "folder": s.get("folder", "auto"),
        "scrub": [w.strip() for w in s.get("scrub", "").split(",") if w.strip()],
        "sender": s.get("sender", SENDER).lower(),
        "keychain_service": s.get("keychain_service", "rss-feeds-morningbrew"),
    }
    if not cfg["host"] or not cfg["user"]:
        raise ValueError(f"{CONFIG}: host and user are required")
    if not cfg["password"]:
        r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", cfg["keychain_service"],
                            "-a", cfg["user"], "-w"], capture_output=True, text=True)
        if r.returncode != 0:
            raise NotConfigured(f"no app password yet: no Keychain item service={cfg['keychain_service']} "
                                f"account={cfg['user']} and no password in {CONFIG}")
        cfg["password"] = r.stdout.rstrip("\n")
    return cfg


def find_folder(M, folder: str) -> str:
    """'auto' = the mailbox flagged \\All (Gmail's All Mail, whatever its
    display language), else INBOX."""
    if folder.lower() != "auto":
        return folder
    typ, data = M.list()
    for line in (data or []) if typ == "OK" else []:
        line = line.decode(errors="replace") if isinstance(line, bytes) else str(line)
        flags, _, rest = line.partition(")")
        if "\\all" in flags.lower():
            m = re.search(r'"((?:[^"\\]|\\.)*)"\s*$', rest) or re.search(r"(\S+)\s*$", rest)
            if m:
                return m.group(1)
    return "INBOX"


def _uid_of(meta: bytes) -> bytes | None:
    m = re.search(rb"UID (\d+)", meta)
    return m.group(1) if m else None


def fetch_messages(cfg: dict) -> list[email.message.EmailMessage]:
    sender = cfg["sender"]
    since = (datetime.now(timezone.utc) - timedelta(days=SEARCH_DAYS)).strftime("%d-%b-%Y")
    msgs = []
    with imaplib.IMAP4_SSL(cfg["host"], cfg["port"], timeout=60) as M:
        M.login(cfg["user"], cfg["password"])
        folder = find_folder(M, cfg["folder"])
        typ, _ = M.select(f'"{folder}"', readonly=True)  # EXAMINE: read-only
        if typ != "OK":
            raise RuntimeError(f"cannot open folder {folder}")
        typ, data = M.uid("SEARCH", None, "SINCE", since, "FROM", f'"{sender}"')
        uids = data[0].split()[-FETCH:] if typ == "OK" and data and data[0] else []
        # IMAP FROM is a substring match: confirm the exact address from the
        # From header alone before downloading any body.
        exact = []
        if uids:
            typ, parts = M.uid("FETCH", b",".join(uids), "(BODY.PEEK[HEADER.FIELDS (FROM)])")
            for part in parts or []:
                if isinstance(part, tuple):
                    hdr = email.message_from_bytes(part[1], policy=email.policy.default)
                    if email.utils.parseaddr(str(hdr.get("From", "")))[1].lower() == sender:
                        exact.append(_uid_of(part[0]))
        for uid in filter(None, exact):
            typ, parts = M.uid("FETCH", uid, "(BODY.PEEK[])")
            raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
            if typ == "OK" and raw:
                msgs.append(email.message_from_bytes(raw, policy=email.policy.default))
        log(f"morningbrew: {folder}: {len(uids)} search hits, {len(msgs)} from {sender}")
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
        # One header at a time: getaddresses() gives up on the whole list if one entry is empty.
        addrs = [a for h in ("To", "Delivered-To", "X-Original-To", "Cc") for v in msg.get_all(h, [])
                 for a in email.utils.getaddresses([str(v)])]
        recipients = {a.lower() for _, a in addrs if a}
        # The reader's name (from the To display name) is scrubbed like the address.
        recipients |= {w.lower() for n, _ in addrs for w in re.findall(r"\w{3,}", n)}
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
        try:
            cfg = load_config()
        except NotConfigured as e:
            log(f"morningbrew: not set up yet ({e}); skipping")
            if not args.out.exists():
                write_feed(args.out, build_rss(CHANNEL, []))
            return 0
        msgs = fetch_messages(cfg)
        sender, extra = cfg["sender"], [cfg["user"], *cfg["scrub"], *args.recipient]

    items = build_items(msgs, sender, extra)
    if not items and not args.eml and args.out.exists():
        log("morningbrew: no usable issues found; leaving the feed as it is")
        return 0
    changed = write_feed(args.out, build_rss(CHANNEL, items))
    log(f"morningbrew: {len(items)} items, {'feed updated' if changed else 'feed unchanged'} ({args.out})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
