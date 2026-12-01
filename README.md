# rss-feeds

Self-hosted RSS feeds, built on a Mac mini and published with GitHub Pages.

| Feed | URL |
| --- | --- |
| Dario Amodei: posts and essays | https://bohachevskyy.github.io/rss-feeds/feeds/dario.xml |
| Morning Brew (from the daily email) | https://bohachevskyy.github.io/rss-feeds/feeds/morningbrew.xml |

Both are unofficial and are not affiliated with the sites they follow.

## How it works

`scripts/run.sh [feed…]` does the work. Two launchd agents run it on separate daily schedules, in local time:

| Feed | Runs | Why |
| --- | --- | --- |
| `morningbrew` | daily at 05:00 | the email arrives around 03:00 Pacific |
| `dario` | daily at 09:00 | once every 24 hours |

Each run:

1. rebuilds its feed
2. validates every feed as RSS 2.0, using `xmllint` plus structural checks
3. commits and pushes, but only when a feed or the state file changed

If a feed fails validation, the run restores the committed version and pushes nothing. Runs never overlap: a second run waits for the first to finish. The scripts are Python 3.9 standard library only, with no dependencies.

### Dario Amodei (`rssfeeds/dario.py`)

darioamodei.com has no feed. Each run merges `/post/…` and `/essay/…` links from four places:

- the homepage, which has the "Essays" and "Short posts" lists
- `sitemap.xml`
- `llms.txt`
- `extra_urls` in `state/dario.json`, for posts the other sources don't list yet

Every source can lag behind new posts, so each URL is fetched only once, the first time it appears. That fetch reads the title, the date and the first paragraph, and the result is saved in `state/dario.json`. If a fetch fails, the URL isn't marked as seen, and the next run tries it again.

To add a post by hand, put its URL in `extra_urls`.

### Morning Brew (`rssfeeds/morningbrew.py`)

The site's own feed cuts items off. Instead, this feed is built from the daily email from `crew@morningbrew.com`, read over IMAP. That can be a personal Gmail, because the script only ever touches Morning Brew's messages:

- **Read-only:** the folder is opened with `EXAMINE`, and every fetch uses `BODY.PEEK`. Nothing is marked as read, moved or changed.
- **Search:** the server-side search is limited to `FROM "crew@morningbrew.com"` within the last 90 days.
- **Exact sender check:** a substring search could also match a look-alike sender, so for each hit only the `From` header is fetched first. The full message is downloaded only when that address is exactly `crew@morningbrew.com`.
- **Nothing saved or logged:** no mail is written to disk. The log shows only counts, plus the subject of any Morning Brew issue that was skipped.
- **Folder:** with `folder = auto`, Gmail's All Mail is used, so archived issues still count. On other servers it is INBOX.
- **Size:** the feed keeps the newest 30 issues.

The feed is public, so `rssfeeds/sanitize.py` strips everything that tracks or identifies the reader:

- **Links:**
  - Click-tracking redirects are unwrapped to their real destination when it is encoded in the URL. Otherwise the link is removed and its text is kept.
  - `utm_*` and similar parameters are removed, as are subscriber IDs.
- **Footer and referral blocks:** any block with an unsubscribe, preferences, "view in browser", referral or share link is dropped.
- **Identity:** any block that contains the mailbox address, the name in the `To` header, or a word listed under `scrub` in the config is dropped.
- **Images:** tracking pixels, spacers and small icons are dropped.
- **Layout:** hidden preheaders, styles and layout tables are removed.
- **Final check:** if an issue still contains a tracker or the reader's address after cleaning, it is skipped rather than published.

Until the app password is in place, the feed is a valid channel with no items.

## Mailbox settings and the app password

The settings and the password stay on the mini and never go into this repo.

1. **Settings** go in `~/.config/rss-feeds/morningbrew.ini`, with mode `600`:

   ```ini
   [imap]
   host = imap.gmail.com
   port = 993
   user = you@gmail.com
   folder = auto
   sender = crew@morningbrew.com
   keychain_service = rss-feeds-morningbrew
   # scrub = YourName, YourSurname
   ```

2. **App password:** create one at https://myaccount.google.com/apppasswords. This needs 2-Step Verification. Store it in the login Keychain under service `rss-feeds-morningbrew`, with your Gmail address as the account. The command prompts for the password, so it never lands in your shell history:

   ```sh
   security add-generic-password -U -s rss-feeds-morningbrew -a you@gmail.com -T /usr/bin/security -w
   ```

   As an alternative, put `password = …` in the `.ini` file. The Keychain is the better place for it.

3. **Test it:**
   - `python3 -m rssfeeds.morningbrew` updates `feeds/morningbrew.xml` locally.
   - `scripts/run.sh morningbrew` also validates, commits and pushes.

## Schedule

```sh
scripts/install_launchd.sh            # install or update both agents
scripts/install_launchd.sh --remove   # uninstall
launchctl kickstart gui/$(id -u)/com.bohachevskyy.rss-feeds.dario   # run one now
tail -f ~/Library/Logs/rss-feeds.log
```

The agents run only while the user is logged in on the mini. A run missed while the Mac was asleep happens when it wakes. A run missed while it was shut down is skipped until the next day.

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
