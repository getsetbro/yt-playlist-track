# yt-playlist-track

Tracks the YouTube likes race for the
[2026 Breakthrough Junior Challenge Popular Vote playlist](https://www.youtube.com/playlist?list=PLXH3Ganl_qaQ)
and publishes a dashboard to GitHub Pages: **https://getsetbro.github.io/yt-playlist-track/**

## Automatic updates

`.github/workflows/snapshot.yml` runs every 30 minutes until voting closes (Dec 9). Each run takes a snapshot,
rebuilds `index.html` and commits both, which redeploys Pages. It reads the API key from the repo secret
`YOUTUBE_API_KEY`. To run it right away, use **Actions → Snapshot → Run workflow**. Each run uses about 2 of the
10,000 daily API quota units.

"Likes/day" is the change over a **pace window** the viewer picks on the dashboard (1–5 days, top right;
`PACE_WINDOWS_DAYS` / `DEFAULT_WINDOW_DAYS` in `track.py`), saved in the URL as `&w=N`. Until snapshots cover the
whole window it uses all snapshots so far, so a single 30-minute blip doesn't swing the projections.

**Momentum.** Once the window covers at least 6 hours (`MIN_SPAN_HOURS`), the dashboard adds a *Trend* column and a
*Range Dec 9* column. Trend compares the window's likes/day with a window twice as long (e.g. 1 day vs 2 days), or with
the average since launch until that much history exists. ↑/↓ means more than ±15% (`TREND_BAND`), → is steady.
Range low = the slower of the two paces holds; high = the faster holds, or for a speeding-up video the
acceleration repeats once more (capped at 2× recent pace, `MAX_ACCEL`). The main projection is unchanged.

## Update the dashboard manually

```sh
git pull                     # get the snapshots the workflow committed
export YOUTUBE_API_KEY=...   # YouTube Data API v3 key (never commit it)
python3 track.py             # saves snapshots/<timestamp>.json and rebuilds index.html
git add snapshots index.html && git commit -m "Snapshot" && git push
```

- `python3 track.py --dashboard-only` rebuilds `index.html` from existing snapshots.
- `python3 track.py --focus VIDEO_ID` sets the default focus video. Links can also use `#v=VIDEO_ID`.

Only YouTube likes are tracked. The official score also counts Facebook likes and reactions.

**Dislikes** are estimates from [Return YouTube Dislike](https://returnyoutubedislike.com) (YouTube's API has hidden
real dislike counts since Dec 2021). They're fetched with each snapshot (one request per video, well under RYD's
100/minute limit), shown as *Dislikes (est.)*, and don't affect the score. Snapshots taken before this was added
have no dislikes, and a failed lookup just leaves that video's dislikes blank.
