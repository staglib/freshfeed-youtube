"""Playlist player tests: Haruna is the default, mpv the fallback.

Haruna expands an m3u handed to it positionally; mpv needs ``--playlist``.
"""

import argparse
import tempfile
import unittest
from pathlib import Path

from freshfeed import cli, config, db


class TestPlayerCommand(unittest.TestCase):
    def test_haruna_takes_the_m3u_positionally(self):
        cmd = cli._player_command("haruna", Path("/tmp/x.m3u"), "/usr/bin/haruna")
        self.assertEqual(cmd[0], "/usr/bin/haruna")
        self.assertEqual(cmd[1], "/tmp/x.m3u")
        self.assertTrue(any(a.startswith("--ytdl-format-selection=") for a in cmd), cmd)
        # mpv flags must not leak into the Haruna command.
        self.assertFalse(any("--playlist" in a for a in cmd), cmd)
        self.assertFalse(any("--force-window" in a for a in cmd), cmd)

    def test_mpv_uses_the_playlist_flag(self):
        cmd = cli._player_command("mpv", Path("/tmp/x.m3u"), "/usr/bin/mpv")
        self.assertIn("--playlist=/tmp/x.m3u", cmd)
        self.assertTrue(any(a.startswith("--ytdl-format=") for a in cmd), cmd)

    def test_format_is_capped_at_1080(self):
        self.assertIn("height<=1080", cli.YOUTUBE_FORMAT)


class TestPlayDryRun(unittest.TestCase):
    def _run(self, tmp: str, seed: bool) -> tuple[int, Path, str]:
        root = Path(tmp)
        cfg_path = root / "config.toml"
        out = root / "out"
        cfg_path.write_text(
            f'[output]\ndir = "{out}"\ndb_path = "{root / "feed.db"}"\n',
            encoding="utf-8",
        )
        cfg = config.load(str(cfg_path))
        conn = db.connect(cfg.path(cfg.db_path))
        db.init(conn)
        if seed:
            day = db.local_day()
            db.upsert_channel(conn, "UC1", name="chan", origin="test", active=1)
            db.upsert_video(conn, "vid1", "UC1", "A Title", None, 0, 10, "rss")
            conn.execute(
                "UPDATE videos SET served_on=? WHERE video_id=?", (day, "vid1")
            )
            conn.commit()
        conn.close()
        args = argparse.Namespace(
            config=str(cfg_path),
            day=None,
            limit=None,
            dry_run=True,
            detach=False,
            player="auto",
        )
        rc = cli.cmd_play(args)
        m3u = out / f"play-{db.local_day()}.m3u"
        return rc, m3u, m3u.read_text() if m3u.exists() else ""

    def test_writes_m3u_with_extinf(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, _m3u, text = self._run(tmp, seed=True)
            self.assertEqual(rc, 0)
            self.assertTrue(text.startswith("#EXTM3U\n"))
            self.assertIn("#EXTINF:-1,A Title", text)
            self.assertIn("watch?v=vid1", text)

    def test_nothing_served_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, _m3u, text = self._run(tmp, seed=False)
            self.assertEqual(rc, 3)
            self.assertEqual(text, "")


if __name__ == "__main__":
    unittest.main()
