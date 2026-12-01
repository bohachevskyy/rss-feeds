# rss-feeds

Self-hosted RSS feeds, built on a Mac mini and published with GitHub Pages.

| Feed | URL |
| --- | --- |
| Dario Amodei: posts and essays | https://bohachevskyy.github.io/rss-feeds/feeds/dario.xml |
| Morning Brew (from the daily email) | https://bohachevskyy.github.io/rss-feeds/feeds/morningbrew.xml |

Both are unofficial and are not affiliated with the sites they follow.

## How it works

`scripts/run.sh` runs every 3 hours from a launchd agent. It:

1. rebuilds both feeds
2. validates every feed as RSS 2.0, using `xmllint` plus structural checks
3. commits and pushes, but only when a feed or the state file changed

If a feed fails validation, the run restores the committed version and pushes nothing. The scripts are Python 3.9 standard library only, with no dependencies.

### Dario Amodei (`rssfeeds/dario.py`)

darioamodei.com has no feed. Each run merges `/post/…` and `/essay/…` links from four places:

- the homepage, which has the "Essays" and "Short posts" lists
- `sitemap.xml`
- `llms.txt`
- `extra_urls` in `state/dario.json`, for posts the other sources don't list yet

Every source can lag behind new posts, so each URL is fetched only once, the first time it appears. That fetch reads the title, the date and the first paragraph, and the result is saved in `state/dario.json`. If a fetch fails, the URL isn't marked as seen, and the next run tries it again.

To add a post by hand, put its URL in `extra_urls`.

### Morning Brew (`rssfeeds/morningbrew.py`)

The site's own feed cuts items off. Instead, this feed is built from the daily email from `crew@morningbrew.com`, read over IMAP from a dedicated mailbox:

- The mailbox is opened read-only, and messages are fetched with `BODY.PEEK`, so nothing is marked as read.
- The feed keeps the newest 30 issues.

The feed is public, so `rssfeeds/sanitize.py` strips everything that tracks or identifies the reader:

- **Links:**
  - Click-tracking redirects are unwrapped to their real destination when it is encoded in the URL. Otherwise the link is removed and its text is kept.
  - `utm_*` and similar parameters are removed, as are subscriber IDs.
- **Footer and referral blocks:**
  - Any block with an unsubscribe, preferences, "view in browser", referral or share link is dropped.
  - So is any block that contains the mailbox's address.
- **Images:** tracking pixels, spacers and small icons are dropped.
- **Layout:** hidden preheaders, styles and layout tables are removed.
- **Final check:** if an issue still contains a tracker or the mailbox address after cleaning, it is skipped rather than published.

Until credentials are set up, the feed is a valid channel with no items.

## Adding the mailbox credentials

Use a dedicated mailbox that is subscribed to Morning Brew, not a personal one. For Gmail:

- turn on 2-Step Verification
- create an app password
- IMAP is on by default; the host is `imap.gmail.com`

Credentials stay on the mini and never go into this repo.

1. Create `~/.config/rss-feeds/morningbrew.ini`:

   ```ini
   [imap]
   host = imap.gmail.com
   user = your-brew-box@gmail.com
   # optional:
   # port = 993
   # folder = INBOX
   # sender = crew@morningbrew.com
   # keychain_service = rss-feeds-morningbrew
   ```

   Then run `chmod 600 ~/.config/rss-feeds/morningbrew.ini`.

2. Store the app password in the login Keychain. The command prompts for the password, so it never lands in your shell history:

   ```sh
   security add-generic-password -U -s rss-feeds-morningbrew -a your-brew-box@gmail.com -w
   ```

   As an alternative, add `password = …` to the `.ini` file. The Keychain is the better place for it.

3. Test it: `python3 -m rssfeeds.morningbrew`. This updates `feeds/morningbrew.xml` locally. The next scheduled run, or `scripts/run.sh`, pushes it.

## Schedule

```sh
scripts/install_launchd.sh            # install, load and run once now
scripts/install_launchd.sh --remove   # uninstall
tail -f ~/Library/Logs/rss-feeds.log
```

The agent runs only while the user is logged in on the mini.

## Tests

```sh
python3 -m unittest discover -s tests
```

`tests/fixtures/morningbrew_sample.eml` is a made-up email, not a real Morning Brew issue. It contains:

- tracked links
- a hidden preheader
- a pixel
- a referral block
- an unsubscribe footer

The tests check that the story content survives and that none of the tracking or footer items do.
