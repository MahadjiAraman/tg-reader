"""Fetch public Telegram channels from their t.me/s/ web preview and build the reader site.

    python scripts/fetch.py --channels channels.txt --state state --site site

state/   one JSON per channel with the posts kept between runs (kept on the `data` branch)
site/    what GitHub Pages serves: index.html, data/index.json, data/c/<name>.json, feed.xml
"""
import argparse
import email.utils
import json
import os
import random
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html import escape

from bs4 import BeautifulSoup, NavigableString, Tag

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
KEEP_POSTS = 100          # posts kept per channel
CATCHUP_PAGES = 3         # extra pages fetched for a busy channel to close the gap
FEED_ITEMS = 300          # items in feed.xml
NAME_RE = re.compile(r"^[A-Za-z0-9_]{4,64}$")


# ---------------------------------------------------------------- channel list

def read_channels(path):
    names, invalid, seen = [], [], set()
    for line in open(path, encoding="utf-8"):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = re.match(r"^(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/(?:s/)?([^/?#]+)", s)
        name = m.group(1) if m else s.lstrip("@")
        if name.startswith("+") or name.lower() == "joinchat" or not NAME_RE.match(name):
            invalid.append(s)
            continue
        if name.lower() not in seen:
            seen.add(name.lower())
            names.append(name)
    return names, invalid


# ---------------------------------------------------------------- http

def get(url, tries=4):
    """Return (status, final_url, body). Backs off on 429 / 5xx."""
    for attempt in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.geturl(), r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                wait = int(e.headers.get("Retry-After") or 0) or 10 * (attempt + 1)
                print(f"  {e.code} on {url}, waiting {wait}s", flush=True)
                time.sleep(min(wait, 120))
                continue
            return e.code, url, ""
        except Exception as e:
            print(f"  {type(e).__name__} on {url}", flush=True)
            time.sleep(5 * (attempt + 1))
    return 0, url, ""


# ---------------------------------------------------------------- parsing

ALLOWED = {"a", "b", "strong", "i", "em", "u", "s", "del", "code", "pre", "br", "blockquote"}


def clean_html(node):
    """Whitelist-sanitise Telegram's message HTML."""
    if node is None:
        return ""
    out = []
    for child in node.children:
        if isinstance(child, NavigableString):
            out.append(escape(str(child), quote=False))
            continue
        if not isinstance(child, Tag):
            continue
        name = child.name
        classes = child.get("class") or []
        if name == "i" and "emoji" in classes:          # emoji image wrapper: keep the character
            out.append(escape(child.get_text(), quote=False))
        elif name == "br":
            out.append("<br>")
        elif name == "a":
            href = child.get("href") or ""
            inner = clean_html(child)
            if href.startswith(("http://", "https://", "tg://")):
                out.append(f'<a href="{escape(href)}" target="_blank" rel="noopener noreferrer">{inner}</a>')
            else:
                out.append(inner)
        elif name == "tg-spoiler" or "tg-spoiler" in classes:
            out.append(f'<span class="spoiler">{clean_html(child)}</span>')
        elif name in ALLOWED:
            out.append(f"<{name}>{clean_html(child)}</{name}>")
        else:                                            # unknown tag: keep its text only
            out.append(clean_html(child))
    return "".join(out)


def bg_url(tag):
    if tag is None:
        return ""
    m = re.search(r"background-image:url\('([^']+)'\)", tag.get("style") or "")
    return m.group(1) if m else ""


def text_of(tag, sel):
    t = tag.select_one(sel) if tag else None
    return t.get_text(" ", strip=True) if t else ""


def parse_page(body, name):
    soup = BeautifulSoup(body, "html.parser")
    info = {
        "title": text_of(soup, ".tgme_channel_info_header_title") or name,
        "description": clean_html(soup.select_one(".tgme_channel_info_description")),
        "avatar": "",
        "subscribers": "",
    }
    img = soup.select_one(".tgme_page_photo_image img")
    if img and img.get("src"):
        info["avatar"] = img["src"]
    for c in soup.select(".tgme_channel_info_counter"):
        if "subscriber" in text_of(c, ".counter_type"):
            info["subscribers"] = text_of(c, ".counter_value")

    posts = []
    for msg in soup.select(".tgme_widget_message[data-post]"):
        try:
            pid = int(msg["data-post"].rsplit("/", 1)[1])
        except (ValueError, IndexError):
            continue
        if "service_message" in (msg.get("class") or []):
            continue
        bubble = msg.select_one(".tgme_widget_message_bubble") or msg
        t = msg.select_one(".tgme_widget_message_date time")
        post = {"id": pid, "date": t["datetime"] if t and t.get("datetime") else ""}

        txt = bubble.find("div", class_="tgme_widget_message_text", recursive=False)
        if txt is None:
            for cand in bubble.select(".tgme_widget_message_text"):
                if not cand.find_parent(class_=["tgme_widget_message_reply", "tgme_widget_message_link_preview"]):
                    txt = cand
                    break
        if txt is not None:
            post["html"] = clean_html(txt)

        fwd = bubble.select_one(".tgme_widget_message_forwarded_from_name")
        if fwd:
            post["fwd"] = {"name": fwd.get_text(" ", strip=True), "url": fwd.get("href", "")}

        rep = bubble.select_one(".tgme_widget_message_reply")
        if rep:
            post["reply"] = {"name": text_of(rep, ".tgme_widget_message_author_name"),
                             "text": text_of(rep, ".tgme_widget_message_metatext")[:200],
                             "url": rep.get("href", "")}

        photos = [u for u in (bg_url(p) for p in bubble.select(".tgme_widget_message_photo_wrap")) if u]
        if photos:
            post["photos"] = photos

        videos = []
        for v in bubble.select(".tgme_widget_message_video_player, .tgme_widget_message_roundvideo_player"):
            vid = v.select_one("video")
            videos.append({"thumb": bg_url(v.select_one(".tgme_widget_message_video_thumb, .tgme_widget_message_roundvideo_thumb")),
                           "src": vid.get("src", "") if vid else "",
                           "duration": text_of(v, ".message_video_duration, .tgme_widget_message_roundvideo_duration")})
        if videos:
            post["videos"] = videos

        docs = [text_of(d, ".tgme_widget_message_document_title") or "file"
                for d in bubble.select(".tgme_widget_message_document_wrap")]
        if docs:
            post["docs"] = docs
        if bubble.select_one(".tgme_widget_message_voice_player, audio"):
            post.setdefault("docs", []).append("audio")

        poll = bubble.select_one(".tgme_widget_message_poll_question")
        if poll:
            post["poll"] = {"q": poll.get_text(" ", strip=True),
                            "options": [text_of(o, ".tgme_widget_message_poll_option_text")
                                        for o in bubble.select(".tgme_widget_message_poll_option")]}

        lp = bubble.select_one("a.tgme_widget_message_link_preview")
        if lp:
            post["preview"] = {"url": lp.get("href", ""),
                               "site": text_of(lp, ".link_preview_site_name"),
                               "title": text_of(lp, ".link_preview_title"),
                               "text": text_of(lp, ".link_preview_description")[:300],
                               "image": bg_url(lp.select_one(".link_preview_image, .link_preview_right_image"))}

        if bubble.select_one(".message_media_not_supported"):
            post["unsupported"] = True

        posts.append(post)
    return info, posts


# ---------------------------------------------------------------- per channel

def fetch_channel(name, stored):
    """Return (info, new_posts, status). status: ok | unavailable | error:<code>."""
    status, final, body = get(f"https://t.me/s/{name}")
    if status != 200:
        return None, [], f"error:{status}"
    if "/s/" not in urllib.parse.urlparse(final).path or "tgme_channel_info" not in body:
        return None, [], "unavailable"
    info, posts = parse_page(body, name)
    if not posts:
        return info, [], "unavailable"

    known_max = max((p["id"] for p in stored), default=0)
    pages = 0
    while known_max and pages < CATCHUP_PAGES:
        oldest = min(p["id"] for p in posts)
        if oldest <= known_max + 1:
            break
        pages += 1
        time.sleep(1.0)
        st, _, b2 = get(f"https://t.me/s/{name}?before={oldest}")
        if st != 200:
            break
        _, more = parse_page(b2, name)
        more = [p for p in more if p["id"] < oldest]
        if not more:
            break
        posts.extend(more)
    return info, posts, "ok"


def merge(stored, fresh):
    byid = {p["id"]: p for p in stored}
    for p in fresh:
        byid[p["id"]] = p
    return sorted(byid.values(), key=lambda p: p["id"], reverse=True)[:KEEP_POSTS]


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def dump_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- feed

def plain(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html or "")).strip()


def build_feed(entries, site_url):
    items = []
    for name, title, p in entries[:FEED_ITEMS]:
        text = plain(p.get("html", ""))
        head = (text[:90] + "…") if len(text) > 90 else (text or "[media]")
        body = p.get("html", "")
        for u in p.get("photos", [])[:4]:
            body += f'<p><img src="{escape(u)}"></p>'
        try:
            pub = email.utils.format_datetime(datetime.fromisoformat(p["date"]))
        except (ValueError, KeyError):
            pub = ""
        link = f"https://t.me/{name}/{p['id']}"
        items.append(
            "<item>"
            f"<title>{escape(title)}: {escape(head)}</title>"
            f"<link>{link}</link><guid isPermaLink=\"true\">{link}</guid>"
            f"<pubDate>{pub}</pubDate>"
            f"<description>{escape(body)}</description>"
            "</item>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel>'
            f"<title>Telegram reader</title><link>{escape(site_url)}</link>"
            "<description>Posts from followed public Telegram channels</description>"
            + "".join(items) + "</channel></rss>\n")


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--channels", default="channels.txt")
    ap.add_argument("--state", default="state")
    ap.add_argument("--site", default="site")
    ap.add_argument("--delay", type=float, default=1.0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--site-url", default="")
    ap.add_argument("--publish-only", action="store_true",
                    help="rebuild the site from saved posts without contacting Telegram")
    args = ap.parse_args()

    names, invalid = read_channels(args.channels)
    if args.limit:
        names = names[: args.limit]
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    prev_index = {c["name"]: c for c in load_json(os.path.join(args.state, "index.json"), {}).get("channels", [])}

    data_dir = os.path.join(args.site, "data", "c")
    if os.path.isdir(os.path.join(args.site, "data")):
        shutil.rmtree(os.path.join(args.site, "data"))
    os.makedirs(data_dir, exist_ok=True)

    channels, feed_entries, counts = [], [], {"ok": 0, "unavailable": 0, "error": 0}
    t0 = time.time()
    for i, name in enumerate(names):
        state_path = os.path.join(args.state, "c", f"{name}.json")
        stored = load_json(state_path, {})
        prev = prev_index.get(name, {})
        if args.publish_only:
            info, fresh, status = None, [], prev.get("status", "ok" if stored.get("posts") else "unavailable")
        else:
            info, fresh, status = fetch_channel(name, stored.get("posts", []))
        kind = status.split(":")[0]
        counts[kind] = counts.get(kind, 0) + 1

        posts = merge(stored.get("posts", []), fresh)
        info = info or stored.get("info") or {"title": name, "description": "", "avatar": "", "subscribers": ""}
        rec = {
            "name": name,
            "title": info["title"],
            "avatar": info.get("avatar", ""),
            "status": kind,
            "checked": prev.get("checked", "") if args.publish_only else now,
            "last_ok": now if kind == "ok" else prev.get("last_ok", ""),
            "last_id": posts[0]["id"] if posts else 0,
            "last_date": posts[0]["date"] if posts else "",
            "count": len(posts),
        }
        channels.append(rec)
        if posts or kind == "ok":
            dump_json(state_path, {"info": info, "posts": posts})
        dump_json(os.path.join(data_dir, f"{name}.json"), {"info": info, "posts": posts})
        feed_entries.extend((name, info["title"], p) for p in posts[:20])
        print(f"[{i + 1}/{len(names)}] {name}: {status}, {len(fresh)} fetched, {len(posts)} kept", flush=True)
        if i < len(names) - 1 and not args.publish_only:
            time.sleep(args.delay + random.uniform(0, 0.5))

    if args.publish_only:
        now = load_json(os.path.join(args.state, "index.json"), {}).get("updated", now)
    index = {"updated": now, "channels": channels, "invalid": invalid,
             "seconds": round(time.time() - t0)}
    dump_json(os.path.join(args.state, "index.json"), index)
    dump_json(os.path.join(args.site, "data", "index.json"), index)

    feed_entries.sort(key=lambda e: e[2].get("date", ""), reverse=True)
    with open(os.path.join(args.site, "feed.xml"), "w", encoding="utf-8") as f:
        f.write(build_feed(feed_entries, args.site_url))

    here = os.path.dirname(os.path.abspath(__file__))
    shutil.copy(os.path.join(here, "..", "web", "index.html"), os.path.join(args.site, "index.html"))
    open(os.path.join(args.site, ".nojekyll"), "w").close()

    print(f"SUMMARY: {counts} in {index['seconds']}s; invalid lines: {invalid}", flush=True)
    if counts["ok"] == 0 and names:
        print("No channel could be read: treating the run as failed", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
