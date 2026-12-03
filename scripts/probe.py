"""Check how t.me/s/<channel> answers: status, redirect, post count.

Usage: python scripts/probe.py channels.txt [limit] [delay_seconds] [out.tsv]
"""
import re
import sys
import time
import urllib.error
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


def load(path):
    names = []
    for line in open(path, encoding="utf-8"):
        s = line.strip()
        if s and not s.startswith("#"):
            names.append(s)
    return names


def probe(name):
    url = f"https://t.me/s/{name}"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8", "replace")
            status, final = r.status, r.geturl()
    except urllib.error.HTTPError as e:
        return name, e.code, url, 0, "", round(time.time() - t0, 2)
    except Exception as e:  # network error
        return name, "ERR", type(e).__name__, 0, "", round(time.time() - t0, 2)
    posts = len(re.findall(r'class="tgme_widget_message_wrap', body))
    dates = re.findall(r'<time datetime="([^"]+)"', body)
    return name, status, final, posts, dates[-1] if dates else "", round(time.time() - t0, 2)


def main():
    path = sys.argv[1]
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    delay = float(sys.argv[3]) if len(sys.argv) > 3 else 1.0
    out = sys.argv[4] if len(sys.argv) > 4 else None
    names = load(path)
    if limit:
        names = names[:limit]
    rows = []
    for i, n in enumerate(names):
        row = probe(n)
        rows.append(row)
        print("\t".join(str(x) for x in row), flush=True)
        if i < len(names) - 1:
            time.sleep(delay)
    ok = sum(1 for r in rows if r[1] == 200 and r[3] > 0)
    print(f"SUMMARY: {ok}/{len(rows)} returned posts", flush=True)
    if out:
        with open(out, "w", encoding="utf-8") as f:
            for r in rows:
                f.write("\t".join(str(x) for x in r) + "\n")


if __name__ == "__main__":
    main()
