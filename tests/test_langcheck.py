"""Audio-language verification: yt-dlp answer beats the title heuristic."""

import unittest
from unittest.mock import patch

from freshfeed import cli, config, db, lang, select


def _conn():
    conn = db.connect(":memory:")
    db.init(conn)
    return conn


def _seed(conn, day, rows):
    for vid, title in rows:
        db.upsert_channel(conn, "UC" + vid, name="c" + vid, origin="test", active=1)
        db.upsert_video(conn, vid, "UC" + vid, title, None, 0, 10, "rss")
        conn.execute("UPDATE videos SET served_on = ? WHERE video_id = ?", (day, vid))
    conn.commit()


class TestNormalize(unittest.TestCase):
    def test_variants(self):
        self.assertEqual(lang.normalize("en-US"), "en")
        self.assertEqual(lang.normalize("pt-BR"), "pt")
        self.assertEqual(lang.normalize("hi"), "hi")
        self.assertEqual(lang.normalize("NA"), "")
        self.assertEqual(lang.normalize(""), "")
        self.assertEqual(lang.normalize(None), "")


class TestVerifyServed(unittest.TestCase):
    def setUp(self):
        self.cfg = config.Config(filters=config.FiltersConfig(languages=["en", "ar"]))
        self.day = "2026-11-30"

    def test_drops_non_allowed_by_real_language(self):
        conn = _conn()
        try:
            _seed(
                conn,
                self.day,
                [
                    ("vidHi", "Raabta: Lambiyaan Si Judaiyaan"),  # English title
                    ("vidPl", "Potop - Tom 2"),  # no diacritics
                    ("vidEn", "How to Fix a Leak"),
                ],
            )
            answers = {"vidHi": "hi", "vidPl": "pl", "vidEn": "en-US"}
            with patch.object(lang, "ytdlp_path", return_value="/usr/bin/yt-dlp"):
                with patch.object(
                    lang, "detect_remote", side_effect=lambda v, timeout=30: answers[v]
                ):
                    dropped = cli._verify_served(conn, self.cfg, self.day)
            self.assertEqual(dropped, 2)
            left = {
                r["video_id"]
                for r in conn.execute(
                    "SELECT video_id FROM videos WHERE served_on = ?", (self.day,)
                )
            }
            self.assertEqual(left, {"vidEn"})
            # rejected videos are dismissed so they cannot come back
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM videos WHERE dismissed = 1"
                ).fetchone()[0],
                2,
            )
            # and the yt-dlp answers are cached
            self.assertEqual(db.video_lang(conn, "vidHi"), (True, "hi"))
        finally:
            conn.close()

    def test_unknown_na_falls_back_to_title(self):
        conn = _conn()
        try:
            _seed(
                conn,
                self.day,
                [
                    ("vidPl", "Jak naprawi\u0107 ciekn\u0105cy kran")
                ],  # Polish diacritics
            )
            with patch.object(lang, "ytdlp_path", return_value="/usr/bin/yt-dlp"):
                with patch.object(lang, "detect_remote", return_value="NA"):
                    dropped = cli._verify_served(conn, self.cfg, self.day)
            # 'NA' -> strict title check: Polish letters are not English
            self.assertEqual(dropped, 1)
            self.assertEqual(db.video_lang(conn, "vidPl"), (True, ""))
        finally:
            conn.close()

    def test_na_with_plain_english_title_is_kept(self):
        conn = _conn()
        try:
            _seed(conn, self.day, [("vidOk", "Big O's")])
            with patch.object(lang, "ytdlp_path", return_value="/usr/bin/yt-dlp"):
                with patch.object(lang, "detect_remote", return_value="NA"):
                    dropped = cli._verify_served(conn, self.cfg, self.day)
            self.assertEqual(dropped, 0)
        finally:
            conn.close()

    def test_failed_lookup_is_not_cached(self):
        conn = _conn()
        try:
            _seed(conn, self.day, [("vidX", "Anything")])
            with patch.object(lang, "ytdlp_path", return_value="/usr/bin/yt-dlp"):
                with patch.object(lang, "detect_remote", return_value=None):
                    dropped = cli._verify_served(conn, self.cfg, self.day)
            self.assertEqual(dropped, 0)
            self.assertEqual(db.video_lang(conn, "vidX"), (False, ""))
        finally:
            conn.close()

    def test_cached_answer_skips_ytdlp(self):
        conn = _conn()
        try:
            _seed(conn, self.day, [("vidHi", "Some title")])
            db.set_video_lang(conn, "vidHi", "hi")
            with patch.object(lang, "ytdlp_path", return_value="/usr/bin/yt-dlp"):
                with patch.object(lang, "detect_remote") as detect:
                    dropped = cli._verify_served(conn, self.cfg, self.day)
            detect.assert_not_called()
            self.assertEqual(dropped, 1)
        finally:
            conn.close()

    def test_no_allow_list_is_a_noop(self):
        conn = _conn()
        try:
            _seed(conn, self.day, [("vidHi", "x")])
            cfg = config.Config()  # empty allow-list
            with patch.object(lang, "detect_remote") as detect:
                self.assertEqual(cli._verify_served(conn, cfg, self.day), 0)
            detect.assert_not_called()
        finally:
            conn.close()


class TestAllowedRow(unittest.TestCase):
    def test_cached_language_wins_over_title(self):
        conn = _conn()
        try:
            _seed(conn, "2026-11-30", [("vidHi", "Raabta: Lambiyaan Si Judaiyaan")])
            langs = ["en", "ar"]
            # Without a cached answer the English-looking title passes.
            self.assertTrue(select.allowed_row(conn, "vidHi", "Raabta", langs))
            db.set_video_lang(conn, "vidHi", "hi")
            self.assertFalse(select.allowed_row(conn, "vidHi", "Raabta", langs))
        finally:
            conn.close()

    def test_unknown_cached_falls_back_to_title(self):
        conn = _conn()
        try:
            langs = ["en", "ar"]
            db.set_video_lang(conn, "vidNA", "")
            self.assertTrue(
                select.allowed_row(conn, "vidNA", "How to Fix a Leak", langs)
            )
            self.assertFalse(select.allowed_row(conn, "vidNA", "如何修复漏水", langs))
        finally:
            conn.close()

    def test_unknown_cached_uses_strict_title(self):
        conn = _conn()
        try:
            langs = ["en", "ar"]
            db.set_video_lang(conn, "vidNA", "")
            # Polish letters catch what the function-word vote misses
            self.assertFalse(
                select.allowed_row(conn, "vidNA", "Ostatni dzień listopada", langs)
            )
            self.assertTrue(select.allowed_row(conn, "vidNA", "BIG O'S", langs))
            self.assertTrue(
                select.allowed_row(conn, "vidNA", "Café Society Trailer", langs)
            )
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
