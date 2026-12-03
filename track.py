#!/usr/bin/env python3
"""Snapshot YouTube playlist video stats and build a video-comparison dashboard.

Usage:
    export YOUTUBE_API_KEY=...          # YouTube Data API v3 key
    python3 track.py                    # fetch snapshot + rebuild dashboard
    python3 track.py --dashboard-only   # rebuild dashboard from existing snapshots
    python3 track.py --focus VIDEO_ID   # preselect a video on the dashboard
"""
import argparse
import csv
import html
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

PLAYLIST_ID = "PLXH3Ganl_qaQ"
API = "https://www.googleapis.com/youtube/v3"
ROOT = Path(__file__).resolve().parent
SNAP_DIR = ROOT / "snapshots"
DASHBOARD = ROOT / "youtube.html"
COMBINED_PAGE = ROOT / "index.html"  # GitHub Pages home page: all four platforms added up
METRICS = ("views", "likes", "comments")
TIKTOK_URL = "https://www.tiktok.com/@breakthroughprize"
TIKTOK_PAGE = ROOT / "tiktok.html"
TIKTOK_SCAN = 100  # newest TikTok posts to check each run
# Facebook and Instagram need a login to read, so their numbers come from hand-edited CSVs.
MANUAL_DIR = ROOT / "manual"
MANUAL_COLS = ("youtube_id", "entry", "likes", "post_url", "updated")
MANUAL = {
    "facebook": {"name": "Facebook", "account": "Breakthrough Prize on Facebook",
                 "url": "https://www.facebook.com/BreakthroughPrize", "metric": "Likes + reactions"},
    "instagram": {"name": "Instagram", "account": "@breakthrough on Instagram",
                  "url": "https://www.instagram.com/breakthrough", "metric": "Instagram likes"},
}
NAV = (("all", "index.html", "All platforms"), ("youtube", "youtube.html", "YouTube"), ("tiktok", "tiktok.html", "TikTok"),
       ("facebook", "facebook.html", "Facebook"), ("instagram", "instagram.html", "Instagram"))

# 2026 Popular Vote: ranked on likes (YouTube likes + Facebook reactions).
VOTE_START = datetime(2026, 11, 24, tzinfo=timezone.utc)
VOTE_END = datetime(2026, 12, 10, tzinfo=timezone.utc)  # end of Dec 9 (UTC assumed)
BENCHMARK = 66_000  # last year's top score, in likes
PACE_WINDOWS_DAYS = (1, 2, 3, 4, 5)  # pace windows the dashboard user can pick from
DEFAULT_WINDOW_DAYS = 1
MIN_SPAN_HOURS = 6  # trend/range stay hidden until the pace window covers at least this much data
# Momentum compares the N-day pace with a 2N-day pace (falls back to the average since launch).
TREND_BAND = 0.15  # recent/long pace within ±15% counts as steady


def api_get(endpoint, **params):
    params["key"] = os.environ["YOUTUBE_API_KEY"]
    url = f"{API}/{endpoint}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        sys.exit(f"API error {e.code}: {e.read().decode()}")


def fetch_playlist(playlist_id):
    ids, token = [], None
    while True:
        params = {"part": "contentDetails", "playlistId": playlist_id, "maxResults": 50}
        if token:
            params["pageToken"] = token
        data = api_get("playlistItems", **params)
        ids += [i["contentDetails"]["videoId"] for i in data.get("items", [])]
        token = data.get("nextPageToken")
        if not token:
            break

    videos = {}
    for n in range(0, len(ids), 50):
        data = api_get("videos", part="snippet,statistics", id=",".join(ids[n:n + 50]))
        for v in data.get("items", []):
            s = v.get("statistics", {})
            videos[v["id"]] = {
                "title": v["snippet"]["title"],
                "channel": v["snippet"].get("channelTitle", ""),
                "published": v["snippet"].get("publishedAt", ""),
                # likes/comments may be hidden or disabled -> None
                "views": int(s["viewCount"]) if "viewCount" in s else None,
                "likes": int(s["likeCount"]) if "likeCount" in s else None,
                "comments": int(s["commentCount"]) if "commentCount" in s else None,
            }
    return videos


def ytdlp_cmd():
    """Command that runs yt-dlp (CLI or Python module), or None if it isn't installed."""
    if shutil.which("yt-dlp"):
        return ["yt-dlp"]
    try:
        import yt_dlp  # noqa: F401
        return [sys.executable, "-m", "yt_dlp"]
    except ImportError:
        return None


def fetch_tiktok():
    """Public stats of the account's posts since shortly before voting opened, via yt-dlp
    (unofficial: TikTok has no public API for this). Returns {} if unavailable."""
    cmd = ytdlp_cmd()
    if not cmd:
        print("TikTok skipped: yt-dlp not installed (pip install yt-dlp).")
        return {}
    since = int(VOTE_START.timestamp()) - 7 * 86400
    try:
        out = subprocess.run(cmd + ["--skip-download", "-j", "--ignore-errors", "--no-warnings",
                                    "--playlist-end", str(TIKTOK_SCAN), "--match-filters", f"timestamp>={since}",
                                    TIKTOK_URL], capture_output=True, text=True, timeout=900).stdout
    except (subprocess.TimeoutExpired, OSError) as e:
        print(f"TikTok skipped: {e}")
        return {}
    posts = {}
    for line in out.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        posts[d["id"]] = {
            "desc": d.get("description") or d.get("title") or "",
            "posted": d.get("timestamp"),
            "likes": d.get("like_count"), "views": d.get("view_count"),
            "comments": d.get("comment_count"), "shares": d.get("repost_count"),
        }
    # Posts the profile feed doesn't list: links pasted into manual/tiktok.csv, fetched one by one.
    path = MANUAL_DIR / "tiktok.csv"
    links = []
    if path.exists():
        with path.open(newline="") as f:
            links = [r for r in csv.DictReader(f) if re.search(r"/video/\d+", r.get("post_url") or "")]
    for r in links:
        tid = re.search(r"/video/(\d+)", r["post_url"]).group(1)
        if tid not in posts:
            try:
                line = subprocess.run(cmd + ["--skip-download", "-j", "--no-warnings", r["post_url"].strip()],
                                      capture_output=True, text=True, timeout=120).stdout
                d = json.loads(line.splitlines()[0])
            except (subprocess.TimeoutExpired, OSError, ValueError, IndexError):
                print(f"TikTok: couldn't read {r['post_url']}")
                continue
            posts[tid] = {"desc": d.get("description") or d.get("title") or "", "posted": d.get("timestamp"),
                          "likes": d.get("like_count"), "views": d.get("view_count"),
                          "comments": d.get("comment_count"), "shares": d.get("repost_count")}
        if posts.get(tid) and r.get("youtube_id"):
            posts[tid]["yt_id"] = r["youtube_id"]
    print(f"TikTok: {len(posts)} posts ({len(links)} from manual/tiktok.csv)" if posts
          else "TikTok: no posts fetched (blocked or changed?)")
    return posts


def take_snapshot():
    if not os.environ.get("YOUTUBE_API_KEY"):
        sys.exit("Set YOUTUBE_API_KEY (YouTube Data API v3 key) first.")
    now = datetime.now(timezone.utc)
    videos = fetch_playlist(PLAYLIST_ID)
    snap = {"timestamp": now.isoformat(timespec="seconds"), "playlist_id": PLAYLIST_ID,
            "videos": videos}
    tiktok = fetch_tiktok()
    if tiktok:  # left out when TikTok couldn't be read, so pace calculations skip this snapshot
        snap["tiktok"] = tiktok
    SNAP_DIR.mkdir(exist_ok=True)
    path = SNAP_DIR / f"{now.strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(snap, indent=2))
    print(f"Saved {len(snap['videos'])} videos -> {path.relative_to(ROOT)}")


def load_snapshots():
    return [json.loads(p.read_text()) for p in sorted(SNAP_DIR.glob("*.json"))]


def days_between(a, b):
    return max((b - a).total_seconds() / 86400, 0)


def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def parse_region(title):
    """'Dora, Physics, Brazil, South/Central America Region: ...' -> 'South/Central America'."""
    m = re.search(r",\s*([^,:]+?)\s+Region\s*:", title)
    return m.group(1).strip() if m else None


def rank_group(group, prefix):
    """Set rank/lead fields (keys prefixed with `prefix`) within a likes-sorted group."""
    lk = lambda r: r["likes"] or 0  # hidden likes count as 0
    for i, r in enumerate(group):
        r[prefix + "rank"] = i + 1
        r[prefix + "size"] = len(group)
        r[prefix + "lead"] = (lk(r) - lk(group[1])) if i == 0 and len(group) > 1 else None


def pick_baseline(snaps, hours, fallback=True):
    """Snapshot to measure pace against: the newest one at least `hours` older than the latest
    (smooths out frequent scheduled runs), else the oldest one if `fallback`, else None."""
    if len(snaps) < 2:
        return None
    now = parse_ts(snaps[-1]["timestamp"])
    older = [s for s in snaps[:-1] if days_between(parse_ts(s["timestamp"]), now) * 24 >= hours]
    return older[-1] if older else (snaps[0] if fallback else None)


def pace_since(v, base, now):
    """Likes/day of video dict `v` (latest) since snapshot `base`, or None."""
    if not base:
        return None
    d, b = days_between(parse_ts(base["timestamp"]), now), base["videos"].get
    old = (b(v["_id"]) or {}).get("likes")
    return (v["likes"] - old) / d if d > 0 and v["likes"] is not None and old is not None else None


def momentum(recent, long):
    """Trend ratio: recent pace / longer-term pace (None if either is missing or long is 0)."""
    if recent is None or long is None or long <= 0:
        return None
    return recent / long


def window_metrics(snaps, days):
    """All per-video figures (pace, Δ, trend, ranks) for an N-day pace window."""
    latest = snaps[-1]
    now = parse_ts(latest["timestamp"])
    prev = pick_baseline(snaps, days * 24)  # newest snapshot ≥ N days old, else the oldest one
    long_base = pick_baseline(snaps, days * 48, fallback=False)  # 2N days for momentum
    gap_days = days_between(parse_ts(prev["timestamp"]), now) if prev else 0
    pv = prev["videos"] if prev else {}

    videos, skipped = [], []
    for vid, v in latest["videos"].items():
        likes, p = v["likes"], pv.get(vid, {})
        start = max(VOTE_START, parse_ts(v["published"])) if v["published"] else VOTE_START
        elapsed = days_between(start, now)
        avg_pace = likes / elapsed if likes is not None and elapsed > 0 else None
        recent = ((likes - p["likes"]) / gap_days
                  if gap_days > 0 and likes is not None and p.get("likes") is not None else None)
        long_pace = pace_since({**v, "_id": vid}, long_base, now)
        if long_pace is None:  # not 2N days of snapshots yet: compare against the average since launch
            long_pace = avg_pace
        trend = momentum(recent, long_pace) if gap_days * 24 >= MIN_SPAN_HOURS else None
        region = parse_region(v["title"])
        if region is None:  # e.g. the playlist intro video - not a contest entry
            skipped.append(v["title"])
            continue
        videos.append({
            "id": vid, "title": v["title"], "region": region,
            "views": v["views"], "likes": likes,
            "likes_d": (likes - p["likes"]) if recent is not None else None,
            "avg_pace": avg_pace, "recent_pace": recent, "long_pace": long_pace,
            "trend": trend,
            "lpv": likes / v["views"] if likes is not None and v["views"] else None,
        })

    videos.sort(key=lambda r: -(r["likes"] or 0))
    rank_group(videos, "")
    for reg in {r["region"] for r in videos}:
        rank_group([r for r in videos if r["region"] == reg], "reg_")
    long_h = days_between(parse_ts(long_base["timestamp"]), now) * 24 if long_base else None
    return {"videos": videos, "hasRecent": gap_days > 0, "gapHours": round(gap_days * 24, 1),
            "longLabel": f"last {long_h:.0f} h" if long_h else "avg since launch",
            "hasTrend": any(r["trend"] is not None for r in videos)}, skipped


def build_dashboard(snaps, focus=None, benchmark=BENCHMARK):
    if not snaps:
        sys.exit("No snapshots yet - run without --dashboard-only first.")
    latest = snaps[-1]
    now = parse_ts(latest["timestamp"])
    left = days_between(now, VOTE_END)
    windows, skipped = {}, []
    for d in PACE_WINDOWS_DAYS:
        windows[str(d)], skipped = window_metrics(snaps, d)
    videos = windows[str(DEFAULT_WINDOW_DAYS)]["videos"]

    if focus and not any(r["id"] == focus for r in videos):
        print(f"Warning: --focus {focus} not an entry in the playlist; defaulting to likes leader.")
        focus = None
    data = {"windows": windows, "defaultWindow": str(DEFAULT_WINDOW_DAYS),
            "focus": focus or videos[0]["id"], "benchmark": benchmark,
            "daysLeft": left, "trendBand": TREND_BAND, "minSpan": MIN_SPAN_HOURS}
    span_h = days_between(parse_ts(snaps[0]["timestamp"]), now) * 24
    sub = (f'<a href="https://www.youtube.com/playlist?list={PLAYLIST_ID}">2026 Popular Vote playlist</a>'
           f' · snapshot {latest["timestamp"]} · <b>{left:.1f} days left</b> (ends Dec 9)'
           + (f" · snapshots cover {span_h:.1f} h" if len(snaps) > 1 else
              " · run again later to get recent likes/day")
           + (f' · excluded (no region in title): {html.escape("; ".join(skipped))}' if skipped else ""))
    page = TEMPLATE.replace("__NAV__", nav("youtube")).replace("__SUB__", sub).replace(
        "__DATA__", json.dumps(data).replace("</", "<\\/"))
    DASHBOARD.write_text(page)
    print(f"Dashboard -> {DASHBOARD}")
    likes = {"tiktok": build_tiktok(snaps)}
    for key in MANUAL:
        likes[key] = build_manual(snaps, key)
    build_combined(snaps, likes, benchmark)


def entry_key(text):
    """'Dora, Physics, Brazil, South/Central America Region: ...' -> 'dora, physics, brazil' (links platforms)."""
    head = text.split(":")[0]
    reg = parse_region(text)
    if reg:
        head = re.sub(r",\s*" + re.escape(reg) + r"\s+Region$", "", head)
    return re.sub(r"\s+", " ", head).strip().lower()


def build_tiktok(snaps):
    """tiktok.html: contest entries on the Breakthrough TikTok account, with YouTube likes alongside."""
    tsnaps = [s for s in snaps if s.get("tiktok")]
    if not tsnaps:
        TIKTOK_PAGE.write_text(TIKTOK_TEMPLATE.replace("__NAV__", nav("tiktok")).replace("__SUB__", "No TikTok data yet - install yt-dlp and run "
                                                        "<code>python3 track.py</code>.").replace("__DATA__", "null"))
        print(f"TikTok page (no data yet) -> {TIKTOK_PAGE}")
        return {}
    latest, now = tsnaps[-1], parse_ts(tsnaps[-1]["timestamp"])
    prev = pick_baseline(tsnaps, DEFAULT_WINDOW_DAYS * 24)
    gap = days_between(parse_ts(prev["timestamp"]), now) if prev else 0
    yt = {entry_key(v["title"]): (vid, v) for vid, v in snaps[-1]["videos"].items() if parse_region(v["title"])}
    by_id = {vid: (vid, v) for vid, v in yt.values()}
    rows = []
    for tid, t in latest["tiktok"].items():
        ytid, yv = by_id.get(t.get("yt_id")) or yt.get(entry_key(t["desc"]), (None, {}))
        region = parse_region(t["desc"]) or (parse_region(yv["title"]) if ytid else None)
        if not region:  # announcements, ceremony clips, etc.
            continue
        title = t["desc"].split(":")[0] if parse_region(t["desc"]) else yv["title"].split(":")[0]
        old = (prev["tiktok"].get(tid) or {}).get("likes") if prev else None
        d = t["likes"] - old if gap > 0 and t["likes"] is not None and old is not None else None
        start = max(VOTE_START.timestamp(), t["posted"] or 0)
        elapsed = (now.timestamp() - start) / 86400
        rows.append({
            "id": tid, "title": title, "region": region,
            "likes": t["likes"], "views": t["views"], "comments": t["comments"], "shares": t["shares"],
            "likes_d": d, "pace": d / gap if d is not None else
            (t["likes"] / elapsed if t["likes"] is not None and elapsed > 0 else None),
            "lpv": t["likes"] / t["views"] if t["likes"] is not None and t["views"] else None,
            "yt_id": ytid,
        })
    rows.sort(key=lambda r: -(r["likes"] or 0))
    for i, r in enumerate(rows):
        r["rank"] = i + 1
    entries = sum(1 for v in snaps[-1]["videos"].values() if parse_region(v["title"]))
    found = {r["yt_id"]: r["id"] for r in rows if r["yt_id"]}
    missing = sorted(v["title"].split(":")[0] for vid, v in by_id.values() if vid not in found)
    write_tiktok_links(by_id, found)
    sub = (f'<a href="{TIKTOK_URL}">@breakthroughprize on TikTok</a> · snapshot {latest["timestamp"]}'
           f' · {len(rows)} of {entries} entries found'
           + (f' · not in the profile feed yet: {html.escape("; ".join(missing))}'
              ' (paste their links into <code>manual/tiktok.csv</code>)' if missing else "")
           + (f" · pace over last {gap * 24:.1f} h" if gap > 0 else " · likes/day = average since posted")
           + ' · read with yt-dlp (unofficial; may break if TikTok changes its site)')
    data = {"rows": rows, "hasRecent": gap > 0}
    TIKTOK_PAGE.write_text(TIKTOK_TEMPLATE.replace("__NAV__", nav("tiktok")).replace("__SUB__", sub).replace(
        "__DATA__", json.dumps(data).replace("</", "<\\/")))
    print(f"TikTok page -> {TIKTOK_PAGE}")
    return {r["yt_id"]: r["likes"] for r in rows if r["yt_id"]}


def write_tiktok_links(by_id, found):
    """manual/tiktok.csv: one row per entry; post_url is pre-filled once found, blank ones are for pasting links."""
    path = MANUAL_DIR / "tiktok.csv"
    rows = {}
    if path.exists():
        with path.open(newline="") as f:
            rows = {r["youtube_id"]: r for r in csv.DictReader(f) if r.get("youtube_id")}
    for vid, v in by_id.values():
        r = rows.setdefault(vid, {"youtube_id": vid, "entry": v["title"].split(":")[0], "post_url": ""})
        r["status"] = "found" if vid in found else "missing"
        if vid in found and not (r.get("post_url") or "").strip():
            r["post_url"] = f"{TIKTOK_URL}/video/{found[vid]}"
    MANUAL_DIR.mkdir(exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, ("youtube_id", "entry", "status", "post_url"), extrasaction="ignore")
        w.writeheader()
        w.writerows(sorted(rows.values(), key=lambda r: (r["status"] == "found", r["entry"])))


def int_or_none(s):
    s = (s or "").replace(",", "").strip()
    return int(s) if s.isdigit() else None


def build_manual(snaps, key):
    """facebook.html / instagram.html from a hand-edited CSV in manual/ (these sites need a login to read).
    Creates the CSV with every entry listed, so only likes / post_url / updated need filling in."""
    p = MANUAL[key]
    yt = {vid: v for vid, v in snaps[-1]["videos"].items() if parse_region(v["title"])}
    path = MANUAL_DIR / f"{key}.csv"
    rows_in = {}
    if path.exists():
        with path.open(newline="") as f:
            rows_in = {r["youtube_id"]: r for r in csv.DictReader(f) if r.get("youtube_id")}
    missing = [vid for vid in yt if vid not in rows_in]
    if missing or not path.exists():  # add new entries, keep what's been filled in
        MANUAL_DIR.mkdir(exist_ok=True)
        for vid in missing:
            rows_in[vid] = {"youtube_id": vid, "entry": yt[vid]["title"].split(":")[0]}
        with path.open("w", newline="") as f:
            w = csv.DictWriter(f, MANUAL_COLS, extrasaction="ignore")
            w.writeheader()
            w.writerows(sorted(rows_in.values(), key=lambda r: r.get("entry", "")))
    rows = []
    for vid, v in yt.items():
        r = rows_in.get(vid, {})
        likes = int_or_none(r.get("likes"))
        rows.append({"id": vid, "title": v["title"].split(":")[0], "region": parse_region(v["title"]),
                     "likes": likes, "url": (r.get("post_url") or "").strip(),
                     "updated": (r.get("updated") or "").strip()})
    rows.sort(key=lambda r: (r["likes"] is None, -(r["likes"] or 0), r["title"]))
    for i, r in enumerate(rows):
        r["rank"] = i + 1
    filled = sum(r["likes"] is not None for r in rows)
    sub = (f'<a href="{p["url"]}">{p["account"]}</a> · {filled} of {len(rows)} entries filled in'
           f' · entered by hand in <code>manual/{key}.csv</code> ({p["name"]} needs a login to read automatically)'
           )
    data = {"rows": rows, "metric": p["metric"], "name": p["name"]}
    page = (MANUAL_TEMPLATE.replace("__NAV__", nav(key)).replace("__NAME__", p["name"])
            .replace("__SUB__", sub).replace("__DATA__", json.dumps(data).replace("</", "<\\/")))
    (ROOT / f"{key}.html").write_text(page)
    print(f"{p['name']} page ({filled}/{len(rows)} filled) -> {ROOT / (key + '.html')}")
    return {r["id"]: r["likes"] for r in rows if r["likes"] is not None}


def nav(on):
    links = []
    for k, href, label in NAV:
        cls = ' class="on"' if k == on else ""
        links.append(f'<a href="{href}"{cls}>{label}</a>')
    return '<p class="nav">' + "".join(links) + "</p>"


def build_combined(snaps, likes, benchmark=BENCHMARK):
    """index.html: every entry with its likes on each platform side by side, plus totals.
    likes = {"tiktok"|"facebook"|"instagram": {youtube_id: likes}} as returned by the platform builders."""
    rows = []
    for vid, v in snaps[-1]["videos"].items():
        region = parse_region(v["title"])
        if not region:
            continue
        r = {"id": vid, "title": v["title"].split(":")[0], "region": region, "youtube": v["likes"]}
        for k in ("tiktok", "facebook", "instagram"):
            r[k] = likes.get(k, {}).get(vid)
        vals = [r[k] for k in ("youtube", "tiktok", "facebook", "instagram")]
        r["total"] = sum(x or 0 for x in vals)
        r["platforms"] = sum(x is not None for x in vals)
        r["score"] = (r["youtube"] or 0) + (r["facebook"] or 0)
        r["bench"] = r["score"] / benchmark
        rows.append(r)
    rows.sort(key=lambda r: -r["total"])
    for i, r in enumerate(rows):
        r["rank"] = i + 1
    have = {k: sum(r[k] is not None for r in rows) for k in ("youtube", "tiktok", "facebook", "instagram")}
    sub = (f"{len(rows)} entries · YouTube snapshot {snaps[-1]['timestamp']} · data so far: "
           + ", ".join(f"{NAME} {have[k]}/{len(rows)}" for k, NAME in
                       (("youtube", "YouTube"), ("tiktok", "TikTok"), ("facebook", "Facebook"), ("instagram", "Instagram")))
           + " · missing numbers count as 0")
    COMBINED_PAGE.write_text(COMBINED_TEMPLATE.replace("__NAV__", nav("all")).replace("__SUB__", sub).replace(
        "__DATA__", json.dumps({"rows": rows}).replace("</", "<\\/")))
    print(f"All-platforms page -> {COMBINED_PAGE}")



TEMPLATE = """<!doctype html><html><head><meta charset="utf-8">
<title>Popular Vote Tracker: YouTube</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/water.css@2/out/dark.min.css">
<style>
/* Water.css (dark) supplies the base look; these rules adapt the dashboard to it. */
/* Layout: tabs across the top; below them the table (left, ~70%) and the selected row's detail panel (right, ~30%).
   Each column scrolls on its own so the page doesn't. */
body{max-width:none;margin:0;padding:.8rem 1.5rem 0;height:100vh;box-sizing:border-box;display:flex;flex-direction:column}
header h1{margin:0 0 .2rem;font-size:1.5rem}header p{margin:0 0 .6rem}
.nav{margin:0 0 .3rem!important;font-size:.9rem}.nav a{margin-right:1rem}.nav a.on{color:var(--text-bright);font-weight:700;text-decoration:none}
.layout{flex:1;min-height:0;display:grid;grid-template-columns:minmax(0,var(--split,70%)) 1.2rem minmax(0,1fr)}
/* Draggable divider between the table and the detail panel (see splitter() in JS). */
.gutter{cursor:col-resize;position:relative;touch-action:none;outline:none}
.gutter::before{content:"";position:absolute;top:0;bottom:.8rem;left:50%;width:2px;margin-left:-1px;background:#2c3a4a;border-radius:1px;transition:background .15s}
.gutter:hover::before,.gutter:focus-visible::before,.gutter.drag::before{background:var(--links);width:4px;margin-left:-2px}
body.dragging{cursor:col-resize;user-select:none}
.side{overflow-y:auto;padding:.6rem .4rem 1rem 0}
.main{display:flex;flex-direction:column;min-height:0}
.tablewrap{flex:1;min-height:0;overflow:auto;border:1px solid #2c3a4a;border-radius:10px;margin-bottom:.8rem}
.tablewrap table{margin:0;table-layout:auto}
.tablewrap th{position:sticky;top:0;z-index:1;background:var(--background-alt)}
@media (max-width:900px){body{height:auto}.layout{display:block}.side,.tablewrap{overflow:visible}.gutter{display:none}}
.panel{margin:.8rem 0}
.panel h2{margin:.1rem 0 .7rem;font-size:1rem;line-height:1.3}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:.6rem}
.card{background:var(--background-alt);border:1px solid #2c3a4a;border-radius:10px;padding:.7rem .85rem;min-width:0}
.card .s{margin-top:.15rem;line-height:1.35}
.k{font-size:.7rem;text-transform:uppercase;letter-spacing:.04em;color:var(--text-muted)}
.v{font-size:1.15rem;font-weight:700;color:var(--text-bright)}
.s{font-size:.85rem;color:var(--text-muted)}
table{table-layout:auto}
th,td{padding:.3rem .55rem;border-bottom:1px solid #2c3a4a;text-align:right;vertical-align:middle}
td:nth-child(2){white-space:nowrap}
th[data-k="region"]{text-align:left}
th{color:var(--text-muted);font-size:.85rem}
th:nth-child(2),td:nth-child(2){text-align:left}
th.sort{cursor:pointer;user-select:none}th.sort:hover{color:var(--text-bright)}
tr[data-id]:hover td{background:#26364a}
tr[data-id]{cursor:pointer}tr.focus td,tr.focus:hover td{background:#3a3418;font-weight:600;color:var(--text-bright)}
.tag{display:inline-block;background:#26364a;border-radius:4px;padding:0 .35rem;font-size:.8rem;color:#9fc6ee}
.up{color:#4ade80}.down{color:#f87171}.muted{color:var(--text-muted)}
.panel button{font-size:.8rem;padding:.3rem .8rem;margin:.8rem 0 0}
#tableTitle{margin:.6rem 0;font-size:1.15rem}
.tabs{display:flex;flex-wrap:wrap;gap:.4rem;margin:0}
.topbar{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:.6rem;margin:0 0 .2rem;padding-bottom:.6rem;border-bottom:1px solid #2c3a4a}
.winpick{align-items:center}.winpick span{font-size:.8rem;margin-right:.2rem}.winpick button{padding:.35rem .6rem}
.tabs button{padding:.35rem .8rem;margin:0;font-size:.85rem;border:1px solid #2c3a4a;background:var(--background)}
.tabs button.on{background:var(--selection);border-color:var(--selection);color:#fff}
.tag[data-region]{cursor:pointer}.tag[data-region]:hover{background:var(--selection);color:#fff}
</style></head><body>
<header>__NAV__
<h1>Popular Vote tracker: YouTube</h1>
<p class="muted">__SUB__</p></header>
<div class="topbar"><div class="tabs" id="tabs"></div><div class="tabs winpick" id="winPick"></div></div>
<div class="layout">
<main class="main">
<h2 id="tableTitle"></h2>
<div class="tablewrap" id="tablewrap"><table id="all"></table></div>
</main>
<div class="gutter" id="gutter" role="separator" aria-orientation="vertical" tabindex="0"
  title="Drag to resize · double-click to reset"></div>
<aside class="side">
<div class="panel" id="summary"></div>
</aside>
</div>
<script>
__JS__
</script></body></html>"""


JS = r"""
const D = __DATA__;
const B = D.benchmark, WINDOWS = Object.keys(D.windows);
// Pace window (days): every per-video figure is precomputed per window; useWindow() swaps the active set into V / D.
let V, win;
const useWindow = w => { win = D.windows[w] ? w : D.defaultWindow; const s = D.windows[win];
  V = s.videos; Object.assign(D, {hasRecent: s.hasRecent, gapHours: s.gapHours, longLabel: s.longLabel,
    hasTrend: s.hasTrend, paceWindow: D.minSpan}); };
useWindow(new URLSearchParams(location.hash.slice(1)).get("w") ?? D.defaultWindow);
D.videos = V;
let focus = D.focus, sortKey = "likes", view = null;  // view: null = full leaderboard, else a region name
const REGIONS = [...new Set(D.videos.map(v => v.region))].sort((a, b) => a.localeCompare(b));  // tabs: A→Z after "Leaderboard"
// Focus video and table view are kept in the URL hash (#v=VIDEO_ID&r=REGION) so a refresh or shared link keeps them.
const hashParams = () => new URLSearchParams(location.hash.slice(1));
const hashFocus = () => { const id = hashParams().get("v");
  return D.videos.some(v => v.id === id) ? id : null; };
const hashView = () => { const r = hashParams().get("r"); return REGIONS.includes(r) ? r : null; };
focus = hashFocus() ?? focus;
view = hashView();
const esc = s => s.replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const n0 = x => x == null ? "—" : Math.round(x).toLocaleString();
const pct = x => x == null ? "—" : (x * 100).toFixed(1) + "%";
const sgn = x => x == null ? "—" : `<span class="${x > 0 ? "up" : x < 0 ? "down" : "muted"}">${x > 0 ? "+" : ""}${Math.round(x).toLocaleString()}</span>`;
const pace = v => v.recent_pace ?? v.avg_pace;
// Momentum: recent pace vs longer-term pace. ↑ speeding up, ↓ slowing, → steady (within ±trendBand).
const trendHtml = v => {
  const t = v.trend; if (t == null) return `<span class="muted">—</span>`;
  const d = t - 1, cls = d > D.trendBand ? "up" : d < -D.trendBand ? "down" : "muted";
  const arrow = cls === "up" ? "↑" : cls === "down" ? "↓" : "→";
  return `<span class="${cls}" title="recent ${n0(v.recent_pace)}/day vs ${D.longLabel} ${n0(v.long_pace)}/day">` +
    `${arrow} ${d > 0 ? "+" : ""}${Math.round(d * 100)}%</span>`;
};
// "Name, Field, Country, X Region: 2026 ..." -> "Name, Field, Country" (region has its own column/tab).
const short = v => v.title.split(":")[0].replace(new RegExp(",\\s*" + v.region.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&") + "\\s+Region$"), "");
const median = k => { const a = V.map(v => v[k]).filter(x => x != null).sort((x, y) => x - y);
  return !a.length ? null : a.length % 2 ? a[(a.length - 1) / 2] : (a[a.length / 2 - 1] + a[a.length / 2]) / 2; };


const tile = (k, v, s = "") => `<div class="card"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${s}</div></div>`;

function summary() {
  const f = V.find(v => v.id === focus), p = pace(f);
  const paceRank = V.filter(v => pace(v) != null && pace(v) > p).length + 1;
  const lead = f.rank === 1 && V.length > 1 ? tile("Lead over #2", sgn(f.likes - V[1].likes),
    `#2 pace ${n0(pace(V[1]))}/day vs yours ${n0(p)}/day`) : "";
  document.getElementById("summary").innerHTML =
    `<h2><a href="https://www.youtube.com/watch?v=${f.id}" target="_blank">${esc(f.title)}</a></h2><div class="grid">` +
    tile("Likes rank", `#${f.rank} of ${V.length}`, `${n0(f.likes)} likes · median ${n0(median("likes"))}`) +
    tile("Likes/day", n0(p), `pace rank #${paceRank} · ` +
      (D.hasRecent ? `last ${D.gapHours} h` + (D.gapHours < win * 24 - 0.5 ? ` (of ${win}-day window)` : "") : "avg since launch") +
      (f.likes_d != null ? ` (${sgn(f.likes_d)})` : "")) +
    tile("Momentum", trendHtml(f), f.trend == null ? `needs snapshots spanning ${D.paceWindow} h`
      : `recent ${n0(f.recent_pace)}/day vs ${D.longLabel} ${n0(f.long_pace)}/day`) +
    lead +
    tile("vs last year's top", pct(f.likes / B), `${D.daysLeft.toFixed(1)} days left`) +
    tile("Likes per view", pct(f.lpv), `median ${pct(median("lpv"))} · ${n0(f.views)} views`) +
    `</div>`;
}

// Show a region's table in place of the leaderboard (null = back to the full leaderboard).
// If the focus video is in another region, move focus to that region's leader so the panels match.
function showRegion(r) {
  view = r;
  if (r && V.find(v => v.id === focus).region !== r) focus = V.find(v => v.region === r).id;
  render();
  const w = document.getElementById("tablewrap"); if (w) w.scrollTop = 0;  // table scrolls on its own; start at top
}

function tabs() {
  const el = document.getElementById("tabs");
  el.innerHTML = [[null, "Leaderboard"], ...REGIONS.map(r => [r, r])].map(([r, l]) =>
    `<button data-r="${r == null ? "" : esc(r)}"${r === view ? ' class="on"' : ""}>${esc(l)}</button>`).join("");
  el.querySelectorAll("button").forEach(b => b.onclick = () => showRegion(b.dataset.r || null));
  // The "Leaderboard" tab is the way back from a region view.
  document.getElementById("tableTitle").innerHTML = view
    ? `${esc(view)} <span class="muted" style="font-size:.9rem">${V.filter(v => v.region === view).length} entries</span>`
    : "Leaderboard";
  winPick();
}

// Pace-window picker: likes/day, Δ, projections, trend and ranges all use the chosen N-day window.
function winPick() {
  const el = document.getElementById("winPick");
  if (!el) return;
  el.innerHTML = `<span class="muted">Pace window</span>` + WINDOWS.map(w =>
    `<button data-w="${w}"${w === win ? ' class="on"' : ""} title="Likes/day over the last ${w} day${w === "1" ? "" : "s"}">${w}d</button>`).join("");
  el.querySelectorAll("button").forEach(b => b.onclick = () => { if (b.dataset.w !== win) { useWindow(b.dataset.w); render(); } });
}

function bindRows(el) {
  el.querySelectorAll("tr[data-id]").forEach(tr => tr.onclick = e => {
    if (e.target.tagName !== "A") { focus = tr.dataset.id; render();
      const s = document.querySelector?.(".side"); if (s) s.scrollTop = 0; } });  // show the new detail from the top
}

const COLS = [
  ["rank", "#"], ["title", "Video"], ["region", "Region"], ["reg_rank", "Region #"], ["likes", "Likes"], ["likes_d", "Pace"],
  ["pace", "Likes/day"], ["trend", "Trend"],
  ["bench", "% of last year's top"], ["lpv", "Likes/view"], ["views", "Views"],
];
const val = (v, k) => k === "pace" ? pace(v) : k === "bench" ? v.likes / B : v[k];

function table() {
  // In a region view the Region column is redundant; Region # becomes the main rank.
  const cols = COLS.filter(([k]) => (k !== "likes_d" || D.hasRecent) && (k !== "trend" || D.hasTrend) && !(view && k === "region"));
  const asc = k => k === "rank" || k === "reg_rank";
  const rows = [...V].filter(v => !view || v.region === view)
    .sort((a, b) => sortKey === "region" ? a.region.localeCompare(b.region) || a.reg_rank - b.reg_rank
      : k_cmp(a, b, sortKey, asc(sortKey)));
  let h = `<tr>${cols.map(([k, l]) => `<th class="sort" data-k="${k}">${l}${k === sortKey ? (asc(k) ? " ▲" : " ▼") : ""}</th>`).join("")}</tr>`;
  for (const v of rows) {
    h += `<tr data-id="${v.id}"${v.id === focus ? ' class="focus"' : ""}>` + cols.map(([k]) => {
      if (k === "title") return `<td title="${esc(v.title)}">${esc(short(v))}</td>`;
      if (k === "region") return `<td style="text-align:left"><span class="tag" data-region="${esc(v.region)}" title="Open ${esc(v.region)} table">${esc(v.region)}</span></td>`;
      if (k === "trend") return `<td style="white-space:nowrap">${trendHtml(v)}</td>`;
      const x = val(v, k);
      const txt = k === "likes_d" ? sgn(x) : k === "bench" || k === "lpv" ? pct(x) : k === "reg_rank" ? `${x} / ${v.reg_size}` : n0(x);
      return `<td>${txt}</td>`;
    }).join("") + "</tr>";
  }
  const t = document.getElementById("all");
  t.innerHTML = h;
  t.querySelectorAll("th.sort").forEach(th => th.onclick = () => {
    if (th.dataset.k !== "title") { sortKey = th.dataset.k; table(); } });
  t.querySelectorAll(".tag[data-region]").forEach(tag => tag.onclick = e => {
    e.stopPropagation(); showRegion(tag.dataset.region); });
  bindRows(t);
}
function k_cmp(a, b, k, asc) {
  const x = val(a, k), y = val(b, k);
  if (x == null) return 1; if (y == null) return -1;
  return asc ? x - y : y - x;
}

function render() {
  // While a region table is open, follow the focus video if it moves to another region.
  const fr = V.find(v => v.id === focus).region;
  if (view && view !== fr) view = fr;
  summary(); tabs(); table();
  const h = "#v=" + encodeURIComponent(focus) + (view ? "&r=" + encodeURIComponent(view) : "") +
    (win !== D.defaultWindow ? "&w=" + win : "");
  if (location.hash !== h) history.replaceState(null, "", h);
}
window.addEventListener("hashchange", () => {
  const id = hashFocus(), r = hashView(), w = hashParams().get("w") ?? D.defaultWindow;
  if ((id && id !== focus) || r !== view || w !== win) { useWindow(w); focus = id ?? focus; view = r; render(); }
});
// Draggable divider: sets --split (left column width, % of the layout), remembered in localStorage.
function splitter() {
  const g = document.getElementById("gutter"), L = g && g.parentElement;
  if (!g || !g.style || !L) return;  // not in a real browser (e.g. tests)
  const KEY = "pv-split", DEF = 70, MIN = 30, MAX = 85;
  const set = p => { p = Math.min(MAX, Math.max(MIN, p)); L.style.setProperty("--split", p + "%");
    g.setAttribute("aria-valuenow", Math.round(p)); return p; };
  let cur = set(parseFloat((() => { try { return localStorage.getItem(KEY); } catch { return null; } })()) || DEF);
  const save = () => { try { localStorage.setItem(KEY, cur); } catch {} };
  g.onpointerdown = e => {
    e.preventDefault(); g.setPointerCapture(e.pointerId);
    g.classList.add("drag"); document.body.classList.add("dragging");
  };
  g.onpointermove = e => {
    if (!g.hasPointerCapture(e.pointerId)) return;
    const r = L.getBoundingClientRect();
    cur = set((e.clientX - r.left) / r.width * 100);
  };
  g.onpointerup = g.onpointercancel = e => {
    if (!g.hasPointerCapture(e.pointerId)) return;
    g.releasePointerCapture(e.pointerId);
    g.classList.remove("drag"); document.body.classList.remove("dragging"); save();
  };
  g.ondblclick = () => { cur = set(DEF); save(); };
  g.onkeydown = e => {
    const d = {ArrowLeft: -2, ArrowRight: 2}[e.key];
    if (d) { e.preventDefault(); cur = set(cur + d); save(); }
  };
}
splitter();
render();
"""
TEMPLATE = TEMPLATE.replace("__JS__", JS)


# TikTok page: one sortable table, styled like the main dashboard (Water.css dark).
TIKTOK_TEMPLATE = """<!doctype html><html><head><meta charset="utf-8">
<title>Popular Vote Tracker: TikTok</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/water.css@2/out/dark.min.css">
<style>
body{max-width:none;margin:0;padding:.8rem 1.5rem 1rem}
header h1{margin:0 0 .2rem;font-size:1.5rem}header p{margin:0 0 .6rem}
.nav a{margin-right:1rem}.nav a.on{color:var(--text-bright);font-weight:700;text-decoration:none}
.tablewrap{overflow:auto;border:1px solid #2c3a4a;border-radius:10px}
.tablewrap table{margin:0;table-layout:auto}
th,td{padding:.3rem .55rem;border-bottom:1px solid #2c3a4a;text-align:right;vertical-align:middle}
th{color:var(--text-muted);font-size:.85rem;position:sticky;top:0;background:var(--background-alt)}
th.sort{cursor:pointer;user-select:none}th.sort:hover{color:var(--text-bright)}
th:nth-child(2),td:nth-child(2),th:nth-child(3),td:nth-child(3){text-align:left}
td:nth-child(2){white-space:nowrap}
tr:hover td{background:#26364a}
.tag{display:inline-block;background:#26364a;border-radius:4px;padding:0 .35rem;font-size:.8rem;color:#9fc6ee}
.up{color:#4ade80}.down{color:#f87171}.muted{color:var(--text-muted)}
</style></head><body>
<header>__NAV__
<h1>Popular Vote tracker: TikTok</h1>
<p class="muted">__SUB__</p></header>
<div class="tablewrap"><table id="t"></table></div>
<script>
const D = __DATA__;
const esc = s => s.replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const n0 = x => x == null ? "—" : Math.round(x).toLocaleString();
const pct = x => x == null ? "—" : (x * 100).toFixed(1) + "%";
const sgn = x => x == null ? "—" : `<span class="${x > 0 ? "up" : x < 0 ? "down" : "muted"}">${x > 0 ? "+" : ""}${Math.round(x).toLocaleString()}</span>`;
const short = r => r.title.replace(new RegExp(",\\\\s*" + r.region.replace(/[.*+?^${}()|[\\]\\\\/]/g, "\\\\$&") + "\\\\s+Region$"), "");
const COLS = [["rank", "#"], ["title", "Video"], ["region", "Region"], ["likes", "TikTok likes"], ["likes_d", "Pace"],
  ["pace", "Likes/day"], ["lpv", "Likes/view"], ["views", "Views"], ["comments", "Comments"], ["shares", "Shares"]];
let sortKey = "likes";
function table() {
  const t = document.getElementById("t");
  if (!D) { t.innerHTML = "<tr><td>No TikTok data yet.</td></tr>"; return; }
  const cols = COLS.filter(([k]) => k !== "likes_d" || D.hasRecent);
  const asc = sortKey === "rank";
  const rows = [...D.rows].sort((a, b) => sortKey === "region" ? a.region.localeCompare(b.region) || a.rank - b.rank
    : a[sortKey] == null ? 1 : b[sortKey] == null ? -1 : asc ? a[sortKey] - b[sortKey] : b[sortKey] - a[sortKey]);
  let h = `<tr>${cols.map(([k, l]) => `<th class="sort" data-k="${k}">${l}${k === sortKey ? (asc ? " ▲" : " ▼") : ""}</th>`).join("")}</tr>`;
  for (const r of rows) h += "<tr>" + cols.map(([k]) => {
    if (k === "title") return `<td title="${esc(r.title)}"><a href="https://www.tiktok.com/@breakthroughprize/video/${r.id}" target="_blank">${esc(short(r))}</a></td>`;
    if (k === "region") return `<td><span class="tag">${esc(r.region)}</span></td>`;
    return `<td>${k === "likes_d" ? sgn(r[k]) : k === "lpv" ? pct(r[k]) : n0(r[k])}</td>`;
  }).join("") + "</tr>";
  t.innerHTML = h;
  t.querySelectorAll("th.sort").forEach(th => th.onclick = () => {
    if (th.dataset.k !== "title") { sortKey = th.dataset.k; table(); } });
}
table();
</script></body></html>"""


# index.html: all four platforms side by side. Each platform cell links to that platform's page.
COMBINED_TEMPLATE = """<!doctype html><html><head><meta charset="utf-8">
<title>Popular Vote Tracker: all platforms</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/water.css@2/out/dark.min.css">
<style>
body{max-width:none;margin:0;padding:.8rem 1.5rem 1rem}
header h1{margin:0 0 .2rem;font-size:1.5rem}header p{margin:0 0 .6rem}
.nav a{margin-right:1rem}.nav a.on{color:var(--text-bright);font-weight:700;text-decoration:none}
.tabs{display:flex;flex-wrap:wrap;gap:.3rem;margin:0 0 .6rem}
.tabs button{margin:0;padding:.3rem .7rem;font-size:.85rem}
.tabs button.on{background:#2f6db5;color:#fff}
.tablewrap{overflow:auto;border:1px solid #2c3a4a;border-radius:10px}
.tablewrap table{margin:0;table-layout:auto}
th,td{padding:.3rem .55rem;border-bottom:1px solid #2c3a4a;text-align:right;vertical-align:middle}
th{color:var(--text-muted);font-size:.85rem;position:sticky;top:0;background:var(--background-alt)}
th.sort{cursor:pointer;user-select:none}th.sort:hover{color:var(--text-bright)}
th:nth-child(2),td:nth-child(2),th:nth-child(3),td:nth-child(3){text-align:left}
td:nth-child(2){white-space:nowrap}
td.total{font-weight:700;color:var(--text-bright)}
tr:hover td{background:#26364a}
.tag{display:inline-block;background:#26364a;border-radius:4px;padding:0 .35rem;font-size:.8rem;color:#9fc6ee}
.muted{color:var(--text-muted)}
</style></head><body>
<header>__NAV__
<h1>Popular Vote tracker: all platforms</h1>
<p class="muted">__SUB__</p></header>
<div class="tabs" id="tabs"></div>
<div class="tablewrap"><table id="t"></table></div>
<script>
const D = __DATA__;
const esc = s => s.replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const n0 = x => x == null ? "—" : Math.round(x).toLocaleString();
const pct = x => x == null ? "—" : (x * 100).toFixed(1) + "%";
const short = r => r.title.replace(/,\\s*[^,]+\\s+Region$/, "");
const PAGE = {youtube: "youtube.html", tiktok: "tiktok.html", facebook: "facebook.html", instagram: "instagram.html"};
if (/[#&]v=/.test(location.hash)) location.replace("youtube.html" + location.hash);  // old index.html#v= links
const COLS = [["rank", "#"], ["title", "Video"], ["region", "Region"], ["youtube", "YouTube"], ["tiktok", "TikTok"],
  ["facebook", "Facebook"], ["instagram", "Instagram"], ["total", "Total likes"], ["score", "YouTube + Facebook"],
  ["bench", "% of last year's top"], ["platforms", "Platforms"]];
const REGIONS = [...new Set(D.rows.map(r => r.region))].sort();
let sortKey = "total", region = decodeURIComponent((location.hash.match(/r=([^&]*)/) || [])[1] || "");
if (!REGIONS.includes(region)) region = "";
function tabs() {
  const el = document.getElementById("tabs");
  el.innerHTML = ["", ...REGIONS].map(g => `<button data-r="${esc(g)}" class="${g === region ? "on" : ""}">${g ? esc(g) : "All entries"}</button>`).join("");
  el.querySelectorAll("button").forEach(b => b.onclick = () => {
    region = b.dataset.r; history.replaceState(null, "", region ? "#r=" + encodeURIComponent(region) : location.pathname);
    tabs(); table(); });
}
function table() {
  const t = document.getElementById("t"), asc = sortKey === "rank";
  const rows = D.rows.filter(r => !region || r.region === region).sort((a, b) =>
    sortKey === "region" ? a.region.localeCompare(b.region) || a.rank - b.rank
    : a[sortKey] == null ? 1 : b[sortKey] == null ? -1 : asc ? a[sortKey] - b[sortKey] : b[sortKey] - a[sortKey]);
  let h = `<tr>${COLS.map(([k, l]) => `<th class="sort" data-k="${k}">${l}${k === sortKey ? (asc ? " ▲" : " ▼") : ""}</th>`).join("")}</tr>`;
  for (const r of rows) h += "<tr>" + COLS.map(([k]) => {
    if (k === "title") return `<td title="${esc(r.title)}">${esc(short(r))}</td>`;
    if (k === "region") return `<td><span class="tag">${esc(r.region)}</span></td>`;
    if (k === "youtube") return `<td><a href="youtube.html#v=${r.id}">${n0(r.youtube)}</a></td>`;
    if (PAGE[k]) return `<td>${r[k] == null ? '<span class="muted">—</span>' : `<a href="${PAGE[k]}">${n0(r[k])}</a>`}</td>`;
    if (k === "total") return `<td class="total">${n0(r.total)}</td>`;
    if (k === "bench") return `<td>${pct(r.bench)}</td>`;
    if (k === "platforms") return `<td class="muted">${r.platforms}/4</td>`;
    return `<td>${n0(r[k])}</td>`;
  }).join("") + "</tr>";
  t.innerHTML = h;
  t.querySelectorAll("th.sort").forEach(th => th.onclick = () => {
    if (th.dataset.k !== "title") { sortKey = th.dataset.k; table(); } });
}
tabs(); table();
</script></body></html>"""


# Facebook / Instagram pages: same look as the TikTok page, numbers from manual/<platform>.csv.
MANUAL_TEMPLATE = """<!doctype html><html><head><meta charset="utf-8">
<title>Popular Vote Tracker: __NAME__</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/water.css@2/out/dark.min.css">
<style>
body{max-width:none;margin:0;padding:.8rem 1.5rem 1rem}
header h1{margin:0 0 .2rem;font-size:1.5rem}header p{margin:0 0 .6rem}
.nav a{margin-right:1rem}.nav a.on{color:var(--text-bright);font-weight:700;text-decoration:none}
.tablewrap{overflow:auto;border:1px solid #2c3a4a;border-radius:10px}
.tablewrap table{margin:0;table-layout:auto}
th,td{padding:.3rem .55rem;border-bottom:1px solid #2c3a4a;text-align:right;vertical-align:middle}
th{color:var(--text-muted);font-size:.85rem;position:sticky;top:0;background:var(--background-alt)}
th.sort{cursor:pointer;user-select:none}th.sort:hover{color:var(--text-bright)}
th:nth-child(2),td:nth-child(2),th:nth-child(3),td:nth-child(3){text-align:left}
td:nth-child(2){white-space:nowrap}
tr:hover td{background:#26364a}
.tag{display:inline-block;background:#26364a;border-radius:4px;padding:0 .35rem;font-size:.8rem;color:#9fc6ee}
.muted{color:var(--text-muted)}
</style></head><body>
<header>__NAV__
<h1>Popular Vote tracker: __NAME__</h1>
<p class="muted">__SUB__</p></header>
<div class="tablewrap"><table id="t"></table></div>
<script>
const D = __DATA__;
const esc = s => s.replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const n0 = x => x == null ? "—" : Math.round(x).toLocaleString();
const short = r => r.title.replace(/,\\s*[^,]+\\s+Region$/, "");
const COLS = [["rank", "#"], ["title", "Video"], ["region", "Region"], ["likes", D.metric],
  ["updated", "Updated"]];
let sortKey = "rank";
function table() {
  const t = document.getElementById("t");
  const asc = sortKey === "rank";
  const rows = [...D.rows].sort((a, b) => sortKey === "region" ? a.region.localeCompare(b.region) || a.rank - b.rank
    : sortKey === "updated" ? b.updated.localeCompare(a.updated) || a.rank - b.rank
    : a[sortKey] == null ? 1 : b[sortKey] == null ? -1 : asc ? a[sortKey] - b[sortKey] : b[sortKey] - a[sortKey]);
  let h = `<tr>${COLS.map(([k, l]) => `<th class="sort" data-k="${k}">${l}${k === sortKey ? (asc ? " ▲" : " ▼") : ""}</th>`).join("")}</tr>`;
  for (const r of rows) h += "<tr>" + COLS.map(([k]) => {
    if (k === "title") return `<td title="${esc(r.title)}">${/^https?:\\/\\//.test(r.url)
      ? `<a href="${esc(r.url)}" target="_blank">${esc(short(r))}</a>` : esc(short(r))}</td>`;
    if (k === "region") return `<td><span class="tag">${esc(r.region)}</span></td>`;
    if (k === "updated") return `<td class="muted">${esc(r.updated) || "—"}</td>`;
    if (k === "rank") return `<td>${r.likes == null ? "—" : r.rank}</td>`;
    return `<td>${n0(r[k])}</td>`;
  }).join("") + "</tr>";
  t.innerHTML = h;
  t.querySelectorAll("th.sort").forEach(th => th.onclick = () => {
    if (th.dataset.k !== "title") { sortKey = th.dataset.k; table(); } });
}
table();
</script></body></html>"""


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dashboard-only", action="store_true")
    ap.add_argument("--focus", metavar="VIDEO_ID", help="video preselected on the dashboard")
    ap.add_argument("--benchmark", type=int, default=BENCHMARK, metavar="LIKES",
                    help=f"likes target shown as '%% of ...' (default {BENCHMARK:,}: last year's top score)")
    args = ap.parse_args()
    if args.benchmark <= 0:
        ap.error("--benchmark must be a positive number of likes")
    if not args.dashboard_only:
        take_snapshot()
    build_dashboard(load_snapshots(), args.focus, args.benchmark)

