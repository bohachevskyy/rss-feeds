"""python3 -m unittest discover -s tests"""
import email
import email.policy
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rssfeeds import dario  # noqa: E402
from rssfeeds.common import build_rss, validate_rss  # noqa: E402
from rssfeeds.morningbrew import CHANNEL, build_items  # noqa: E402
from rssfeeds.sanitize import clean_html, clean_link  # noqa: E402

SAMPLE = Path(__file__).parent / "fixtures" / "morningbrew_sample.eml"


def load_sample(**headers):
    msg = email.message_from_bytes(SAMPLE.read_bytes(), policy=email.policy.default)
    for k, v in headers.items():
        del msg[k]
        msg[k] = v
    return msg


class MorningBrewSample(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        [cls.item] = build_items([load_sample()])
        cls.html = cls.item["content_html"]

    def test_story_content_kept(self):
        for text in ("Chipmakers have a very long weekend", "Ships get a new canal", "Bullet two",
                     "<strong>made-up sample issue</strong>", "Nasdaq · 12,345.67",
                     "Analysts called the opaque story", "Presented by Example Corp"):
            self.assertIn(text, self.html)
        self.assertIn('alt="Chart of made-up chip prices"', self.html)

    def test_tracked_links_unwrapped_and_cleaned(self):
        self.assertIn('href="https://www.example.com/news/chips"', self.html)
        self.assertIn('href="https://www.example.org/report?id=42"', self.html)
        self.assertIn('href="https://news.example.com/story?id=7"', self.html)
        self.assertIn('href="https://sponsor.example.net/offer"', self.html)
        hrefs = re.findall(r'href="([^"]+)"', self.html)
        self.assertEqual(len(hrefs), 4, hrefs)

    def test_nothing_identifying_or_tracking_left(self):
        low = self.html.lower()
        for bad in ("unsubscribe", "view in browser", "manage preferences", "referral", "share the brew",
                    "click to share", "brew-box@example.com", "sent to", "link.morningbrew.com",
                    "click.morningbrew.com", "utm_", "mc_eid", "mc_cid", "kid=", "sig=", "/open/", "spacer",
                    "twitter", "preview text", "<style", "<table", "<td", "style=", "class=",
                    "advertise with us", "all rights reserved", "͏", "‌"):
            self.assertNotIn(bad, low)

    def test_item_fields(self):
        self.assertEqual(self.item["title"], "☕ Chips, ships and a very long weekend (made-up sample)")
        self.assertEqual(self.item["date"], datetime(2026, 11, 30, 11, 2, 13, tzinfo=timezone.utc))
        self.assertTrue(self.item["description"].startswith("Good morning."))
        self.assertNotIn("sample-0001", self.item["guid"])  # Message-ID is hashed

    def test_feed_keeps_last_30_newest_first_and_validates(self):
        start = datetime(2026, 10, 1, 11, tzinfo=timezone.utc)
        msgs = [load_sample(**{"Date": format_datetime(start + timedelta(days=i)),
                               "Message-ID": f"<sample-{i}@example.invalid>",
                               "Subject": f"Issue {i}"}) for i in range(35)]
        msgs.append(load_sample(**{"From": "Someone Else <news@example.com>", "Message-ID": "<other@x>"}))
        msgs.append(load_sample(**{"Message-ID": "<sample-34@example.invalid>"}))  # duplicate
        items = build_items(msgs)
        self.assertEqual(len(items), 30)
        self.assertEqual(items[0]["title"], "Issue 34")
        self.assertEqual(items[-1]["title"], "Issue 5")
        self.assertEqual(validate_rss(build_rss(CHANNEL, items)), [])

    def test_empty_feed_validates(self):
        self.assertEqual(validate_rss(build_rss(CHANNEL, [])), [])


class MorningBrewImap(unittest.TestCase):
    """Personal-mailbox rules: read-only, only crew@morningbrew.com bodies are downloaded."""

    def run_fetch(self, ini_text, keychain_rc=0):
        import os
        import tempfile
        from unittest import mock
        from rssfeeds import morningbrew

        raw = SAMPLE.read_bytes()
        froms = {b"7": b"Morning Brew <crew@morningbrew.com>", b"9": b"crew@morningbrew.com",
                 b"11": b"Fake <crew@morningbrew.com.evil.example>"}
        calls = []

        class FakeImap:
            def __init__(self, host, port, timeout=None):
                calls.append(("connect", host, port))
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def login(self, user, password): calls.append(("login", user, password))
            def list(self):
                return "OK", [b'(\\HasNoChildren) "/" "INBOX"',
                              b'(\\All \\HasNoChildren) "/" "[Gmail]/All Mail"']
            def select(self, folder, readonly=False):
                calls.append(("select", folder, readonly)); return "OK", [b"3"]
            def store(self, *a): raise AssertionError("must not modify the mailbox")
            def uid(self, cmd, *args):
                calls.append((cmd,) + args)
                if cmd == "SEARCH":
                    return "OK", [b" ".join(froms)]
                if cmd != "FETCH":
                    raise AssertionError(f"unexpected UID {cmd}")
                if "HEADER.FIELDS (FROM)" in args[1]:
                    return "OK", [x for u in args[0].split(b",") for x in
                                  ((b"%s (UID %s BODY[HEADER.FIELDS (FROM)] {40}" % (u, u),
                                    b"From: " + froms[u] + b"\r\n\r\n"), b")")]
                return "OK", [(b"1 (UID %s BODY[] {%d}" % (args[0], len(raw)), raw), b")"]

        with tempfile.TemporaryDirectory() as d:
            ini = Path(d) / "mb.ini"
            ini.write_text(ini_text)
            os.chmod(ini, 0o600)
            keychain = mock.Mock(returncode=keychain_rc, stdout="app-pass\n" if keychain_rc == 0 else "")
            with mock.patch.object(morningbrew, "CONFIG", ini), \
                    mock.patch.object(morningbrew.subprocess, "run", return_value=keychain) as run, \
                    mock.patch.object(morningbrew.imaplib, "IMAP4_SSL", FakeImap):
                cfg = morningbrew.load_config()
                msgs = morningbrew.fetch_messages(cfg)
        return cfg, msgs, calls, run

    def test_gmail_fetch(self):
        cfg, msgs, calls, run = self.run_fetch("[imap]\nhost = imap.gmail.com\nuser = me@gmail.example\n")
        self.assertEqual(cfg["password"], "app-pass")
        self.assertIn("rss-feeds-morningbrew", run.call_args[0][0])
        self.assertIn("me@gmail.example", run.call_args[0][0])
        self.assertIn(("login", "me@gmail.example", "app-pass"), calls)
        self.assertIn(("select", '"[Gmail]/All Mail"', True), calls)  # All Mail, read-only
        search = next(c for c in calls if c[0] == "SEARCH")
        self.assertIn('"crew@morningbrew.com"', search)
        fetches = [c for c in calls if c[0] == "FETCH"]
        self.assertTrue(all("BODY.PEEK" in c[2] for c in fetches))
        body_uids = [c[1] for c in fetches if c[2] == "(BODY.PEEK[])"]
        self.assertEqual(body_uids, [b"7", b"9"])  # the look-alike sender's body is never downloaded
        self.assertEqual(len(msgs), 2)
        self.assertEqual(len(build_items(msgs, cfg["sender"], [cfg["user"]])), 1)

    def test_missing_app_password_skips_quietly(self):
        from rssfeeds import morningbrew
        with self.assertRaises(morningbrew.NotConfigured):
            self.run_fetch("[imap]\nhost = imap.gmail.com\nuser = me@gmail.example\n", keychain_rc=44)

    def test_reader_name_scrubbed(self):
        msg = load_sample(To="Taylor Sampleperson <brew-box@example.com>")
        body = msg.get_body(preferencelist=("html",))
        body.set_content(body.get_content().replace("Good morning.", "Good morning, Taylor."), subtype="html")
        [item] = build_items([msg])
        self.assertNotIn("Taylor", item["content_html"])
        self.assertIn("Chipmakers have a very long weekend", item["content_html"])


class Sanitizer(unittest.TestCase):
    def test_recipient_address_drops_block(self):
        out, _ = clean_html("<p>Hello there, reader of the news.</p><p>Hi me@box.example, welcome</p>",
                            ["me@box.example"])
        self.assertNotIn("me@box.example", out)
        self.assertIn("Hello there", out)

    def test_link_rules(self):
        self.assertEqual(clean_link("https://www.youtube.com/watch?v=abc&utm_source=x", "a clip", set()),
                         ("keep", "https://www.youtube.com/watch?v=abc"))
        self.assertEqual(clean_link("mailto:x@y.z", "write", set())[0], "drop")
        self.assertEqual(clean_link("https://example.com/unsubscribe/123", "here", set())[0], "junk")
        self.assertEqual(clean_link("https://example.com/a", "View in browser", set())[0], "junk")
        self.assertEqual(clean_link("https://example.com/a?token=" + "x" * 40, "story", set())[0], "keep")
        self.assertEqual(clean_link("https://example.com/a?id=" + "x" * 40, "story", set())[0], "drop")

    def test_hidden_and_pixels(self):
        out, _ = clean_html('<div style="display:none">secret preheader</div><p>Visible text here ok.</p>'
                            '<img src="https://e.example.com/o.gif" width="1" height="1">'
                            '<img src="https://cdn.example.com/photo.jpg" width="300" alt="Photo">')
        self.assertNotIn("secret", out)
        self.assertNotIn("o.gif", out)
        self.assertIn("photo.jpg", out)


class DarioParsing(unittest.TestCase):
    def test_canonical(self):
        self.assertEqual(dario.canonical("/post/x-y"), "https://darioamodei.com/post/x-y")
        self.assertEqual(dario.canonical("https://www.darioamodei.com/essay/z/"), "https://darioamodei.com/essay/z")
        self.assertIsNone(dario.canonical("/privacy-policy"))
        self.assertIsNone(dario.canonical("https://example.com/post/x"))

    def test_sources(self):
        self.assertEqual(dario.links_from_sitemap("<loc>https://darioamodei.com/post/a</loc><loc>https://darioamodei.com</loc>"),
                         {"https://darioamodei.com/post/a"})
        self.assertEqual(dario.links_from_llms_txt("- [A](https://darioamodei.com/essay/a): x\n- [B](/post/b)"),
                         {"https://darioamodei.com/essay/a", "https://darioamodei.com/post/b"})
        with self.assertRaises(ValueError):
            dario.links_from_llms_txt("<!DOCTYPE html><html>not found</html>")

    def test_article_parser(self):
        p = dario.ArticleParser()
        p.feed('<meta property="og:title" content="Dario Amodei — T"><h1>Title<sup>1 <a>note</a></sup></h1>'
               '<p class="date"><time dateTime="2026-11-30">November 2026</time></p>'
               '<p>First <em>para</em><sup>2</sup>.</p><p>Second.</p>')
        self.assertEqual((p.title, p.date, p.paragraph), ("Title", "2026-11-30", "First para."))


if __name__ == "__main__":
    unittest.main()
