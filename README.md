# yt-playlist-track

Tracks the YouTube likes race for the
[2026 Breakthrough Junior Challenge Popular Vote playlist](https://www.youtube.com/playlist?list=PLXH3Ganl_qaQ)
and publishes a dashboard to GitHub Pages: **https://getsetbro.github.io/yt-playlist-track/**

## Update the dashboard

```sh
export YOUTUBE_API_KEY=...   # YouTube Data API v3 key (never commit it)
python3 track.py             # saves snapshots/<timestamp>.json and rebuilds index.html
git add snapshots index.html && git commit -m "Snapshot" && git push
```

- `python3 track.py --dashboard-only` rebuilds `index.html` from existing snapshots.
- `python3 track.py --focus VIDEO_ID` sets the default focus video. Links can also use `#v=VIDEO_ID`.

Only YouTube likes are tracked. The official score also counts Facebook likes and reactions.
