# yt-playlist-track

Tracks likes for the 30 entries in the
[2026 Breakthrough Junior Challenge Popular Vote](https://www.youtube.com/playlist?list=PLXH3Ganl_qaQ)
on YouTube, TikTok, Facebook and Instagram, published to GitHub Pages: **https://getsetbro.github.io/yt-playlist-track/**

## Pages

Each platform page shows only that platform's numbers. The home page adds them together.

| Page | Shows |
| --- | --- |
| `index.html` | **All platforms dashboard**: entries ranked on total likes (YouTube + TikTok + Facebook + Instagram), with leaderboard, region tabs, pace window, trend, a column per platform, YouTube + Facebook (the official score), % of last year's top (based on that official score), and the detail panel. A platform that couldn't be read in a snapshot keeps its last known count, so pace isn't skewed. Missing numbers count as 0. Links: `#v=VIDEO_ID&r=REGION&w=DAYS`. |
| `youtube.html` | YouTube likes, pace, views, comments, likes/view |
| `tiktok.html` | TikTok likes, pace, views, comments, shares |
| `facebook.html` | Facebook reactions, read from the reel links in `manual/facebook.csv` |
| `instagram.html` | Instagram likes, read automatically from the reel links in `manual/instagram.csv` |

All pages load the Water.css dark theme from a CDN, then `styles.css` (one hand-edited file; `track.py` doesn't
write any CSS). `body.dash` styles the dashboard (`index.html`) and `body.list` the single-table pages.

## Automatic updates

`.github/workflows/snapshot.yml` runs every 30 minutes until voting closes (Dec 9). Each run takes a snapshot,
rebuilds all the pages and commits them, which redeploys Pages. It reads the API key from the repo secret
`YOUTUBE_API_KEY`. To run it right away, use **Actions → Snapshot → Run workflow**. Each run uses about 2 of the
10,000 daily API quota units.

"Likes/day" is the change over a **pace window** the viewer picks on the dashboard (1–5 days, top right;
`PACE_WINDOWS_DAYS` / `DEFAULT_WINDOW_DAYS` in `track.py`), saved in the URL as `&w=N`. Until snapshots cover the
whole window it uses all snapshots so far, so a single 30-minute blip doesn't swing the projections.

**Momentum.** Once the window covers at least 6 hours (`MIN_SPAN_HOURS`), the dashboard adds a *Trend* column.
Trend compares the window's likes/day with a window twice as long (e.g. 1 day vs 2 days), or with
the average since launch until that much history exists. ↑/↓ means more than ±15% (`TREND_BAND`), → is steady.

## Update the dashboard manually

```sh
git pull                     # get the snapshots the workflow committed
export YOUTUBE_API_KEY=...   # YouTube Data API v3 key (never commit it)
python3 track.py             # saves snapshots/<timestamp>.json and rebuilds all pages
git add snapshots manual *.html && git commit -m "Snapshot" && git push
```

- `python3 track.py --dashboard-only` rebuilds the pages from existing snapshots.
- `python3 track.py --focus VIDEO_ID` sets the default focus video on `index.html`. Links can also use `#v=VIDEO_ID`.
- `python3 track.py --benchmark LIKES` changes the likes target behind "% of last year's top" and "vs last year's top"
  (default `BENCHMARK` in `track.py`, last year's top score). The number isn't shown on the page.

## TikTok page

`tiktok.html` lists the contest entries posted on
[@breakthroughprize](https://www.tiktok.com/@breakthroughprize): TikTok likes, pace, views, comments and shares.
Entries are matched to the YouTube list by the "Name, Field, Country" part
of the title. Each snapshot reads TikTok with [yt-dlp](https://github.com/yt-dlp/yt-dlp) (`pip install yt-dlp`),
checking the newest `TIKTOK_SCAN` posts. This is unofficial: if TikTok blocks it or yt-dlp isn't installed, the
snapshot is saved without TikTok data and the page keeps showing the last good one.

**Missing TikTok entries.** All 30 entries are meant to be on TikTok, but TikTok's profile feed only lists some of the
account's posts (175 of 193 when checked). `manual/tiktok.csv` lists every entry with `status` found/missing. For a
missing one, paste its TikTok link (`https://www.tiktok.com/@breakthroughprize/video/<id>`) into `post_url`; each
snapshot then reads that post directly and matches it by `youtube_id`, whatever its caption says.

## Facebook and Instagram pages

`facebook.html` and `instagram.html` show each entry's likes on
[Breakthrough Prize on Facebook](https://www.facebook.com/BreakthroughPrize) /
[@breakthrough on Instagram](https://www.instagram.com/breakthrough).

**Instagram is read automatically.** The profile grid needs a login, but a single public reel doesn't, so each
snapshot reads the reel in each row's `post_url` in `manual/instagram.csv` with yt-dlp (all 30 links are filled in,
taken from the profile grid's HTML). These numbers replace any `likes` typed into the CSV. If Instagram blocks a run,
the page keeps the last numbers it read. Instagram doesn't give view counts for these reels.

**Facebook is read automatically** from the reel links in `manual/facebook.csv` (`post_url`). yt-dlp can't get a
like count from Facebook, but each reel's title starts with e.g. `2.6K views · 119 reactions`, so the script takes the
reactions from there. Facebook rounds big numbers (`6.4K` is saved as 6,400) and leaves the reactions out when a reel
has only a few, so those entries fall back to the hand-entered columns:

- `likes`: Facebook reactions (`1234` or `1,234`), used only when it can't be read automatically
- `post_url`: link to the reel (already filled in for all 30)
- `updated`: when you checked, e.g. `2026-12-04 14:00`

Edit the CSV on GitHub (pencil icon) or locally and push. The pages rebuild on the next scheduled run (≤30 min),
or right away with **Actions → Snapshot → Run workflow**. Don't change `youtube_id`; new entries are added automatically.
