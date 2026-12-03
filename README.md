# yt-playlist-track

Tracks the YouTube likes race for the
[2026 Breakthrough Junior Challenge Popular Vote playlist](https://www.youtube.com/playlist?list=PLXH3Ganl_qaQ)
and publishes a dashboard to GitHub Pages: **https://getsetbro.github.io/yt-playlist-track/**

## Automatic updates

`.github/workflows/snapshot.yml` runs every 30 minutes until voting closes (Dec 9). Each run takes a snapshot,
rebuilds `index.html` and commits both, which redeploys Pages. It reads the API key from the repo secret
`YOUTUBE_API_KEY`. To run it right away, use **Actions → Snapshot → Run workflow**. Each run uses about 2 of the
10,000 daily API quota units.

"Likes/day" compares against the newest snapshot at least 6 hours older (`PACE_WINDOW_HOURS` in `track.py`),
so a single 30-minute blip doesn't swing the projections.

**Momentum.** Once snapshots span 6 hours, the dashboard adds a *Trend* column and a *Range Dec 9* column.
Trend compares recent likes/day with a longer pace: the last 24+ hours (`LONG_WINDOW_HOURS`), or the
average since launch until a day of snapshots exists. ↑/↓ means more than ±15% (`TREND_BAND`), → is steady.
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
