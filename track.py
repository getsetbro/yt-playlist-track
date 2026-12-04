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
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

PLAYLIST_ID = "PLXH3Ganl_qaQ"
API = "https://www.googleapis.com/youtube/v3"
ROOT = Path(__file__).resolve().parent
SNAP_DIR = ROOT / "snapshots"
DASHBOARD = ROOT / "index.html"  # GitHub Pages home page: the likes-race dashboard, all four platforms added up
YOUTUBE_PAGE = ROOT / "youtube.html"
PLATFORMS = ("youtube", "tiktok", "facebook", "instagram")
PLATFORM_NAMES = {"youtube": "YouTube", "tiktok": "TikTok", "facebook": "Facebook", "instagram": "Instagram"}
METRICS = ("views", "likes", "comments")
TIKTOK_URL = "https://www.tiktok.com/@breakthroughprize"
TIKTOK_PLAYLIST_ID = "7711754959685520148"  # "2026 Breakthrough Junior" playlist: all 30 entries
TIKTOK_PLAYLIST_URL = f"{TIKTOK_URL}/playlist/2026%20Breakthrough%20Junior-{TIKTOK_PLAYLIST_ID}"
TIKTOK_PAGE = ROOT / "tiktok.html"
TIKTOK_SCAN = 100  # newest TikTok posts to check each run
# Facebook and Instagram need a login to read, so their numbers come from hand-edited CSVs.
MANUAL_DIR = ROOT / "manual"
MANUAL_COLS = ("youtube_id", "entry", "likes", "post_url", "updated")
MANUAL = {
    "facebook": {"name": "Facebook", "account": "Breakthrough Prize on Facebook",
                 "url": "https://www.facebook.com/BreakthroughPrize", "metric": "Facebook reactions"},
    "instagram": {"name": "Instagram", "account": "@breakthrough on Instagram",
                  "url": "https://www.instagram.com/breakthrough", "metric": "Instagram likes"},
}
NAV = (("all", "index.html", "All platforms"), ("youtube", "youtube.html", "YouTube"), ("tiktok", "tiktok.html", "TikTok"),
       ("facebook", "facebook.html", "Facebook"), ("instagram", "instagram.html", "Instagram"))

# 2026 Popular Vote: ranked on likes (YouTube likes + Facebook reactions).
VOTE_START = datetime(2026, 11, 24, tzinfo=timezone.utc)
VOTE_END = datetime(2026, 12, 10, tzinfo=timezone.utc)  # end of Dec 9 (UTC assumed)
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
    if importlib.util.find_spec("yt_dlp"):  # pip-installed module (checked without importing it)
        return [sys.executable, "-m", "yt_dlp"]
    return None


def fetch_tiktok_playlist():
    """The contest's TikTok playlist ("mix") via TikTok's public web API - lists all 30 entries, no login.
    Unofficial and undocumented, so it may change; returns {} on any failure. Big counts come rounded (19.0K)."""
    posts, cursor = {}, 0
    ua = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/124 Safari/537.36"}
    try:
        for _ in range(10):  # 30 entries = 2 pages; cap in case hasMore never clears
            url = f"https://www.tiktok.com/api/mix/item_list/?aid=1988&mixId={TIKTOK_PLAYLIST_ID}&count=30&cursor={cursor}"
            with urllib.request.urlopen(urllib.request.Request(url, headers=ua), timeout=30) as r:
                d = json.load(r)
            for it in d.get("itemList") or []:
                s = it.get("stats") or {}
                posts[it["id"]] = {"desc": it.get("desc") or "", "posted": it.get("createTime"),
                                   "likes": s.get("diggCount"), "views": s.get("playCount"),
                                   "comments": s.get("commentCount"), "shares": s.get("shareCount")}
            if not d.get("hasMore"):
                break
            cursor = int(d["cursor"])
    except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
        print(f"TikTok playlist: couldn't read ({e})")
        return {}
    print(f"TikTok playlist: {len(posts)} posts")
    return posts


def fetch_tiktok():
    """Public stats of the contest's TikTok posts: the contest playlist first, then (via yt-dlp) the
    profile feed and any links in manual/tiktok.csv for anything the playlist missed. Returns {} if unavailable."""
    posts = fetch_tiktok_playlist()
    cmd = ytdlp_cmd()
    if not cmd:
        if not posts:
            print("TikTok skipped: playlist unreadable and yt-dlp not installed (pip install yt-dlp).")
        return posts
    if len(posts) >= 30:  # every entry found; skip the slow profile scan
        return posts
    since = int(VOTE_START.timestamp()) - 7 * 86400
    try:
        out = subprocess.run(cmd + ["--skip-download", "-j", "--ignore-errors", "--no-warnings",
                                    "--playlist-end", str(TIKTOK_SCAN), "--match-filters", f"timestamp>={since}",
                                    TIKTOK_URL], capture_output=True, text=True, timeout=900).stdout
    except (subprocess.TimeoutExpired, OSError) as e:
        print(f"TikTok profile scan skipped: {e}")
        return posts
    for line in out.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        posts.setdefault(d["id"], {
            "desc": d.get("description") or d.get("title") or "",
            "posted": d.get("timestamp"),
            "likes": d.get("like_count"), "views": d.get("view_count"),
            "comments": d.get("comment_count"), "shares": d.get("repost_count"),
        })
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


def fetch_instagram():
    """Likes of the reels linked in manual/instagram.csv (post_url), read one by one with yt-dlp.
    Instagram's profile grid needs a login, but single public reels don't. Returns {youtube_id: stats}."""
    cmd, path = ytdlp_cmd(), MANUAL_DIR / "instagram.csv"
    if not cmd or not path.exists():
        return {}
    with path.open(newline="") as f:
        links = [r for r in csv.DictReader(f)
                 if r.get("youtube_id") and re.search(r"instagram\.com/(?:[^/]+/)?(?:reel|p)/[\w-]+", r.get("post_url") or "")]
    posts = {}
    for r in links:
        try:
            line = subprocess.run(cmd + ["--skip-download", "-j", "--no-warnings", r["post_url"].strip()],
                                  capture_output=True, text=True, timeout=120).stdout
            d = json.loads(line.splitlines()[0])
        except (subprocess.TimeoutExpired, OSError, ValueError, IndexError):
            print(f"Instagram: couldn't read {r['post_url']}")
            continue
        if d.get("like_count") is not None:
            posts[r["youtube_id"]] = {"code": d.get("id"), "likes": d["like_count"],
                                      "comments": d.get("comment_count"), "posted": d.get("timestamp")}
    print(f"Instagram: {len(posts)} of {len(links)} linked reels read" if links else "Instagram: no reel links yet")
    return posts


def parse_count(s):
    """'6.4K' -> 6400, '1.2M' -> 1200000, '592' -> 592 (Facebook shows rounded counts)."""
    m = re.fullmatch(r"([\d.,]+)\s*([KM]?)", s.strip(), re.I)
    if not m:
        return None
    return round(float(m.group(1).replace(",", "")) * {"": 1, "K": 1_000, "M": 1_000_000}[m.group(2).upper()])


def fb_exact_stats(pages_dir, video_id):
    """Exact (reactions, plays) from the reel page yt-dlp saved (--write-pages): the reel's own
    {"id":"<video_id>","title":{...} ... "reaction_count":{"count":N} ... "play_count":N} block.
    Present even when the title hides small counts. (None, None) if the page format changes."""
    vid = re.escape(str(video_id))
    react = re.compile(r'"id":"' + vid + r'","title":\{.{0,1500}?"reaction_count":\{"count":(\d+)', re.S)
    plays = re.compile(r'"associated_video":\{[^{}]*"id":"' + vid + r'"\}.{0,400}?"play_count":(\d+)', re.S)
    r = p = None
    for f in Path(pages_dir).glob("*.dump"):
        s = f.read_text(errors="ignore")
        r = r if r is not None else (int(m.group(1)) if (m := react.search(s)) else None)
        p = p if p is not None else (int(m.group(1)) if (m := plays.search(s)) else None)
    return r, p


def fetch_facebook():
    """Reactions of the reels linked in manual/facebook.csv, read one by one with yt-dlp.
    Exact counts come from the saved reel page; if that format changes, falls back to the reel title
    ('2.6K views · 119 reactions | ...'), which is rounded and leaves small counts out."""
    cmd, path = ytdlp_cmd(), MANUAL_DIR / "facebook.csv"
    if not cmd or not path.exists():
        return {}
    with path.open(newline="") as f:
        links = [r for r in csv.DictReader(f)
                 if r.get("youtube_id") and re.search(r"facebook\.com/(?:reel|watch|[^/]+/videos)/?", r.get("post_url") or "")]
    posts = {}
    for r in links:
        with tempfile.TemporaryDirectory() as tmp:
            try:
                line = subprocess.run(cmd + ["--skip-download", "-j", "--no-warnings", "--write-pages",
                                             r["post_url"].strip()], capture_output=True, text=True,
                                      timeout=120, cwd=tmp).stdout
                d = json.loads(line.splitlines()[0])
            except (subprocess.TimeoutExpired, OSError, ValueError, IndexError):
                print(f"Facebook: couldn't read {r['post_url']}")
                continue
            exact, plays = fb_exact_stats(tmp, d.get("id"))
        head = (d.get("title") or "").split(" | ")[0]
        m = re.search(r"([\d.,]+\s*[KM]?)\s+reactions?\b", head, re.I)
        v = re.search(r"([\d.,]+\s*[KM]?)\s+views?\b", head, re.I)
        likes = exact if exact is not None else (parse_count(m.group(1)) if m else None)
        if likes is not None:
            posts[r["youtube_id"]] = {"code": d.get("id"), "likes": likes,
                                      "views": plays if plays is not None else (parse_count(v.group(1)) if v else None),
                                      "posted": d.get("timestamp")}
    print(f"Facebook: reactions for {len(posts)} of {len(links)} linked reels" if links else "Facebook: no reel links yet")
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
    instagram = fetch_instagram()
    if instagram:
        snap["instagram"] = instagram
    facebook = fetch_facebook()
    if facebook:
        snap["facebook"] = facebook
    SNAP_DIR.mkdir(exist_ok=True)
    path = SNAP_DIR / f"{now.strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(snap, indent=2))
    print(f"Saved {len(snap['videos'])} videos -> {path.relative_to(ROOT)}")


def load_snapshots():
    return [json.loads(p.read_text()) for p in sorted(SNAP_DIR.glob("*.json"))]


def days_between(a, b):
    return max((b - a).total_seconds() / 86400, 0)


def ts_html(iso):
    """A UTC timestamp for the pages; local-time.js rewrites it in the viewer's time zone."""
    return f'<time datetime="{html.escape(iso)}">{html.escape(iso)}</time>'


def platform_sub(url, label, ts):
    """Platform page subheader: source link · last update (shown in the viewer's local time)."""
    return (f'<a href="{html.escape(url)}">{html.escape(label)}</a>'
            + (f" · Last updated {ts_html(ts)}" if ts else " · not read yet"))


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


def views_by_platform(snap):
    """{platform: {youtube_id: views}} for TikTok and Facebook from one snapshot (Instagram doesn't expose views)."""
    yt_keys = {entry_key(v["title"]): vid for vid, v in snap["videos"].items() if parse_region(v["title"])}
    tt = {}
    for t in (snap.get("tiktok") or {}).values():
        vid = t.get("yt_id") or yt_keys.get(entry_key(t.get("desc") or ""))
        if vid and t.get("views") is not None:
            tt[vid] = t["views"]
    fb = {vid: p["views"] for vid, p in (snap.get("facebook") or {}).items() if p.get("views") is not None}
    return {"tiktok": tt, "facebook": fb}


def window_metrics(snaps, days):
    """All per-video figures (pace, Δ, trend, ranks) for an N-day pace window."""
    latest = snaps[-1]
    now = parse_ts(latest["timestamp"])
    # Recent pace only from a baseline a full N days old where every platform had already been read;
    # a shorter or partial span (e.g. a platform added later) understates pace, so until then
    # likes/day is the average since voting opened.
    full = [s for s in snaps[:-1] if s.get("_complete", True)] + [latest]
    prev = pick_baseline(full, days * 24, fallback=False)
    long_base = pick_baseline(full, days * 48, fallback=False)  # 2N days for momentum
    gap_days = days_between(parse_ts(prev["timestamp"]), now) if prev else 0
    coverage_hours = days_between(parse_ts(full[0]["timestamp"]), now) * 24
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
            "lpv": v["youtube"] / v["views"] if v.get("youtube") is not None and v["views"] else None,
            **{k: v.get(k) for k in PLATFORMS},
        })

    pviews = views_by_platform(latest)
    for v in videos:  # per-platform views + likes/view (YouTube's are "views" / "lpv")
        for k, n in pviews.items():
            x = n.get(v["id"])
            v[f"{k}_views"] = x
            v[f"{k}_lpv"] = v[k] / x if v.get(k) is not None and x else None
    videos.sort(key=lambda r: -(r["likes"] or 0))
    rank_group(videos, "")
    for reg in {r["region"] for r in videos}:
        rank_group([r for r in videos if r["region"] == reg], "reg_")
    long_h = days_between(parse_ts(long_base["timestamp"]), now) * 24 if long_base else None
    return {"videos": videos, "hasRecent": gap_days > 0, "gapHours": round(gap_days * 24, 1),
            "coverageHours": round(coverage_hours, 1),
            "longLabel": f"last {long_h:.0f} h" if long_h else "avg since launch",
            "hasTrend": any(r["trend"] is not None for r in videos)}, skipped


def combined_snaps(snaps, latest_likes):
    """Snapshots rewritten so each video's 'likes' is its total across all four platforms.
    A platform missing from a snapshot (couldn't be read) keeps its last known count, so pace isn't skewed.
    latest_likes = {platform: {youtube_id: likes}} from the page builders; it fills in the newest snapshot
    (including hand-entered CSV numbers). Per-platform likes stay on each video as 'youtube', 'tiktok', ..."""
    out, last, first, per_snap = [], {k: {} for k in PLATFORMS}, {k: {} for k in PLATFORMS}, []
    for i, s in enumerate(snaps):
        cur = {"youtube": {vid: v["likes"] for vid, v in s["videos"].items()}}
        yt_keys = {entry_key(v["title"]): vid for vid, v in s["videos"].items() if parse_region(v["title"])}
        cur["tiktok"] = {}
        for t in (s.get("tiktok") or {}).values():
            vid = t.get("yt_id") or yt_keys.get(entry_key(t.get("desc") or ""))
            if vid and t.get("likes") is not None:
                cur["tiktok"][vid] = t["likes"]
        for k in ("facebook", "instagram"):
            cur[k] = {vid: p["likes"] for vid, p in (s.get(k) or {}).items() if p.get("likes") is not None}
        if i == len(snaps) - 1:
            for k, d in latest_likes.items():
                cur[k] = {**cur.get(k, {}), **d}
        for k in PLATFORMS:
            for vid, x in cur[k].items():
                if x is not None:
                    first[k].setdefault(vid, x)
        per_snap.append(cur)
    # Before a platform was first read for an entry, assume its first known count (not 0), so a platform
    # joining the tracker late doesn't show up as a sudden burst of likes/day.
    for s, cur in zip(snaps, per_snap):
        for k in PLATFORMS:
            last[k].update({vid: x for vid, x in cur[k].items() if x is not None})
        videos = {}
        for vid, v in s["videos"].items():
            per = {k: last[k].get(vid, first[k].get(vid)) for k in PLATFORMS}
            videos[vid] = {**v, **per, "likes": sum(x or 0 for x in per.values())}
        out.append({**s, "videos": videos, "_complete": all(last[k] for k in PLATFORMS)})
    return out


def post_urls(snaps):
    """{youtube_id: {platform: link to that entry's post}} for the dashboard's per-platform numbers.
    YouTube from the video id; TikTok/Facebook/Instagram from post_url in manual/<platform>.csv."""
    urls = {vid: {"youtube": f"https://www.youtube.com/watch?v={vid}"}
            for vid, v in snaps[-1]["videos"].items() if parse_region(v["title"])}
    for key in ("tiktok", *MANUAL):
        path = MANUAL_DIR / f"{key}.csv"
        if not path.exists():
            continue
        with path.open(newline="") as f:
            for r in csv.DictReader(f):
                u = (r.get("post_url") or "").strip()
                if r.get("youtube_id") in urls and re.match(r"https?://", u):
                    urls[r["youtube_id"]][key] = u
    return urls


def build_dashboard(snaps, focus=None):
    """index.html: the likes-race dashboard, ranked on total likes across YouTube, TikTok, Facebook and Instagram.
    Also builds the four single-platform pages, whose numbers it adds up."""
    if not snaps:
        sys.exit("No snapshots yet - run without --dashboard-only first.")
    likes = {"youtube": build_youtube(snaps), "tiktok": build_tiktok(snaps)}
    for key in MANUAL:
        likes[key] = build_manual(snaps, key)
    snaps = combined_snaps(snaps, likes)
    latest = snaps[-1]
    now = parse_ts(latest["timestamp"])
    left = days_between(now, VOTE_END)
    windows = {}
    for d in PACE_WINDOWS_DAYS:
        windows[str(d)], _ = window_metrics(snaps, d)
    videos = windows[str(DEFAULT_WINDOW_DAYS)]["videos"]

    if focus and not any(r["id"] == focus for r in videos):
        print(f"Warning: --focus {focus} not an entry in the playlist; defaulting to likes leader.")
        focus = None
    data = {"windows": windows, "defaultWindow": str(DEFAULT_WINDOW_DAYS),
            "focus": focus or videos[0]["id"], "urls": post_urls(snaps),
            "daysLeft": left, "trendBand": TREND_BAND, "minSpan": MIN_SPAN_HOURS}
    sub = (f'<a href="https://www.youtube.com/playlist?list={PLAYLIST_ID}">2026 Popular Vote</a>'
           f' · likes added up across all four platforms · snapshot {ts_html(latest["timestamp"])}'
           f' · <b>{left:.1f} days left</b>')
    page = TEMPLATE.replace("__NAV__", nav("all")).replace("__SUB__", sub).replace(
        "__DATA__", json.dumps(data).replace("</", "<\\/"))
    DASHBOARD.write_text(page)
    print(f"Dashboard -> {DASHBOARD}")


def build_youtube(snaps):
    """youtube.html: one sortable table of YouTube stats, like the other platform pages."""
    latest, now = snaps[-1], parse_ts(snaps[-1]["timestamp"])
    prev = pick_baseline(snaps, DEFAULT_WINDOW_DAYS * 24, fallback=False)  # full day, else average since posted
    gap = days_between(parse_ts(prev["timestamp"]), now) if prev else 0
    rows = []
    for vid, v in latest["videos"].items():
        region = parse_region(v["title"])
        if not region:
            continue
        old = (prev["videos"].get(vid) or {}).get("likes") if prev else None
        d = v["likes"] - old if gap > 0 and v["likes"] is not None and old is not None else None
        start = max(VOTE_START, parse_ts(v["published"])) if v.get("published") else VOTE_START
        elapsed = days_between(start, now)
        rows.append({"id": vid, "title": v["title"].split(":")[0], "region": region,
                     "likes": v["likes"], "views": v["views"], "comments": v.get("comments"), "likes_d": d,
                     "pace": d / gap if d is not None else
                     (v["likes"] / elapsed if v["likes"] is not None and elapsed > 0 else None),
                     "lpv": v["likes"] / v["views"] if v["likes"] is not None and v["views"] else None})
    rows.sort(key=lambda r: -(r["likes"] or 0))
    for i, r in enumerate(rows):
        r["rank"] = i + 1
    sub = platform_sub(f"https://www.youtube.com/playlist?list={PLAYLIST_ID}", "2026 Popular Vote playlist on YouTube",
                       latest["timestamp"])
    YOUTUBE_PAGE.write_text(YOUTUBE_TEMPLATE.replace("__NAV__", nav("youtube")).replace("__SUB__", sub).replace(
        "__DATA__", json.dumps({"rows": rows, "hasRecent": gap > 0}).replace("</", "<\\/")))
    print(f"YouTube page -> {YOUTUBE_PAGE}")
    return {r["id"]: r["likes"] for r in rows if r["likes"] is not None}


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
    prev = pick_baseline(tsnaps, DEFAULT_WINDOW_DAYS * 24, fallback=False)  # full day, else average since posted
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
    found = {r["yt_id"]: r["id"] for r in rows if r["yt_id"]}
    write_tiktok_links(by_id, found)
    sub = platform_sub(TIKTOK_PLAYLIST_URL, "2026 Breakthrough Junior playlist on TikTok", latest["timestamp"])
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
    # Numbers read automatically (Instagram reels via yt-dlp) win over hand-entered ones.
    auto_snap = next((s for s in reversed(snaps) if s.get(key)), None)
    auto = auto_snap[key] if auto_snap else {}
    rows = []
    for vid, v in yt.items():
        r = rows_in.get(vid, {})
        a = auto.get(vid)
        likes = a["likes"] if a else int_or_none(r.get("likes"))
        rows.append({"id": vid, "title": v["title"].split(":")[0], "region": parse_region(v["title"]),
                     "likes": likes, "url": (r.get("post_url") or "").strip(),
                     "updated": auto_snap["timestamp"] if a
                     else (r.get("updated") or "").strip()})
    rows.sort(key=lambda r: (r["likes"] is None, -(r["likes"] or 0), r["title"]))
    for i, r in enumerate(rows):
        r["rank"] = i + 1
    filled = sum(r["likes"] is not None for r in rows)
    sub = platform_sub(p["url"], p["account"], auto_snap["timestamp"] if auto_snap else None)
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


TEMPLATE = """<!doctype html><html><head><meta charset="utf-8">
<title>Popular Vote Tracker</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/water.css@2/out/dark.min.css">
<link rel="stylesheet" href="styles.css">
<script src="local-time.js"></script>
</head><body class="dash">
<header>
<h1>Popular Vote tracker: all platforms</h1></header>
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
<footer class="split">__NAV__<p class="muted info">__SUB__</p></footer>
<script>
__JS__
</script></body></html>"""


JS = r"""
const D = __DATA__;
const WINDOWS = Object.keys(D.windows);
// Pace window (days): every per-video figure is precomputed per window; useWindow() swaps the active set into V / D.
let V, win;
const useWindow = w => { win = D.windows[w] ? w : D.defaultWindow; const s = D.windows[win];
  V = s.videos; Object.assign(D, {hasRecent: s.hasRecent, gapHours: s.gapHours, longLabel: s.longLabel,
    hasTrend: s.hasTrend, coverageHours: s.coverageHours,
    paceWindow: Math.max(Number(win) * 24, D.minSpan)}); };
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
const parts = r => { const p = short(r).split(",").map(x => x.trim());
  return {name: p[0], field: p[1] || "", country: p.slice(2).join(", ")}; };
const TXT = new Set(["name", "field", "country", "region"]);



const tile = (k, v, s = "") => `<div class="card"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${s}</div></div>`;

function summary() {
  const f = V.find(v => v.id === focus), p = pace(f);
  const paceRank = V.filter(v => pace(v) != null && pace(v) > p).length + 1;
  const paces = V.map(pace).filter(x => x != null).sort((a, b) => a - b);
  document.getElementById("summary").innerHTML =
    `<h2><a href="https://www.youtube.com/watch?v=${f.id}" target="_blank">${esc(f.title)}</a></h2><div class="grid">` +
    tile("Likes rank", `#${f.rank} of ${V.length}`, `${n0(f.likes)} likes`) +
    tile("Likes/day", n0(p),
      (D.hasRecent ? `last ${D.gapHours} h` : "avg since voting opened") +
      (f.likes_d != null ? ` (${sgn(f.likes_d)})` : "")) +
    tile("Pace rank", p == null ? "—" : `#${paceRank} of ${paces.length}`, "by likes/day") +
    tile("Momentum", trendHtml(f), f.trend != null
      ? `recent ${n0(f.recent_pace)}/day vs ${D.longLabel} ${n0(f.long_pace)}/day`
      : !D.hasRecent || D.gapHours < D.minSpan
        ? `needs ${D.paceWindow} h of all-platform snapshots · ${D.coverageHours} h available`
        : "needs valid recent pace and positive longer-term pace") +
    tile("By platform", n0(f.likes), Object.entries(PLAT).map(([k, [name, href]]) =>
      `<a href="${href}">${name}</a> ${f[k] == null ? "—" : n0(f[k])}`).join("<br>")) +
    tile("YouTube likes per view", pct(f.lpv), `${n0(f.views)} views`) +
    tile("TikTok likes per view", pct(f.tiktok_lpv), `${n0(f.tiktok_views)} views`) +
    tile("Facebook reactions per view", pct(f.facebook_lpv),
      `${n0(f.facebook_views)} views` + (f.facebook_lpv == null ? " · reactions hidden" : "")) +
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
  ["rank", "#"], ["name", "Name"], ["field", "Field"], ["country", "Country"], ["region", "Region"], ["reg_rank", "Region #"], ["likes", "Total likes"], ["likes_d", "Pace"],
  ["pace", "Likes/day"], ["trend", "Trend"],
  ["youtube", "YouTube"], ["tiktok", "TikTok"], ["facebook", "Facebook"], ["instagram", "Instagram"],
];
const PLAT = {youtube: ["YouTube", "youtube.html"], tiktok: ["TikTok", "tiktok.html"],
  facebook: ["Facebook", "facebook.html"], instagram: ["Instagram", "instagram.html"]};
const val = (v, k) => k === "pace" ? pace(v) : v[k];

function table() {
  // In a region view the Region column is redundant; Region # becomes the main rank.
  const cols = COLS.filter(([k]) => (k !== "likes_d" || D.hasRecent) && (k !== "trend" || D.hasTrend) && !(view && k === "region"));
  const asc = k => k === "rank" || k === "reg_rank" || TXT.has(k);
  const rows = [...V].filter(v => !view || v.region === view)
    .sort((a, b) => sortKey === "region" ? a.region.localeCompare(b.region) || a.reg_rank - b.reg_rank
      : TXT.has(sortKey) ? parts(a)[sortKey].localeCompare(parts(b)[sortKey]) || a.rank - b.rank
      : k_cmp(a, b, sortKey, asc(sortKey)));
  let h = `<tr>${cols.map(([k, l]) => `<th class="sort${TXT.has(k) ? " l" : ""}" data-k="${k}">${l}${k === sortKey ? (asc(k) ? " ▲" : " ▼") : ""}</th>`).join("")}</tr>`;
  for (const v of rows) {
    h += `<tr data-id="${v.id}"${v.id === focus ? ' class="focus"' : ""}>` + cols.map(([k]) => {
      if (k === "name") return `<td class="l" title="${esc(v.title)}">${esc(parts(v).name)}</td>`;
      if (k === "field" || k === "country") return `<td class="l">${esc(parts(v)[k])}</td>`;
      if (k === "region") return `<td class="l"><span class="tag" data-region="${esc(v.region)}" title="Open ${esc(v.region)} table">${esc(v.region)}</span></td>`;
      if (k === "trend") return `<td style="white-space:nowrap">${trendHtml(v)}</td>`;
      const x = val(v, k);
      if (PLAT[k]) {  // number links to the entry's own post on that platform (platform page if no link yet)
        const u = (D.urls[v.id] || {})[k];
        return `<td>${x == null ? '<span class="muted">—</span>' : u
          ? `<a href="${esc(u)}" target="_blank" title="Open on ${PLAT[k][0]}">${n0(x)}</a>`
          : `<a href="${PLAT[k][1]}">${n0(x)}</a>`}</td>`;
      }
      const txt = k === "likes_d" ? sgn(x) : k === "lpv" ? pct(x) : k === "reg_rank" ? `${x} / ${v.reg_size}` : n0(x);
      return `<td${k === "likes" ? ' class="total"' : ""}>${txt}</td>`;
    }).join("") + "</tr>";
  }
  const t = document.getElementById("all");
  t.innerHTML = h;
  t.querySelectorAll("th.sort").forEach(th => th.onclick = () => {
    sortKey = th.dataset.k; table(); });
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
<link rel="stylesheet" href="styles.css">
<script src="local-time.js"></script>
</head><body class="list">
<header>
<h1>Popular Vote tracker: TikTok</h1>
<p class="muted">__SUB__</p></header>
<div class="tablewrap"><table id="t"></table></div>
<footer>__NAV__</footer>
<script>
const D = __DATA__;
const esc = s => s.replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const n0 = x => x == null ? "—" : Math.round(x).toLocaleString();
const pct = x => x == null ? "—" : (x * 100).toFixed(1) + "%";
const sgn = x => x == null ? "—" : `<span class="${x > 0 ? "up" : x < 0 ? "down" : "muted"}">${x > 0 ? "+" : ""}${Math.round(x).toLocaleString()}</span>`;
const short = r => r.title.replace(new RegExp(",\\\\s*" + r.region.replace(/[.*+?^${}()|[\\]\\\\/]/g, "\\\\$&") + "\\\\s+Region$"), "");
const parts = r => { const p = short(r).split(",").map(x => x.trim());
  return {name: p[0], field: p[1] || "", country: p.slice(2).join(", ")}; };
const TXT = new Set(["name", "field", "country", "region"]);
const COLS = [["rank", "#"], ["name", "Name"], ["field", "Field"], ["country", "Country"], ["region", "Region"], ["likes", "TikTok likes"], ["likes_d", "Pace"],
  ["pace", "Likes/day"], ["lpv", "Likes/view"], ["views", "Views"], ["shares", "Shares"]];
let sortKey = "likes";
function table() {
  const t = document.getElementById("t");
  if (!D) { t.innerHTML = "<tr><td>No TikTok data yet.</td></tr>"; return; }
  const cols = COLS.filter(([k]) => k !== "likes_d" || D.hasRecent);
  const asc = sortKey === "rank" || TXT.has(sortKey);
  const rows = [...D.rows].sort((a, b) => sortKey === "region" ? a.region.localeCompare(b.region) || a.rank - b.rank
    : TXT.has(sortKey) ? parts(a)[sortKey].localeCompare(parts(b)[sortKey]) || a.rank - b.rank
    : a[sortKey] == null ? 1 : b[sortKey] == null ? -1 : asc ? a[sortKey] - b[sortKey] : b[sortKey] - a[sortKey]);
  let h = `<tr>${cols.map(([k, l]) => `<th class="sort${TXT.has(k) ? " l" : ""}" data-k="${k}">${l}${k === sortKey ? (asc ? " ▲" : " ▼") : ""}</th>`).join("")}</tr>`;
  for (const r of rows) h += "<tr>" + cols.map(([k]) => {
    if (k === "name") return `<td class="l" title="${esc(r.title)}"><a href="https://www.tiktok.com/@breakthroughprize/video/${r.id}" target="_blank">${esc(parts(r).name)}</a></td>`;
    if (k === "field" || k === "country") return `<td class="l">${esc(parts(r)[k])}</td>`;
    if (k === "region") return `<td class="l"><span class="tag">${esc(r.region)}</span></td>`;
    return `<td>${k === "likes_d" ? sgn(r[k]) : k === "lpv" ? pct(r[k]) : n0(r[k])}</td>`;
  }).join("") + "</tr>";
  t.innerHTML = h;
  t.querySelectorAll("th.sort").forEach(th => th.onclick = () => {
    sortKey = th.dataset.k; table(); });
}
table();
</script></body></html>"""


# YouTube page: one sortable table, like the other platform pages.
YOUTUBE_TEMPLATE = (TIKTOK_TEMPLATE.replace("TikTok</title>", "YouTube</title>")
                    .replace("<h1>Popular Vote tracker: TikTok</h1>", "<h1>Popular Vote tracker: YouTube</h1>")
                    .replace('["likes", "TikTok likes"]', '["likes", "YouTube likes"]')
                    .replace(', ["shares", "Shares"]];', "];")
                    .replace("https://www.tiktok.com/@breakthroughprize/video/${r.id}", "https://www.youtube.com/watch?v=${r.id}")
                    .replace("No TikTok data yet.", "No YouTube data yet.")
                    .replace("const D = __DATA__;", 'if (/[#&]v=/.test(location.hash)) location.replace("index.html" + location.hash);'
                             "  // old dashboard links\nconst D = __DATA__;"))


# Facebook / Instagram pages: same look as the TikTok page, numbers from manual/<platform>.csv.
MANUAL_TEMPLATE = """<!doctype html><html><head><meta charset="utf-8">
<title>Popular Vote Tracker: __NAME__</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/water.css@2/out/dark.min.css">
<link rel="stylesheet" href="styles.css">
<script src="local-time.js"></script>
</head><body class="list">
<header>
<h1>Popular Vote tracker: __NAME__</h1>
<p class="muted">__SUB__</p></header>
<div class="tablewrap"><table id="t"></table></div>
<footer>__NAV__</footer>
<script>
const D = __DATA__;
const esc = s => s.replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const n0 = x => x == null ? "—" : Math.round(x).toLocaleString();
const short = r => r.title.replace(/,\\s*[^,]+\\s+Region$/, "");
const parts = r => { const p = short(r).split(",").map(x => x.trim());
  return {name: p[0], field: p[1] || "", country: p.slice(2).join(", ")}; };
const TXT = new Set(["name", "field", "country", "region"]);
const COLS = [["rank", "#"], ["name", "Name"], ["field", "Field"], ["country", "Country"], ["region", "Region"], ["likes", D.metric],
  ["updated", "Updated"]];
let sortKey = "rank";
function table() {
  const t = document.getElementById("t");
  const asc = sortKey === "rank" || TXT.has(sortKey);
  const rows = [...D.rows].sort((a, b) => sortKey === "region" ? a.region.localeCompare(b.region) || a.rank - b.rank
    : TXT.has(sortKey) ? parts(a)[sortKey].localeCompare(parts(b)[sortKey]) || a.rank - b.rank
    : sortKey === "updated" ? b.updated.localeCompare(a.updated) || a.rank - b.rank
    : a[sortKey] == null ? 1 : b[sortKey] == null ? -1 : asc ? a[sortKey] - b[sortKey] : b[sortKey] - a[sortKey]);
  let h = `<tr>${COLS.map(([k, l]) => `<th class="sort${TXT.has(k) ? " l" : ""}" data-k="${k}">${l}${k === sortKey ? (asc ? " ▲" : " ▼") : ""}</th>`).join("")}</tr>`;
  for (const r of rows) h += "<tr>" + COLS.map(([k]) => {
    if (k === "name") return `<td class="l" title="${esc(r.title)}">${/^https?:\\/\\//.test(r.url)
      ? `<a href="${esc(r.url)}" target="_blank">${esc(parts(r).name)}</a>` : esc(parts(r).name)}</td>`;
    if (k === "field" || k === "country") return `<td class="l">${esc(parts(r)[k])}</td>`;
    if (k === "region") return `<td class="l"><span class="tag">${esc(r.region)}</span></td>`;
    if (k === "updated") return `<td class="muted" title="${esc(r.updated)}">${esc(fmtTime(r.updated)) || "—"}</td>`;
    if (k === "rank") return `<td>${r.likes == null ? "—" : r.rank}</td>`;
    return `<td>${n0(r[k])}</td>`;
  }).join("") + "</tr>";
  t.innerHTML = h;
  t.querySelectorAll("th.sort").forEach(th => th.onclick = () => {
    sortKey = th.dataset.k; table(); });
}
table();
</script></body></html>"""


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dashboard-only", action="store_true")
    ap.add_argument("--focus", metavar="VIDEO_ID", help="video preselected on the dashboard")
    args = ap.parse_args()
    if not args.dashboard_only:
        take_snapshot()
    build_dashboard(load_snapshots(), args.focus)

