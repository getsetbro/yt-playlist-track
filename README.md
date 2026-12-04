# yt-playlist-track

Tracks likes for the 30 entries in the
[2026 Breakthrough Junior Challenge Popular Vote](https://www.youtube.com/playlist?list=PLXH3Ganl_qaQ)
on YouTube, TikTok, Facebook and Instagram, published to GitHub Pages: **https://getsetbro.github.io/yt-playlist-track/**

## Pages

Each platform page shows only that platform's numbers. The home page adds them together.

| Page | Shows |
| --- | --- |
| `index.html` | **All platforms dashboard**: entries ranked on total likes (YouTube + TikTok + Facebook + Instagram), with leaderboard, region tabs, pace window, trend, a column per platform, and the detail panel (including likes per view for YouTube, TikTok and Facebook; Instagram doesn't show view counts publicly). A platform that couldn't be read in a snapshot keeps its last known count, so pace isn't skewed. Missing numbers count as 0. Links: `#v=VIDEO_ID&r=REGION&w=DAYS`. |
| `youtube.html` | YouTube likes, pace, views, likes/view |
| `tiktok.html` | TikTok likes, pace, views, shares |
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

## TikTok page

`tiktok.html` lists the contest entries from the
[2026 Breakthrough Junior playlist](https://www.tiktok.com/@breakthroughprize/playlist/2026%20Breakthrough%20Junior-7711754959685520148)
on @breakthroughprize: TikTok likes, pace, views and shares. Entries are matched to the YouTube list by the
"Name, Field, Country" part of the title. Each snapshot reads the playlist (`TIKTOK_PLAYLIST_ID`) from TikTok's public
web API, which lists all 30 entries without a login. This is unofficial and undocumented: if TikTok changes or blocks
it, the snapshot is saved without TikTok data and the page keeps showing the last good one. TikTok rounds big counts
(e.g. Dora's 19.0K likes), so those are approximate.

**Fallback.** If the playlist returns fewer than 30 posts, the script also scans the newest `TIKTOK_SCAN` profile
posts with [yt-dlp](https://github.com/yt-dlp/yt-dlp) (`pip install yt-dlp`) and reads any links in
`manual/tiktok.csv`. That file lists every entry with `status` found/missing; for a missing one, paste its TikTok
link (`https://www.tiktok.com/@breakthroughprize/video/<id>`) into `post_url`, and it's matched by `youtube_id`.

## Facebook and Instagram pages

`facebook.html` and `instagram.html` show each entry's likes on
[Breakthrough Prize on Facebook](https://www.facebook.com/BreakthroughPrize) /
[@breakthrough on Instagram](https://www.instagram.com/breakthrough).

**Instagram is read automatically.** The profile grid needs a login, but a single public reel doesn't, so each
snapshot reads the reel in each row's `post_url` in `manual/instagram.csv` with yt-dlp (all 30 links are filled in,
taken from the profile grid's HTML). These numbers replace any `likes` typed into the CSV. If Instagram blocks a run,
the page keeps the last numbers it read. Instagram doesn't give view counts for these reels.

**Facebook is read automatically** from the reel links in `manual/facebook.csv` (`post_url`). yt-dlp saves each reel's page
(`--write-pages`), and the script takes the exact reaction count and play count from the reel's own data block in it
(`fb_exact_stats`), including reels whose title hides small counts. If Facebook changes that page format, it falls
back to the rounded numbers in the reel title (e.g. `2.6K views · 119 reactions`), and entries with neither fall back
to the hand-entered columns:

- `likes`: Facebook reactions (`1234` or `1,234`), used only when it can't be read automatically
- `post_url`: link to the reel (already filled in for all 30)
- `updated`: when you checked, e.g. `2026-12-04 14:00`

Edit the CSV on GitHub (pencil icon) or locally and push. The pages rebuild on the next scheduled run (≤30 min),
or right away with **Actions → Snapshot → Run workflow**. Don't change `youtube_id`; new entries are added automatically.
