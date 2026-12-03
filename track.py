#!/usr/bin/env python3
"""Snapshot YouTube playlist video stats and build a video-comparison dashboard.

Usage:
    export YOUTUBE_API_KEY=...          # YouTube Data API v3 key
    python3 track.py                    # fetch snapshot + rebuild dashboard
    python3 track.py --dashboard-only   # rebuild dashboard from existing snapshots
    python3 track.py --focus VIDEO_ID   # preselect a video on the dashboard
"""
import argparse
import html
import json
import os
import re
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
DASHBOARD = ROOT / "index.html"  # served as the GitHub Pages home page
METRICS = ("views", "likes", "comments")

# 2026 Popular Vote: ranked on likes (YouTube likes + Facebook reactions).
VOTE_START = datetime(2026, 11, 24, tzinfo=timezone.utc)
VOTE_END = datetime(2026, 12, 10, tzinfo=timezone.utc)  # end of Dec 9 (UTC assumed)
BENCHMARK = 66_000  # last year's top score, in likes
PACE_WINDOWS_DAYS = (1, 2, 3, 4, 5)  # pace windows the dashboard user can pick from
DEFAULT_WINDOW_DAYS = 1
MIN_SPAN_HOURS = 6  # trend/range stay hidden until the pace window covers at least this much data
# Momentum compares the N-day pace with a 2N-day pace (falls back to the average since launch).
TREND_BAND = 0.15  # recent/long pace within ±15% counts as steady
MAX_ACCEL = 2.0  # high end of the range: momentum can at most double the recent pace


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


RYD_API = "https://returnyoutubedislikeapi.com/votes"  # Return YouTube Dislike (estimates; attribution required)


def fetch_dislikes(videos):
    """Add estimated dislike counts from Return YouTube Dislike. YouTube's API stopped exposing
    dislikes in Dec 2021, so these are RYD's extrapolated estimates. Failures leave dislikes as None
    (the snapshot is still saved)."""
    failed = 0
    for vid, v in videos.items():
        v["dislikes"] = None
        req = urllib.request.Request(f"{RYD_API}?videoId={urllib.parse.quote(vid)}",
                                     headers={"User-Agent": "yt-playlist-track"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                d = json.load(r).get("dislikes")
            v["dislikes"] = int(d) if d is not None else None
        except (urllib.error.URLError, ValueError, TimeoutError, OSError):
            failed += 1
    if failed:
        print(f"Warning: no dislike estimate for {failed} of {len(videos)} videos (Return YouTube Dislike).")


def take_snapshot():
    if not os.environ.get("YOUTUBE_API_KEY"):
        sys.exit("Set YOUTUBE_API_KEY (YouTube Data API v3 key) first.")
    now = datetime.now(timezone.utc)
    videos = fetch_playlist(PLAYLIST_ID)
    fetch_dislikes(videos)
    snap = {"timestamp": now.isoformat(timespec="seconds"), "playlist_id": PLAYLIST_ID,
            "videos": videos}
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


def rank_group(group, prefix, left):
    """Set rank/gap fields (keys prefixed with `prefix`) within a likes-sorted group."""
    lk = lambda r: r["likes"] or 0  # hidden likes count as 0
    pj = lambda r: r["projected"] or 0
    for i, r in enumerate(group):
        r[prefix + "rank"] = i + 1
        r[prefix + "size"] = len(group)
        r[prefix + "gap_up"] = (lk(group[i - 1]) - lk(r)) if i else None
        r[prefix + "gap_top"] = lk(group[0]) - lk(r)
        r[prefix + "lead"] = (lk(r) - lk(group[1])) if i == 0 and len(group) > 1 else None
    for r in group:
        r[prefix + "proj_rank"] = 1 + sum(pj(o) > pj(r) for o in group)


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


def momentum(likes, recent, long, left):
    """Trend ratio (recent / long-term pace) and a low/high Dec 9 range.
    Low: the slower of the two paces holds. High: the faster one holds, or - if speeding up -
    the acceleration repeats once more (recent × ratio, capped at MAX_ACCEL × recent)."""
    if likes is None or recent is None or long is None:
        return None, None, None
    ratio = recent / long if long > 0 else None
    hi_pace = max(recent, long)
    if ratio and ratio > 1:
        hi_pace = recent * min(ratio, MAX_ACCEL)
    return ratio, likes + min(recent, long) * left, likes + hi_pace * left


def window_metrics(snaps, days, left):
    """All per-video figures (pace, Δ, projection, trend, range, ranks) for an N-day pace window."""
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
        pace = recent if recent is not None else avg_pace
        long_pace = pace_since({**v, "_id": vid}, long_base, now)
        if long_pace is None:  # not 2N days of snapshots yet: compare against the average since launch
            long_pace = avg_pace
        trend, low, high = (momentum(likes, recent, long_pace, left)
                            if gap_days * 24 >= MIN_SPAN_HOURS else (None, None, None))
        region = parse_region(v["title"])
        if region is None:  # e.g. the playlist intro video - not a contest entry
            skipped.append(v["title"])
            continue
        videos.append({
            "id": vid, "title": v["title"], "region": region,
            "views": v["views"], "likes": likes,
            "likes_d": (likes - p["likes"]) if recent is not None else None,
            "avg_pace": avg_pace, "recent_pace": recent, "long_pace": long_pace,
            "trend": trend, "proj_low": low, "proj_high": high,
            "projected": likes + pace * left if pace is not None else likes,
            "lpv": likes / v["views"] if likes is not None and v["views"] else None,
            # Estimated by Return YouTube Dislike; older snapshots have no "dislikes" key -> None.
            "dislikes": v.get("dislikes"),
            "dlr": (v["dislikes"] / (likes + v["dislikes"])
                    if v.get("dislikes") is not None and likes is not None and likes + v["dislikes"] > 0 else None),
        })

    videos.sort(key=lambda r: -(r["likes"] or 0))
    rank_group(videos, "", left)
    for reg in {r["region"] for r in videos}:
        rank_group([r for r in videos if r["region"] == reg], "reg_", left)
    long_h = days_between(parse_ts(long_base["timestamp"]), now) * 24 if long_base else None
    return {"videos": videos, "hasRecent": gap_days > 0, "gapHours": round(gap_days * 24, 1),
            "longLabel": f"last {long_h:.0f} h" if long_h else "avg since launch",
            "hasTrend": any(r["trend"] is not None for r in videos)}, skipped


def build_dashboard(snaps, focus=None):
    if not snaps:
        sys.exit("No snapshots yet - run without --dashboard-only first.")
    latest = snaps[-1]
    now = parse_ts(latest["timestamp"])
    left = days_between(now, VOTE_END)
    windows, skipped = {}, []
    for d in PACE_WINDOWS_DAYS:
        windows[str(d)], skipped = window_metrics(snaps, d, left)
    videos = windows[str(DEFAULT_WINDOW_DAYS)]["videos"]

    if focus and not any(r["id"] == focus for r in videos):
        print(f"Warning: --focus {focus} not an entry in the playlist; defaulting to likes leader.")
        focus = None
    data = {"windows": windows, "defaultWindow": str(DEFAULT_WINDOW_DAYS),
            "focus": focus or videos[0]["id"], "benchmark": BENCHMARK,
            "daysLeft": left, "trendBand": TREND_BAND, "minSpan": MIN_SPAN_HOURS}
    span_h = days_between(parse_ts(snaps[0]["timestamp"]), now) * 24
    sub = (f'<a href="https://www.youtube.com/playlist?list={PLAYLIST_ID}">2026 Popular Vote playlist</a>'
           f' · snapshot {latest["timestamp"]} · <b>{left:.1f} days left</b> (ends Dec 9)'
           + (f" · snapshots cover {span_h:.1f} h" if len(snaps) > 1 else
              " · run again later to get recent likes/day")
           + (f' · excluded (no region in title): {html.escape("; ".join(skipped))}' if skipped else ""))
    page = TEMPLATE.replace("__SUB__", sub).replace(
        "__DATA__", json.dumps(data).replace("</", "<\\/"))
    DASHBOARD.write_text(page)
    print(f"Dashboard -> {DASHBOARD}")



TEMPLATE = """<!doctype html><html><head><meta charset="utf-8">
<title>Popular Vote Tracker</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/water.css@2/out/dark.min.css">
<style>
/* Water.css (dark) supplies the base look; these rules adapt the dashboard to it. */
/* Layout: tabs across the top; below them the table (left, ~70%) and the selected row's detail panel (right, ~30%).
   Each column scrolls on its own so the page doesn't. */
body{max-width:none;margin:0;padding:.8rem 1.5rem 0;height:100vh;box-sizing:border-box;display:flex;flex-direction:column}
header h1{margin:0 0 .2rem;font-size:1.5rem}header p{margin:0 0 .6rem}
.layout{flex:1;min-height:0;display:grid;grid-template-columns:minmax(0,var(--split,70%)) 1.2rem minmax(0,1fr)}
/* Draggable divider between the table and the detail panel (see splitter() in JS). */
.gutter{cursor:col-resize;position:relative;touch-action:none;outline:none}
.gutter::before{content:"";position:absolute;top:0;bottom:.8rem;left:50%;width:2px;margin-left:-1px;background:#2c3a4a;border-radius:1px;transition:background .15s}
.gutter:hover::before,.gutter:focus-visible::before,.gutter.drag::before{background:var(--links);width:4px;margin-left:-2px}
body.dragging{cursor:col-resize;user-select:none}
.side{overflow-y:auto;padding:.6rem .4rem 1rem 0}
.main{display:flex;flex-direction:column;min-height:0}
.tablewrap{flex:1;min-height:0;overflow:auto;border:1px solid #2c3a4a;border-radius:10px;margin-bottom:.8rem}
.tablewrap table{margin:0}
.tablewrap th{position:sticky;top:0;z-index:1;background:var(--background-alt)}
@media (max-width:900px){body{height:auto}.layout{display:block}.side,.tablewrap{overflow:visible}.gutter{display:none}}
.panel{background:var(--background-alt);border:1px solid #2c3a4a;border-radius:10px;padding:.8rem 1rem;margin:.8rem 0}
.panel h2{margin:.1rem 0 .7rem;font-size:1rem;line-height:1.3}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:.7rem 1rem}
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
.note{font-size:.85rem;color:var(--text-muted);max-width:60rem}
.panel button{font-size:.8rem;padding:.3rem .8rem;margin:.8rem 0 0}
#tableTitle{margin:.6rem 0;font-size:1.15rem}
.tabs{display:flex;flex-wrap:wrap;gap:.4rem;margin:0}
.topbar{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:.6rem;margin:0 0 .2rem;padding-bottom:.6rem;border-bottom:1px solid #2c3a4a}
.winpick{align-items:center}.winpick span{font-size:.8rem;margin-right:.2rem}.winpick button{padding:.35rem .6rem}
.tabs button{padding:.35rem .8rem;margin:0;font-size:.85rem;border:1px solid #2c3a4a;background:var(--background)}
.tabs button.on{background:var(--selection);border-color:var(--selection);color:#fff}
.tag[data-region]{cursor:pointer}.tag[data-region]:hover{background:var(--selection);color:#fff}
</style></head><body>
<header><h1>Popular Vote tracker: likes race</h1>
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
<div class="panel" id="regionPanel"></div>
<p class="note">Score = YouTube likes + likes/reactions on the Facebook post. <b>This only tracks YouTube likes</b>,
so actual standings may differ. Likes/day is the change over the chosen pace window (1–5 days, top right); until
snapshots cover that long it uses all snapshots so far, or the average since the video went live if there's only one.
"Projected" assumes that pace holds until Dec 9. Trend compares it with a window twice as long.
Benchmark: last year's top score of 66,000+ likes. Dislikes are <b>estimates</b> from
<a href="https://returnyoutubedislike.com" target="_blank">Return YouTube Dislike</a> (YouTube hides real dislike
counts); they don't affect the score.</p>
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
const range = v => v.proj_low == null ? "—" : `${n0(v.proj_low)}–${n0(v.proj_high)}`;
// "Name, Field, Country, X Region: 2026 ..." -> "Name, Field, Country" (region has its own column/tab).
const short = v => v.title.split(":")[0].replace(new RegExp(",\\s*" + v.region.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&") + "\\s+Region$"), "");
const rankBy = (k, v) => v[k] == null ? null : 1 + V.filter(o => o[k] != null && o[k] > v[k]).length;
const median = k => { const a = V.map(v => v[k]).filter(x => x != null).sort((x, y) => x - y);
  return !a.length ? null : a.length % 2 ? a[(a.length - 1) / 2] : (a[a.length / 2 - 1] + a[a.length / 2]) / 2; };


const tile = (k, v, s = "") => `<div><div class="k">${k}</div><div class="v">${v}</div><div class="s">${s}</div></div>`;

function summary() {
  const f = V.find(v => v.id === focus), p = pace(f), pr = rankBy("projected", f);
  const paceRank = V.filter(v => pace(v) != null && pace(v) > p).length + 1;
  let chase;
  if (f.rank === 1) {
    const second = V[1];
    chase = tile("Lead over #2", sgn(f.likes - second.likes),
      `#2 pace ${n0(pace(second))}/day vs yours ${n0(p)}/day`);
  } else {
    chase = tile("Gap to #" + (f.rank - 1), n0(f.gap_up), f.rank > 2 ? `Gap to #1: ${n0(f.gap_top)}` : "");
  }
  document.getElementById("summary").innerHTML =
    `<h2><a href="https://www.youtube.com/watch?v=${f.id}" target="_blank">${esc(f.title)}</a></h2><div class="grid">` +
    tile("Likes rank", `#${f.rank} of ${V.length}`, `${n0(f.likes)} likes · median ${n0(median("likes"))}`) +
    tile("Likes/day", n0(p), `pace rank #${paceRank} · ` +
      (D.hasRecent ? `last ${D.gapHours} h` + (D.gapHours < win * 24 - 0.5 ? ` (of ${win}-day window)` : "") : "avg since launch") +
      (f.likes_d != null ? ` (${sgn(f.likes_d)})` : "")) +
    tile("Projected Dec 9", n0(f.projected), `projected rank #${pr} · ${D.daysLeft.toFixed(1)} days left` +
      (f.proj_low != null ? `<br>range ${range(f)}` : "")) +
    tile("Momentum", trendHtml(f), f.trend == null ? `needs snapshots spanning ${D.paceWindow} h`
      : `recent ${n0(f.recent_pace)}/day vs ${D.longLabel} ${n0(f.long_pace)}/day`) +
    chase +
    tile("vs last year's top (66k)", pct(f.likes / B), `projected ${pct(f.projected / B)}`) +
    tile("Likes per view", pct(f.lpv), `median ${pct(median("lpv"))} · ${n0(f.views)} views`) +
    tile("Dislikes (est.)", n0(f.dislikes), f.dislikes == null ? "no estimate yet"
      : `${pct(f.dlr)} of likes + dislikes · median ${n0(median("dislikes"))}`) +
    `</div>`;
  regionPanel(f);
}

function regionPanel(f) {
  const R = V.filter(v => v.region === f.region), lead = R[0], p = pace(f);
  const pr = R.filter(v => pace(v) != null && pace(v) > p).length + 1;
  const med = (() => { const a = R.map(v => v.likes ?? 0).sort((x, y) => x - y);
    return a.length % 2 ? a[(a.length - 1) / 2] : (a[a.length / 2 - 1] + a[a.length / 2]) / 2; })();
  let chase;
  if (R.length === 1) chase = tile("Region competition", "Only entry", "no other videos in this region");
  else if (f.reg_rank === 1) chase = tile("Lead over regional #2", sgn(f.reg_lead),
    `${esc(R[1].title.split(",")[0])} · ${n0(pace(R[1]))}/day vs yours ${n0(p)}/day`);
  else chase = tile(`Gap to regional #${f.reg_rank - 1}`, n0(f.reg_gap_up),
      f.reg_rank > 2 ? `Gap to regional #1: ${n0(f.reg_gap_top)}` : esc(lead.title.split(",")[0]));
  let h = `<h2>Within ${esc(f.region)} <span class="muted" style="font-size:.9rem">(${R.length} entries)</span></h2><div class="grid">` +
    tile("Region rank", `#${f.reg_rank} of ${R.length}`, `overall #${f.rank} of ${V.length}`) +
    tile("Likes/day in region", n0(p), `pace rank #${pr} of ${R.length}`) +
    tile("Projected region rank", `#${f.reg_proj_rank}`, `${n0(f.projected)} likes by Dec 9`) +
    chase +
    tile("Share of region likes", pct((f.likes ?? 0) / (R.reduce((s, v) => s + (v.likes ?? 0), 0) || 1)),
      `region median ${n0(med)} likes`) + `</div>`;
  // The full region table lives in the main (75%) column; offer a shortcut instead of a cramped copy here.
  if (view !== f.region) h += `<button id="openRegion">Open ${esc(f.region)} table →</button>`;
  const el = document.getElementById("regionPanel");
  el.innerHTML = h;
  const ob = document.getElementById("openRegion");
  if (ob) ob.onclick = () => showRegion(f.region);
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
  ["rank", "#"], ["title", "Video"], ["region", "Region"], ["reg_rank", "Region #"], ["likes", "Likes"], ["likes_d", "Δ likes"],
  ["pace", "Likes/day"], ["trend", "Trend"], ["projected", "Projected Dec 9"], ["proj_low", "Range Dec 9"],
  ["gap_up", "Gap to next"], ["bench", "% of 66k"], ["lpv", "Likes/view"], ["dislikes", "Dislikes (est.)"], ["views", "Views"],
];
const val = (v, k) => k === "pace" ? pace(v) : k === "bench" ? v.likes / B : v[k];

function table() {
  // In a region view the Region column is redundant; Region # becomes the main rank.
  const cols = COLS.filter(([k]) => (k !== "likes_d" || D.hasRecent) && (!["trend", "proj_low"].includes(k) || D.hasTrend) && !(view && k === "region"));
  const asc = k => k === "rank" || k === "gap_up" || k === "reg_rank";
  const rows = [...V].filter(v => !view || v.region === view)
    .sort((a, b) => sortKey === "region" ? a.region.localeCompare(b.region) || a.reg_rank - b.reg_rank
      : k_cmp(a, b, sortKey, asc(sortKey)));
  let h = `<tr>${cols.map(([k, l]) => `<th class="sort" data-k="${k}">${l}${k === sortKey ? (asc(k) ? " ▲" : " ▼") : ""}</th>`).join("")}</tr>`;
  for (const v of rows) {
    h += `<tr data-id="${v.id}"${v.id === focus ? ' class="focus"' : ""}>` + cols.map(([k]) => {
      if (k === "title") return `<td title="${esc(v.title)}">${esc(short(v))}</td>`;
      if (k === "region") return `<td style="text-align:left"><span class="tag" data-region="${esc(v.region)}" title="Open ${esc(v.region)} table">${esc(v.region)}</span></td>`;
      if (k === "trend") return `<td style="white-space:nowrap">${trendHtml(v)}</td>`;
      if (k === "proj_low") return `<td style="white-space:nowrap">${range(v)}</td>`;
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


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dashboard-only", action="store_true")
    ap.add_argument("--focus", metavar="VIDEO_ID", help="video preselected on the dashboard")
    args = ap.parse_args()
    if not args.dashboard_only:
        take_snapshot()
    build_dashboard(load_snapshots(), args.focus)

