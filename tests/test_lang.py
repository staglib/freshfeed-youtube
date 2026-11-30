"""Language filter tests: script detection, function-word voting, selection hook."""

import unittest
from datetime import datetime, timezone

from freshfeed import bands, config, db, lang, select


class TestClassify(unittest.TestCase):
    def test_english(self):
        for t in [
            "Why Everyone Needs Jensen Huang",
            "The Best Documentary of the Year",
            "How to Fix a Leaking Tap",
            "Tesla Model 3 Review",  # ambiguous -> defaults to English
            "UN Security Council",  # single ambiguous token ("un") must not drop it
            "Novi - A Million Stars (Official Music Video) Vol. 256",
            "Episode 5",
            "",
        ]:
            self.assertEqual(lang.classify(t), "en", t)

    def test_arabic(self):
        for t in ["مراجعة الهاتف الجديد", "كيف تصلح التسرب"]:
            self.assertEqual(lang.classify(t), "ar", t)

    def test_other_latin_languages(self):
        for t in [
            "El Mejor Documental del Año",  # Spanish (el, del)
            "Le Meilleur Documentaire du Monde",  # French (le, du)
            "Der Untergang des Abendlandes",  # German (der, des)
        ]:
            self.assertEqual(lang.classify(t), "other", t)

    def test_other_scripts(self):
        for t in [
            "如何修复漏水",  # Chinese
            "Путин о войне",  # Russian
            "भारत में चुनाव",  # Hindi
            "물이 새는 수도꼭지 수리",  # Korean
        ]:
            self.assertEqual(lang.classify(t), "other", t)


class TestAllowed(unittest.TestCase):
    def test_empty_allows_everything(self):
        self.assertTrue(lang.allowed("El Mejor Documental", []))
        self.assertTrue(lang.allowed("如何修复漏水", None))

    def test_en_ar_allowlist(self):
        langs = ["en", "ar"]
        self.assertTrue(lang.allowed("How to Fix a Leak", langs))
        self.assertTrue(lang.allowed("مراجعة الهاتف", langs))
        self.assertFalse(lang.allowed("El Mejor Documental del Año", langs))
        self.assertFalse(lang.allowed("如何修复漏水", langs))


class TestSelectionFilter(unittest.TestCase):
    def _conn(self):
        conn = db.connect(":memory:")
        db.init(conn)
        return conn

    def _seed(self, conn, now):
        db.upsert_channel(conn, "UCen", name="en", origin="test", active=1)
        db.upsert_video(
            conn,
            "viden",
            "UCen",
            "How to Fix a Leak",
            now.isoformat(),
            0,
            100,
            "rss",
            "longform",
        )
        db.upsert_channel(conn, "UCes", name="es", origin="test", active=1)
        db.upsert_video(
            conn,
            "vides",
            "UCes",
            "El Mejor Documental del Año",
            now.isoformat(),
            0,
            100,
            "rss",
            "longform",
        )

    def test_phase1_candidates_drop_disallowed(self):
        conn = self._conn()
        try:
            now = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
            self._seed(conn, now)
            cfg = config.Config(filters=config.FiltersConfig(languages=["en", "ar"]))
            ids = {
                r["video_id"] for r in select.candidates(conn, cfg, now, "2026-11-30")
            }
            self.assertIn("viden", ids)
            self.assertNotIn("vides", ids)
        finally:
            conn.close()

    def test_bands_candidates_drop_disallowed(self):
        conn = self._conn()
        try:
            now = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
            self._seed(conn, now)
            cfg = config.Config(filters=config.FiltersConfig(languages=["en", "ar"]))
            ids = {r.video_id for r in bands.candidates(conn, cfg, now, "2026-11-30")}
            self.assertIn("viden", ids)
            self.assertNotIn("vides", ids)
        finally:
            conn.close()

    def test_no_filter_keeps_everything(self):
        conn = self._conn()
        try:
            now = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
            self._seed(conn, now)
            cfg = config.Config()  # empty allow-list
            ids = {
                r["video_id"] for r in select.candidates(conn, cfg, now, "2026-11-30")
            }
            self.assertEqual(ids, {"viden", "vides"})
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
