"""Offline regression checks for post-link configuration and snapshot-only stats."""
import json
import unittest
from unittest.mock import MagicMock, patch

import track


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


if __name__ == "__main__":
    unittest.main()