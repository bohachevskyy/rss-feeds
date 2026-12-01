"""Turn newsletter HTML into clean, public-safe item HTML.

The output is a flat run of <p>, <h2>-<h4>, <ul>/<ol>, <img> blocks. Layout
tables, styles, scripts and hidden preheaders are dropped. Links through click
trackers are unwrapped to their destination when the destination is encoded
in the URL, otherwise the link is removed and its text kept. Tracking query
parameters are stripped. Blocks with unsubscribe, preference, "view in
browser", referral or sharing links, or with the recipient's address, are
removed whole. Tracking pixels, spacers and icons are dropped.

The final check (`assert_public_safe`) fails closed: an item that still
contains a tracker or the recipient's address is not published.
"""
from __future__ import annotations

import base64
import html
import re
from html.parser import HTMLParser
from urllib.parse import parse_qsl, unquote, urlencode, urlparse, urlunparse

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
SKIP = {"head", "script", "style", "title", "noscript", "svg", "template", "iframe", "object", "form", "button", "video", "audio"}
BLOCK = {"p", "div", "table", "tbody", "thead", "tfoot", "tr", "center", "section", "article",
         "header", "footer", "main", "aside", "nav", "blockquote", "figure", "figcaption", "pre", "dl", "dt", "dd",
         "ul", "ol", "hr", "body", "html"}
HEADING = {"h1": "h2", "h2": "h2", "h3": "h3", "h4": "h4", "h5": "h4", "h6": "h4"}
INLINE = {"strong": "strong", "b": "strong", "em": "em", "i": "em"}

HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|mso-hide\s*:\s*all|max-height\s*:\s*0(?![.\d])"
    r"|font-size\s*:\s*0(?![.\d])|opacity\s*:\s*0(?![.\d])", re.I)
INVISIBLE_CHARS = re.compile("[­͏؜ᅟᅠ឴឵᠎​-‏‪-‮"
                             "⁠-⁤ㅤ﻿ﾠ]")

# Click/open tracking hosts. A false positive only costs a link (its text stays).
TRACKING_HOST = re.compile(
    r"(^|\.)(click|clicks|link|links|lnk|elink|email|e|em|t|trk|track|tracking|open|opens|ablink|url\d+"
    r"|clicktrack|ct|cl)\.|click|track|pixel|beacon|list-manage\.com|mailchimp|mcsv\.net|sendgrid\.net"
    r"|sailthru\.com|mandrillapp\.com|hubspotlinks|exacttarget|rs6\.net|createsend|cmail\d*\.com|mailgun"
    r"|sparkpostmail|iterable\.com|customer\.io|klclick|convertkit|beehiiv|doubleclick\.net"
    r"|google-analytics\.com|liveintent|lijit|adnxs|emltrk", re.I)
TRACKING_PATH = re.compile(r"/(click|clicks|track|tracking|open|opens|redirect|wf/click|ls/click|ss/c)(/|\?|$)", re.I)
TRACKING_PARAM = re.compile(
    r"^(utm_.*|mc_cid|mc_eid|_hsenc|_hsmi|hsctatracking|mkt_tok|fbclid|gclid|dclid|gbraid|wbraid|msclkid|yclid"
    r"|igshid|twclid|ttclid|li_fat_id|ref|ref_src|ref_url|referrer|refer|referral|referral_code|rh_ref|kid|sid"
    r"|uid|mid|eid|rid|cid|subscriber|subscriber_id|subscriber_hash|user_id|userid|email|e|em|trk|trkid|trk_.*"
    r"|oly_anon_id|oly_enc_id|vero_id|vero_conv|ck_subscriber_id|_kx|sc_cid|s_cid|__s|wickedid|pk_.*|mtm_.*"
    r"|ml_subscriber|ml_subscriber_hash|bxid|cmpid|sfmc_.*|et_rid|et_cid|elqtrack.*|elq.*|spmailingid"
    r"|spuserid|spjobid|spreportid|campaign_id|list_id|token|auth|sig|signature|hash|lctg|lid|lnk)$", re.I)
JUNK_LINK_TEXT = re.compile(
    r"unsubscribe|opt[ -]?out|preferences|manage (your )?(subscription|email|newsletter)s?|view (this )?(email |it |"
    r"newsletter )?(in|on) (your |a )?(web ?)?browser|view (it |this )?online|web ?version|read online|\brefer\b"
    r"|\breferrals?\b|\bshare\b|forward (this|to)|invite (a |your )?friends?|tell a friend"
    r"|\bsubscribe\b|update your (email|profile)|privacy (policy|notice)|advertise with|report (this|spam)"
    r"|whitelist|add us to your", re.I)
JUNK_URL = re.compile(
    r"unsubscribe|optout|opt-out|preferences|/manage|webview|web-version|view-online|viewonline|view-in-browser"
    r"|/refer|referral|/r\?|/share|/invite|/forward|/subscribe|privacy", re.I)
JUNK_BLOCK_TEXT = re.compile(
    r"unsubscribe|opt[ -]?out|manage (your )?(email |newsletter )?(preferences|subscriptions?)|update (your )?"
    r"preferences|email preferences|view (this email |it |this newsletter )?(in|on) (your |a )?(web ?)?browser"
    r"|view (it |this )?online|(you(’|')re|you are) receiving this|this (email|message|newsletter) was sent"
    r"|sent to \S+@|was this email forwarded|forwarded this email|\breferral (link|program|code|count|reward)"
    r"|you (currently )?have \d+ referrals?|refer (a friend|friends|your)|click to share"
    r"|share the brew|your (unique |personal )?(referral )?link|add .{0,40} to your (address book|contacts)"
    r"|all rights reserved|no longer (want|wish) to receive|having trouble (viewing|reading)", re.I)
PIXEL_SRC = re.compile(r"/opens?[/.?]|pixel|/track|beacon|spacer|blank\.gif|1x1|transparent\.(gif|png)|clear\.gif"
                       r"|shim\.gif|/wf/open", re.I)
EMAIL_ADDR = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
OPAQUE_TOKEN = re.compile(r"^[A-Za-z0-9_\-=.%]{32,}$")


def _decode_destination(value: str) -> str | None:
    v = unquote(value or "").strip()
    if v.startswith(("http://", "https://")):
        return v
    raw = re.sub(r"[^A-Za-z0-9+/_=-]", "", v)
    if len(raw) < 12:
        return None
    for decoder in (base64.urlsafe_b64decode, base64.b64decode):
        try:
            out = decoder(raw + "=" * (-len(raw) % 4)).decode("ascii")
        except Exception:
            continue
        if out.startswith(("http://", "https://")) and " " not in out:
            return out
    return None


def unwrap_tracker(url: str) -> str | None:
    """The destination of a click-tracking URL, if it is encoded in the URL."""
    p = urlparse(url)
    query = parse_qsl(p.query, keep_blank_values=True)
    preferred = [v for k, v in query if k.lower() in
                 ("url", "u", "redirect", "redirect_url", "redirect_uri", "target", "dest", "destination", "to",
                  "link", "l", "href", "q", "r")]
    for v in preferred + [v for _, v in query] + p.path.split("/"):
        dest = _decode_destination(v)
        if dest:
            return dest
    return None


def strip_params(url: str) -> str:
    p = urlparse(url)
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not TRACKING_PARAM.match(k)]
    return urlunparse(p._replace(query=urlencode(query)))


def is_tracking_host(url: str) -> bool:
    p = urlparse(url)
    return bool(TRACKING_HOST.search(p.netloc) or TRACKING_PATH.search(p.path))


def identifies_reader(url: str, recipients: set[str]) -> bool:
    low = unquote(url).lower()
    if any(r in low for r in recipients) or "@" in urlparse(url).query:
        return True
    return any(OPAQUE_TOKEN.match(v) for _, v in parse_qsl(urlparse(url).query))


def clean_link(href: str, text: str, recipients: set[str]) -> tuple[str, str | None]:
    """('keep', url), ('drop', None) to keep only the text, or ('junk', None)
    to remove the whole block the link is in."""
    url = (href or "").strip()
    if JUNK_LINK_TEXT.search(text or ""):
        return "junk", None
    if not url.lower().startswith(("http://", "https://")):
        return "drop", None  # mailto:, tel:, #anchors, javascript:
    for _ in range(3):
        if JUNK_URL.search(url):
            return "junk", None
        if not is_tracking_host(url):
            break
        dest = unwrap_tracker(url)
        if not dest:
            return "drop", None
        url = dest
    else:
        return "drop", None
    if JUNK_URL.search(url):
        return "junk", None
    url = strip_params(url)
    if identifies_reader(url, recipients) or is_tracking_host(url):
        return "drop", None
    return "keep", url


def _int(v):
    m = re.match(r"\s*(\d+)", v or "")
    return int(m.group(1)) if m else None


def clean_image(attrs: dict, recipients: set[str]) -> dict | None:
    src = (attrs.get("src") or "").strip()
    if not src.lower().startswith(("http://", "https://")):
        return None
    style = attrs.get("style") or ""
    w = _int(attrs.get("width")) or _int((re.search(r"(?<![-\w])width\s*:\s*(\d+)px", style) or [None, None])[1])
    h = _int(attrs.get("height")) or _int((re.search(r"(?<![-\w])height\s*:\s*(\d+)px", style) or [None, None])[1])
    if (w is not None and w <= 3) or (h is not None and h <= 3):
        return None
    if w is not None and h is not None and max(w, h) < 40:
        return None  # spacers, social icons, bullets
    if HIDDEN_STYLE.search(style) or PIXEL_SRC.search(urlparse(src).path) or is_tracking_host(src):
        return None
    alt = " ".join((attrs.get("alt") or "").split())
    if JUNK_LINK_TEXT.search(alt):
        return None
    src = strip_params(src)
    if identifies_reader(src, recipients):
        return None
    img = {"src": src, "alt": alt}
    if w and w >= 40:
        img["width"] = str(min(w, 600))
    return img


class _Cleaner(HTMLParser):
    def __init__(self, recipients: set[str]):
        super().__init__(convert_charrefs=True)
        self.recipients = recipients
        self.blocks: list[tuple[str, str, str]] = []  # (kind, html, plain text)
        self.block_no = 0
        self.skip_tag, self.skip_depth = None, 0
        self.kind = "p"
        self.buf: list[str] = []
        self.text: list[str] = []
        self.junk = False
        self.stack: list[dict] = []  # open inline elements: {tag, open_html, close_html, junk, open}
        self.lists: list[str] = []

    # -- block handling -------------------------------------------------
    def flush(self, next_kind="p"):
        for el in reversed(self.stack):
            if el["open"]:
                self.buf.append(el["close"])
                el["open"] = False
        body = "".join(self.buf).strip()
        body = re.sub(r"^(?:\s*(?:<br>|·))+\s*|(?:\s*(?:<br>|·))+$", "", body)
        plain = " ".join("".join(self.text).split())
        if plain and not self.junk and not self._is_junk_text(plain):
            self.blocks.append((self.kind, body, plain))
        self.buf, self.text, self.junk = [], [], False
        self.block_no += 1
        self.kind = next_kind

    def _is_junk_text(self, plain: str) -> bool:
        low = plain.lower()
        return bool(JUNK_BLOCK_TEXT.search(plain)) or any(r in low for r in self.recipients)

    def _hidden(self, attrs: dict) -> bool:
        cls = (attrs.get("class") or "").lower()
        return ("hidden" in attrs or attrs.get("aria-hidden") == "true" or HIDDEN_STYLE.search(attrs.get("style") or "")
                is not None or "preheader" in cls or "preview" in cls)

    # -- parser callbacks -------------------------------------------------
    def handle_starttag(self, tag, attrs_list):
        attrs = {k: (v or "") for k, v in attrs_list}
        if self.skip_tag:
            if tag == self.skip_tag and tag not in VOID:
                self.skip_depth += 1
            return
        if tag in SKIP or (tag not in VOID and self._hidden(attrs)):
            if tag not in VOID:
                self.skip_tag, self.skip_depth = tag, 1
            return
        if tag in HEADING:
            self.flush(HEADING[tag])
        elif tag in ("ul", "ol"):
            self.flush()
            self.lists.append(tag)
        elif tag == "li":
            self.flush("li-" + (self.lists[-1] if self.lists else "ul"))
        elif tag in BLOCK:
            self.flush()
        elif tag in ("td", "th"):
            # Cells of a data row share one line; layout cells hold their own blocks.
            if self.text and "".join(self.text).strip():
                self.buf.append(" · ")
                self.text.append(" · ")
        elif tag == "br":
            self.buf.append("<br>")
            self.text.append(" ")
        elif tag == "img":
            if self._hidden(attrs) or any(el["junk"] for el in self.stack):
                return
            img = clean_image(attrs, self.recipients)
            if img:
                kind = self.kind
                self.flush()
                width = f' width="{img["width"]}"' if "width" in img else ""
                self.blocks.append(("img", f'<img src="{html.escape(img["src"])}" alt="{html.escape(img["alt"])}"'
                                           f'{width}>', img["alt"] or "[image]"))
                self.kind = kind
        elif tag in INLINE:
            t = INLINE[tag]
            self.stack.append({"tag": tag, "open_html": f"<{t}>", "close": f"</{t}>", "junk": False, "open": False})
        elif tag == "a":
            # Decide when the link closes, once its text is known.
            self.stack.append({"tag": "a", "href": attrs.get("href", ""), "open_html": None, "close": "</a>",
                               "junk": bool(JUNK_URL.search(attrs.get("href", ""))), "open": False,
                               "start": len(self.buf), "text": [], "block": self.block_no})

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.skip_tag:
            if tag == self.skip_tag:
                self.skip_depth -= 1
                if self.skip_depth == 0:
                    self.skip_tag = None
            return
        if tag in HEADING or tag == "li":
            self.flush()
        elif tag in ("ul", "ol"):
            self.flush()
            if self.lists:
                self.lists.pop()
        elif tag in BLOCK:
            self.flush()
        elif tag in INLINE or tag == "a":
            for i in range(len(self.stack) - 1, -1, -1):
                if self.stack[i]["tag"] == tag:
                    el = self.stack.pop(i)
                    if tag == "a":
                        self._close_link(el)
                    elif el["open"]:
                        self.buf.append(el["close"])
                    break

    def _close_link(self, el):
        text = " ".join("".join(el["text"]).split())
        verdict, url = clean_link(el["href"], text, self.recipients)
        if verdict == "junk":
            self.junk = True
            return
        if verdict == "keep" and el["block"] == self.block_no and text:
            # Wrap the text written since the link opened (same block only).
            self.buf.insert(el["start"], f'<a href="{html.escape(url)}">')
            self.buf.append("</a>")

    def handle_data(self, data):
        if self.skip_tag:
            return
        data = INVISIBLE_CHARS.sub("", data).replace(" ", " ")
        if not data.strip() and not self.text:
            return
        if any(el["tag"] == "a" and el["junk"] for el in self.stack):
            self.junk = True
        for el in self.stack:
            if el["tag"] == "a":
                el["text"].append(data)
            elif not el["open"]:
                self.buf.append(el["open_html"])
                el["open"] = True
        self.buf.append(html.escape(re.sub(r"\s+", " ", data), quote=False))
        self.text.append(data)

    def close(self):
        super().close()
        self.flush()


def _render(blocks) -> str:
    out, open_list = [], None
    for kind, body, _ in blocks:
        lst = kind[3:] if kind.startswith("li-") else None
        if open_list and lst != open_list:
            out.append(f"</{open_list}>")
            open_list = None
        if lst:
            if not open_list:
                out.append(f"<{lst}>")
                open_list = lst
            out.append(f"<li>{body}</li>")
        elif kind == "img":
            out.append(f"<p>{body}</p>")
        else:
            out.append(f"<{kind}>{body}</{kind}>")
    if open_list:
        out.append(f"</{open_list}>")
    return "\n".join(out)


def clean_html(source: str, recipients=()) -> tuple[str, str]:
    """Returns (item_html, plain_text_excerpt)."""
    recips = {r.lower() for r in recipients if r}
    c = _Cleaner(recips)
    c.feed(source)
    c.close()
    blocks = [b for b in c.blocks if b[2]]
    # Drop consecutive duplicate blocks (common with mobile/desktop variants).
    deduped = [b for i, b in enumerate(blocks) if i == 0 or b[1] != blocks[i - 1][1]]
    body = _render(deduped)
    excerpt = ""
    for kind, _, plain in deduped:
        if kind != "img" and len(plain) > 40:
            excerpt = plain if len(plain) <= 300 else plain[:297].rsplit(" ", 1)[0] + "…"
            break
    assert_public_safe(body, recips)
    return body, excerpt


def assert_public_safe(body: str, recipients: set[str]):
    low = body.lower()
    for r in recipients:
        if r in low:
            raise ValueError("recipient address left in output")
    for url in re.findall(r'(?:href|src)="([^"]+)"', body):
        url = html.unescape(url)
        if is_tracking_host(url) or JUNK_URL.search(url) or identifies_reader(url, recipients):
            raise ValueError(f"unsafe URL left in output: {url}")
        if any(TRACKING_PARAM.match(k) for k, _ in parse_qsl(urlparse(url).query)):
            raise ValueError(f"tracking parameter left in output: {url}")
    if re.search(r"unsubscribe|view in browser|referral", low):
        raise ValueError("footer text left in output")
