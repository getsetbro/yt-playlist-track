"""Offline regression checks for post-link configuration and snapshot-only stats."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from scripts import track


class PostLinksTests(unittest.TestCase):
    def test_mapping_covers_every_entry(self):
        links = track.load_post_links()
        entries = {vid for vid, video in track.load_snapshots()[-1]["videos"].items()
                   if track.parse_region(video["title"])}
        self.assertEqual(set(links), entries)
        for entry in links.values():
            self.assertEqual(set(entry), set(track.PLATFORMS[1:]))
            self.assertTrue(all(url.startswith("https://") for url in entry.values()))

    def test_blank_and_invalid_links_are_skipped(self):
        links = {"a": {"instagram": "  https://www.instagram.com/reel/test/  "},
                 "b": {"instagram": ""}, "c": {"instagram": "javascript:alert(1)"}}
        with patch.object(track, "load_post_links", return_value=links):
            self.assertEqual(track.linked_posts("instagram"), [
                {"youtube_id": "a", "post_url": "https://www.instagram.com/reel/test/"}])

    def test_discovery_preserves_existing_platform_links(self):
        original = {"a": {"tiktok": "https://existing", "facebook": "https://facebook"},
                    "b": {"instagram": "https://instagram"}}
        file = MagicMock()
        with patch.object(track, "load_post_links", return_value=original), \
                patch.object(track, "POSTS_FILE", file):
            track.write_tiktok_links({"a": "123", "b": "456"})
        saved = json.loads(file.write_text.call_args.args[0])
        self.assertEqual(saved["a"], original["a"])
        self.assertEqual(saved["b"]["instagram"], "https://instagram")
        self.assertEqual(saved["b"]["tiktok"], f"{track.TIKTOK_URL}/video/456")

    def test_unchanged_discovery_does_not_rewrite_mapping(self):
        file = MagicMock()
        with patch.object(track, "load_post_links", return_value={"a": {"tiktok": "https://existing"}}), \
                patch.object(track, "POSTS_FILE", file):
            track.write_tiktok_links({"a": "123"})
        file.write_text.assert_not_called()

    def test_playlist_matches_configured_ids_even_without_ytdlp(self):
        posts = {"123": {"desc": "no matching title", "likes": 1}}
        with patch.object(track, "fetch_tiktok_playlist", return_value=posts), \
                patch.object(track, "ytdlp_cmd", return_value=None), \
                patch.object(track, "load_post_links",
                             return_value={"a": {"tiktok": f"{track.TIKTOK_URL}/video/123"}}):
            result = track.fetch_tiktok()
        self.assertEqual(result["123"]["yt_id"], "a")

    def test_reel_fetchers_use_mapping(self):
        links = {"a": {"instagram": "https://www.instagram.com/reel/test/",
                       "facebook": "https://www.facebook.com/reel/123"}}
        result = MagicMock(stdout=json.dumps({"id": "123", "like_count": 42}))
        with patch.object(track, "load_post_links", return_value=links), \
                patch.object(track, "ytdlp_cmd", return_value=["yt-dlp"]), \
                patch.object(track.subprocess, "run", return_value=result) as run, \
                patch.object(track, "fb_exact_stats", return_value=(17, 100)):
            self.assertEqual(track.fetch_instagram()["a"]["likes"], 42)
            self.assertIn(links["a"]["instagram"], run.call_args.args[0])
            self.assertEqual(track.fetch_facebook()["a"]["likes"], 17)
            self.assertIn(links["a"]["facebook"], run.call_args.args[0])

    def test_reel_pages_keep_last_snapshot_after_fetch_failure(self):
        video = {"title": "Ada, Physics, USA, North America Region: contest"}
        earlier = {"timestamp": "2026-12-03T00:00:00+00:00", "videos": {"a": video},
                   "facebook": {"a": {"likes": 17}}}
        latest = {"timestamp": "2026-12-04T00:00:00+00:00", "videos": {"a": video, "b": video}}
        root = MagicMock()
        with patch.object(track, "ROOT", root), patch.object(track, "load_post_links", return_value={}):
            self.assertEqual(track.build_reels([earlier, latest], "facebook"), {"a": 17})
            self.assertEqual(track.build_reels([latest], "facebook"), {})


class MomentumTests(unittest.TestCase):
    def snapshot(self, timestamp, likes, complete=True):
        return {"timestamp": timestamp, "_complete": complete, "videos": {"a": {
            "title": "Ada, Physics, USA, North America Region: contest",
            "published": None, "views": 1000, "likes": likes, "youtube": likes,
        }}}

    def test_shorter_complete_history_shows_momentum(self):
        snaps = [self.snapshot("2026-12-03T00:00:00Z", 100),
                 self.snapshot("2026-12-03T23:06:00Z", 200)]
        data, _ = track.window_metrics(snaps, 1)
        self.assertTrue(data["hasTrend"])
        self.assertEqual(data["gapHours"], 23.1)
        row = data["videos"][0]
        self.assertAlmostEqual(row["recent_pace"], 100 * 24 / 23.1)
        self.assertAlmostEqual(row["trend"], row["recent_pace"] / row["avg_pace"])

    def test_insufficient_history_stays_hidden(self):
        for snaps in ([self.snapshot("2026-12-03T00:00:00Z", 100)],
                      [self.snapshot("2026-12-03T00:00:00Z", 100),
                       self.snapshot("2026-12-03T05:00:00Z", 200)]):
            with self.subTest(snaps=snaps):
                data, _ = track.window_metrics(snaps, 1)
                self.assertFalse(data["hasTrend"])
                self.assertFalse(data["hasRecent"])

    def test_incomplete_snapshots_are_not_baselines(self):
        snaps = [self.snapshot("2026-12-02T00:00:00Z", 10, complete=False),
                 self.snapshot("2026-12-03T00:00:00Z", 100),
                 self.snapshot("2026-12-03T23:06:00Z", 200)]
        data, _ = track.window_metrics(snaps, 1)
        self.assertEqual(data["gapHours"], 23.1)
        self.assertEqual(data["videos"][0]["likes_d"], 100)

    def test_full_window_is_preferred_when_available(self):
        snaps = [self.snapshot("2026-12-01T00:00:00Z", 50),
                 self.snapshot("2026-12-02T00:00:00Z", 100),
                 self.snapshot("2026-12-03T00:00:00Z", 200)]
        data, _ = track.window_metrics(snaps, 1)
        self.assertEqual(data["gapHours"], 24)
        self.assertEqual(data["longLabel"], "last 48 h")
        self.assertAlmostEqual(data["videos"][0]["trend"], 100 / 75)


class WebsiteLayoutTests(unittest.TestCase):
    def test_pace_trend_and_momentum_are_not_displayed(self):
        shared = (track.ROOT / "shared.js").read_text()
        for label in ('["likes_d", "Pace"]', '["trend", "Trend"]'):
            self.assertNotIn(label, track.JS)
            self.assertNotIn(label, shared)
        for label in ('tile("Likes/day"', 'tile("Pace rank"', 'tile("Momentum"'):
            self.assertNotIn(label, track.JS)
        self.assertNotIn('id="winPick"', track.TEMPLATE)

    def test_platform_pages_use_folder_indexes(self):
        self.assertEqual(track.YOUTUBE_PAGE, track.ROOT / "youtube" / "index.html")
        self.assertEqual(track.TIKTOK_PAGE, track.ROOT / "tiktok" / "index.html")
        for key, href, _ in track.NAV:
            expected = "./" if key == "all" else f"{key}/"
            self.assertEqual(href, expected)
            self.assertIn(f'href="{expected}"', track.nav("all"))
            self.assertIn(f'href="../{expected}"', track.nav("youtube"))

    def test_platform_templates_load_shared_assets_from_parent(self):
        for template in (track.YOUTUBE_TEMPLATE, track.TIKTOK_TEMPLATE, track.REELS_TEMPLATE):
            self.assertIn('href="../styles.css"', template)
            self.assertIn('src="../local-time.js"', template)
            self.assertIn('src="../shared.js"', template)
            self.assertNotIn("const esc =", template)
            self.assertNotIn("function table()", template)
        self.assertIn('src="shared.js"', track.TEMPLATE)
        self.assertNotIn("const esc =", track.TEMPLATE)
        self.assertIn('location.replace("../" + location.hash)', track.YOUTUBE_TEMPLATE)

    def test_write_page_creates_missing_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "facebook" / "index.html"
            track.write_page(path, "test page")
            self.assertEqual(path.read_text(), "test page")


if __name__ == "__main__":
    unittest.main()