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
        self.cfg = config.Config(
            filters=config.FiltersConfig(languages=["en", "ar"], verify_delay=0)
        )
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
                    lang,
                    "detect",
                    side_effect=lambda v, timeout=30: lang.Lookup(
                        lang.OK, answers[v], None
                    ),
                ):
                    dropped, _blocked = cli._verify_served(conn, self.cfg, self.day)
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
                with patch.object(
                    lang, "detect", return_value=lang.Lookup(lang.OK, "NA", None)
                ):
                    dropped, _blocked = cli._verify_served(conn, self.cfg, self.day)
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
                with patch.object(
                    lang, "detect", return_value=lang.Lookup(lang.OK, "NA", None)
                ):
                    dropped, _blocked = cli._verify_served(conn, self.cfg, self.day)
            self.assertEqual(dropped, 0)
        finally:
            conn.close()

    def test_failed_lookup_is_not_cached(self):
        conn = _conn()
        try:
            _seed(conn, self.day, [("vidX", "Anything")])
            with patch.object(lang, "ytdlp_path", return_value="/usr/bin/yt-dlp"):
                with patch.object(
                    lang, "detect", return_value=lang.Lookup(lang.FAILED)
                ):
                    dropped, _blocked = cli._verify_served(conn, self.cfg, self.day)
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
                with patch.object(lang, "detect") as detect:
                    dropped, _blocked = cli._verify_served(conn, self.cfg, self.day)
            detect.assert_not_called()
            self.assertEqual(dropped, 1)
        finally:
            conn.close()

    def test_no_allow_list_is_a_noop(self):
        conn = _conn()
        try:
            _seed(conn, self.day, [("vidHi", "x")])
            cfg = config.Config()  # empty allow-list
            with patch.object(lang, "detect") as detect:
                self.assertEqual(
                    cli._verify_served(conn, cfg, self.day), (0, False)
                )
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


class TestDetectMetaParse(unittest.TestCase):
    """One yt-dlp call returns language *and* duration."""

    def _run(self, stdout: str):
        import subprocess

        done = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=stdout, stderr=""
        )
        with patch.object(lang, "ytdlp_path", return_value="/usr/bin/yt-dlp"):
            with patch("freshfeed.lang.subprocess.run", return_value=done):
                return lang.detect_meta("x")

    def test_language_and_seconds(self):
        self.assertEqual(self._run("en-US|754\n"), ("en-US", 754))

    def test_na_language_and_na_duration(self):
        self.assertEqual(self._run("NA|NA\n"), ("NA", None))

    def test_live_stream_duration_none(self):
        self.assertEqual(self._run("en|None\n"), ("en", None))

    def test_zero_duration_is_not_recorded(self):
        self.assertEqual(self._run("en|0\n"), ("en", None))

    def test_empty_output_is_a_failed_lookup(self):
        self.assertIsNone(self._run("\n"))

    def test_negative_duration_rejected(self):
        self.assertEqual(self._run("en|-5\n"), ("en", None))


class TestVerifyStoresDuration(unittest.TestCase):
    def test_duration_saved_from_the_same_call(self):
        conn = _conn()
        try:
            _seed(conn, "2026-11-30", [("vidEn", "How to Fix a Leak")])
            cfg = config.Config(filters=config.FiltersConfig(languages=["en"]))
            with patch.object(lang, "ytdlp_path", return_value="/usr/bin/yt-dlp"):
                with patch.object(
                    lang, "detect", return_value=lang.Lookup(lang.OK, "en-US", 754)
                ):
                    cli._verify_served(conn, cfg, "2026-11-30")
            row = conn.execute(
                "SELECT duration_s FROM videos WHERE video_id='vidEn'"
            ).fetchone()
            self.assertEqual(row["duration_s"], 754)
        finally:
            conn.close()


class TestDetectMetaFailures(unittest.TestCase):
    def _call(self, **kw):
        with patch.object(lang, "ytdlp_path", return_value="/usr/bin/yt-dlp"):
            with patch("freshfeed.lang.subprocess.run", **kw) as run:
                return lang.detect_meta("x")

    def test_nonzero_exit_is_a_failed_lookup(self):
        import subprocess

        done = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="")
        self.assertIsNone(self._call(return_value=done))

    def test_timeout_is_a_failed_lookup(self):
        import subprocess

        self.assertIsNone(self._call(side_effect=subprocess.TimeoutExpired("x", 1)))

    def test_missing_binary_is_a_failed_lookup(self):
        self.assertIsNone(self._call(side_effect=FileNotFoundError))

    def test_non_finite_duration_is_dropped(self):
        import subprocess

        for raw in ("inf", "nan", "1e12"):
            done = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=f"en|{raw}\n", stderr=""
            )
            self.assertEqual(self._call(return_value=done), ("en", None), raw)


class TestBlockHandling(unittest.TestCase):
    """A refusal is not "no answer": it stops the batch and sets a cooldown."""

    def setUp(self):
        self.cfg = config.Config(
            filters=config.FiltersConfig(languages=["en", "ar"], verify_delay=0)
        )
        self.day = "2026-11-30"

    def test_block_stops_the_batch_and_sets_a_cooldown(self):
        conn = _conn()
        try:
            _seed(conn, self.day, [("vidA", "One"), ("vidB", "Two"), ("vidC", "Three")])
            answers = iter(
                [lang.Lookup(lang.OK, "en-US", 60), lang.Lookup(lang.BLOCKED)]
            )
            with patch.object(lang, "ytdlp_path", return_value="/usr/bin/yt-dlp"):
                with patch.object(lang, "detect", side_effect=lambda *a, **k: next(answers)):
                    dropped, blocked = cli._verify_served(conn, self.cfg, self.day)
            self.assertTrue(blocked)
            self.assertEqual(dropped, 0)
            # only the successful lookup was cached; the blocked one was not
            cached = conn.execute("SELECT COUNT(*) FROM video_lang").fetchone()[0]
            self.assertEqual(cached, 1)
            self.assertIsNotNone(db.get_rule(conn, "lang_blocked_until"))
        finally:
            conn.close()

    def test_cooldown_skips_lookups_entirely(self):
        conn = _conn()
        try:
            _seed(conn, self.day, [("vidA", "One")])
            db.set_rule(conn, "lang_blocked_until", "2999-01-01T00:00:00+00:00")
            with patch.object(lang, "detect") as detect:
                dropped, blocked = cli._verify_served(conn, self.cfg, self.day)
            self.assertEqual((dropped, blocked), (0, True))
            detect.assert_not_called()
        finally:
            conn.close()

    def test_timeout_is_not_a_block(self):
        conn = _conn()
        try:
            _seed(conn, self.day, [("vidA", "One"), ("vidB", "Two")])
            with patch.object(
                lang, "detect", return_value=lang.Lookup(lang.FAILED)
            ) as detect:
                dropped, blocked = cli._verify_served(conn, self.cfg, self.day)
            self.assertFalse(blocked)
            self.assertEqual(detect.call_count, 2)
            self.assertIsNone(db.get_rule(conn, "lang_blocked_until"))
        finally:
            conn.close()


class TestChannelPrior(unittest.TestCase):
    def test_channel_prior_fills_in_when_the_video_has_no_answer(self):
        conn = _conn()
        try:
            _seed(conn, "2026-11-30", [("vidA", "Some English Looking Title")])
            db.set_channel_lang(conn, "UCvidA", "hi")
            self.assertFalse(
                select.allowed_row(
                    conn, "vidA", "Some English Looking Title", ["en"], "UCvidA"
                )
            )
        finally:
            conn.close()

    def test_contradicting_video_marks_the_channel_mixed(self):
        conn = _conn()
        try:
            _seed(conn, "2026-11-30", [("vidA", "Title")])
            db.set_channel_lang(conn, "UCvidA", "hi")
            db.set_channel_lang(conn, "UCvidA", "en")
            code, mixed = db.channel_lang(conn, "UCvidA")
            self.assertEqual(code, "hi")
            self.assertTrue(mixed)
            # a mixed channel supplies no prior, so the title decides again
            self.assertTrue(select.allowed_row(conn, "vidA", "Title", ["en"], "UCvidA"))
        finally:
            conn.close()

    def test_video_answer_beats_the_channel_prior(self):
        conn = _conn()
        try:
            _seed(conn, "2026-11-30", [("vidA", "Title")])
            db.set_channel_lang(conn, "UCvidA", "hi")
            db.set_video_lang(conn, "vidA", "en")
            self.assertTrue(select.allowed_row(conn, "vidA", "Title", ["en"], "UCvidA"))
        finally:
            conn.close()
