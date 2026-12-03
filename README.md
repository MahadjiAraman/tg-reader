# Telegram reader

Reads public Telegram channels from their `t.me/s/` web preview every hour and publishes them as one web page.
No Telegram app or account is used.

- **Reading page:** https://mahadjiaraman.github.io/tg-reader/
- **RSS feed of all channels** (optional, for a feed reader): https://mahadjiaraman.github.io/tg-reader/feed.xml

## Add or remove channels
Edit [`channels.txt`](https://github.com/MahadjiAraman/tg-reader/edit/main/channels.txt) in the browser: one channel per line, as a `t.me/...` link, `@name` or plain name.
Lines starting with `#` are ignored. Press **Commit changes**; the page updates in about 15 minutes.

## What it cannot read
- Private channels, groups and invite links (`t.me/+...`).
- Channels whose owner turned off the web preview: they appear under "Couldn't read".
- Videos and files: shown as a link to Telegram unless the video is small.

## How it works
`.github/workflows/update.yml` runs hourly (GitHub may start it some minutes late), runs `scripts/fetch.py`,
keeps the last 100 posts per channel on the `data` branch and publishes `site/` to GitHub Pages.
"Read" and "new" marks are stored in your browser, per device.
