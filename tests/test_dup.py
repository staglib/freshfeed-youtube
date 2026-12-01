"""Near-duplicate detection: the pairs it must catch, and the ones it must not."""

import unittest

from freshfeed import bands, dup

# Real titles from the 2026-11-30 feed.
POP_A = "Pop!_OS 26.04 Has Landed! COSMIC Changes Everything 🚀"
POP_B = "Pop!_OS 26.04 LTS Is Finally Here: Everything You Need To Know!"
ZOM_A = "You're Spawning Wrong In Project Zomboid B42"
ZOM_B = "Top 100 Project Zomboid WTF & Funny Moments! #87"
KING_A = "Jungle | Veteran | Kingdom Rush Frontiers"
KING_B = "Kingdom Rush 6 Dwarven Culverin"
TRUMP_A = "Donald Trump’s Thanksgiving post is his CRAZIEST yet"
TRUMP_B = "Everything Donald Trump touches falls apart! #trump #donaldtrump"
CAFE_A = "Internet Cafe Tycoon (Roblox)"
CAFE_B = "Internet Cafe 98 Ep1: A First Look and a 26.4k Dial-Up Modem"
COOK_A = "How Chefs Clean & Cook A Giant Lobster From Scratch"
COOK_B = "Cook Once, Eat All Month! BIG Freezer Cooking Day From Scratch"
REST_A = "ASMR Car Restoration | 90-Year-Old 1936 Stout Scarab Found in an Abandoned Airship Hangar"
REST_B = (
    "From Scrap to Like New! Amazing Truck Chassis Restoration | Heavy Truck Repair"
)

# Pairs the earlier versions wrongly merged.
NOISE_A = "Float Card Review for 2025: What You Need to Know!"
NOISE_B = "Pop!_OS 26.04 LTS Is Finally Here: Everything You Need To Know!"
NOISE_C = "Things that Ruin Your Workshop Projects (and how to avoid them)"
NOISE_D = "How to Ruin Your Life at 16"

NOISE = [
    "How To Make Turducken",
    "How to Connect Claude AI to Roblox Studio & Make Viral Games (FREE)",
    "Can Linux Mint Beat CachyOS on its Home Turf in 2026",
    'How to Beat THE EVIL DOPPLEGANGER in "Other Mommy"',
    "Ubuntu Desktop Setup for Beginners",
    "VMware Fusion vs Parallels Desktop (2026): Is Parallels Still Worth $100 a Year?",
]


def _index(titles):
    return dup.Index(titles)


class TestNamed(unittest.TestCase):
    def test_version_token_survives(self):
        self.assertIn("26.04", dup.named(POP_A))

    def test_first_word_alone_is_not_a_name(self):
        # "How" at the start of a sentence must not count as a proper noun
        self.assertNotIn("how", dup.named("How to Make Turducken"))

    def test_mid_sentence_capital_counts(self):
        self.assertIn("zomboid", dup.named("Top 100 Project Zomboid WTF"))


class TestPairs(unittest.TestCase):
    def setUp(self):
        self.titles = [
            POP_A,
            POP_B,
            ZOM_A,
            ZOM_B,
            KING_A,
            KING_B,
            TRUMP_A,
            TRUMP_B,
            CAFE_A,
            CAFE_B,
            COOK_A,
            COOK_B,
            REST_A,
            REST_B,
        ]
        self.index = _index(self.titles + NOISE)
        self.rules = dup.Rules().scaled(len(self.titles) + len(NOISE))

    def test_known_duplicates_are_caught(self):
        for a, b in (
            (POP_A, POP_B),
            (ZOM_A, ZOM_B),
            (KING_A, KING_B),
            (TRUMP_A, TRUMP_B),
            (CAFE_A, CAFE_B),
        ):
            self.assertTrue(self.index.is_duplicate(a, b, self.rules), (a, b))

    def test_phrase_noise_is_not_a_duplicate(self):
        for a, b in (
            (NOISE_A, NOISE_B),  # "you need to know"
            (NOISE_C, NOISE_D),  # "ruin"
            (NOISE[0], NOISE[1]),  # "make"
            (NOISE[4], NOISE[5]),  # "desktop"
        ):
            self.assertFalse(self.index.is_duplicate(a, b, self.rules), (a, b))

    def test_genre_pair_is_a_theme_not_a_duplicate(self):
        self.assertFalse(self.index.is_duplicate(COOK_A, COOK_B, self.rules))
        self.assertGreaterEqual(
            len(self.index.shared_content(COOK_A, COOK_B, self.rules.theme_df_max)),
            self.rules.theme_shared,
        )
        self.assertFalse(self.index.is_duplicate(REST_A, REST_B, self.rules))


class TestGuard(unittest.TestCase):
    def setUp(self):
        self.index = _index(
            [POP_A, POP_B, ZOM_A, ZOM_B, COOK_A, COOK_B, REST_A, REST_B] + NOISE
        )
        self.rules = dup.Rules(theme_cap=2).scaled(8 + len(NOISE))

    def _guard(self):
        return dup.Guard(self.index, self.rules)

    def test_second_duplicate_is_refused(self):
        g = self._guard()
        self.assertIsNone(g.check(POP_A))
        g.add(POP_A)
        reason = g.check(POP_B)
        self.assertIsNotNone(reason)
        self.assertTrue(reason.startswith("duplicate:"))

    def test_theme_cap_allows_two_then_refuses(self):
        g = self._guard()
        for title in (COOK_A, COOK_B):
            self.assertIsNone(g.check(title), title)
            g.add(title)
        # a third cooking-from-scratch item is over the cap, even though it is
        # not a duplicate of either: they share content words, not a subject
        self.assertIsNotNone(g.check("Cooking From Scratch: Weeknight Soup"))

    def test_unrelated_titles_pass(self):
        g = self._guard()
        g.add(POP_A)
        self.assertIsNone(g.check("A Documentary About Roman Aqueducts"))


class TestCrossDay(unittest.TestCase):
    def test_repeat_of_a_recent_day_is_flagged(self):
        served = [POP_A, COOK_A]
        cands = [POP_B, "A Documentary About Roman Aqueducts"]
        rules = dup.Rules().scaled(len(served) + len(cands))
        index = dup.Index(cands + served)
        hits = dup.cross_day(served, cands, rules, index=index)
        self.assertEqual(hits[0], POP_A)
        self.assertIsNone(hits[1])

    def test_theme_is_not_a_cross_day_duplicate(self):
        served = [COOK_A]
        cands = [COOK_B]
        rules = dup.Rules().scaled(2)
        index = dup.Index(cands + served)
        hits = dup.cross_day(served, cands, rules, index=index)
        self.assertIsNone(hits[0])

    def test_no_served_titles(self):
        self.assertEqual(dup.cross_day([], ["x"], dup.Rules()), [None])



class TestReviewRegressions(unittest.TestCase):
    """Fixes from the 2026-11-30 review of the dark gate."""

    def test_guard_honours_theme_df_min(self):
        # "closer look" appears in only two titles; with theme_df_min=3 it must
        # not cluster them. The guard previously used min_df=1 here.
        titles = [
            "ASMR Let Me Take a Closer Look at Your Face | Skin Exam RP",
            "FORD GT41 (LMDh Hypercar) - CLOSER LOOK",
        ] + [f"Unrelated Title Number {i} About Geography" for i in range(10)]
        index = dup.Index(titles)
        rules = dup.Rules(theme_df_min=3).scaled(len(titles))
        guard = dup.Guard(index, rules)
        guard.add(titles[0])
        self.assertIsNone(guard.check(titles[1]))

    def test_shouting_titles_do_not_make_every_word_a_name(self):
        self.assertEqual(dup.named("CHAOS IN EERIE COUNTRY"), set())
        self.assertIn("26.04", dup.named("CHAOS 26.04 EDITION"))

    def test_rules_defaults_match_the_shipped_config(self):
        from freshfeed import config

        shipped = config.DupConfig()
        rules = dup.Rules()
        self.assertEqual(rules.cosine, shipped.cosine)
        self.assertEqual(rules.trigram, shipped.trigram)
        self.assertEqual(rules.theme_cap, shipped.theme_cap)



class _Corpus:
    def affinity(self, title):
        return 0.0


class TestEnabledGate(unittest.TestCase):
    """With the gate on, the day really loses the duplicate."""

    def test_enabled_gate_refuses_the_second_pop_os(self):
        import sqlite3
        from datetime import datetime, timezone

        from freshfeed import config, db

        conn = db.connect(":memory:")
        db.init(conn)
        now = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
        published = (now - __import__("datetime").timedelta(days=1)).isoformat()
        for i, (vid, cid, title) in enumerate(
            (
                ("v1", "UC1", "Pop!_OS 26.04 Has Landed! COSMIC Changes Everything"),
                ("v2", "UC2", "Pop!_OS 26.04 LTS Is Finally Here: Everything You Need To Know!"),
                ("v3", "UC3", "A Documentary About Roman Aqueducts"),
            )
        ):
            db.upsert_channel(conn, cid, name=cid, origin="test", active=1)
            db.upsert_video(conn, vid, cid, title, published, 0, 100, "rss")
        conn.commit()
        cfg = config.Config(
            target_items=2,
            bands=config.BandsConfig(discovery_floor=0),
            dup=config.DupConfig(enabled=True),
        )
        sel = bands.select(conn, cfg, _Corpus(), now=now, day="2026-11-30")
        ids = {p.video_id for p in sel.items}
        conn.close()
        # one of the two Pop!_OS items survives, not both
        self.assertEqual(len(ids & {"v1", "v2"}), 1)
        self.assertIn("v3", ids)

if __name__ == "__main__":
    unittest.main()


class TestRaritySource(unittest.TestCase):
    """Rarity must be counted against the day's feed, not the whole pool.

    Regression: with 2,400 candidates, "26.04" appeared 10 times and "rush" 51,
    so the filter went blind to the exact repeats the owner reported.
    """

    def test_pool_rarity_hides_a_real_duplicate(self):
        pool = [
            f"Pop!_OS 26.04 build {i} notes" for i in range(12)
        ] + ["Two settled subjects entirely elsewhere"]
        index = dup.Index(pool)
        a = "Pop!_OS 26.04 COSMIC Desktop | Amazing Updates"
        b = "Pop!_OS 26.04 LTS Is Finally Here: Everything You Need To Know!"
        # counted over the pool, 26.04 is not rare enough
        self.assertIsNone(index.shared_named(a, b, 8))

    def test_feed_rarity_finds_it(self):
        pool = [f"Pop!_OS 26.04 build {i} notes" for i in range(12)]
        index = dup.Index(pool)
        served_df = {"26.04": 2, "pop!_os": 2}
        a = "Pop!_OS 26.04 COSMIC Desktop | Amazing Updates"
        b = "Pop!_OS 26.04 LTS Is Finally Here: Everything You Need To Know!"
        self.assertEqual(index.shared_named(a, b, 8, served_df), "26.04")

    def test_guard_uses_the_supplied_df(self):
        pool = [f"Kingdom Rush 6 level {i} guide" for i in range(12)]
        index = dup.Index(pool)
        guard = dup.Guard(index, dup.Rules(), df={"rush": 3, "kingdom": 3})
        guard.add("Kingdom Rush 6 Dwarven Culverin")
        reason = guard.check("Kingdom Rush 6 Genesis Part 6: SUN RAY!!")
        self.assertTrue(reason and reason.startswith("duplicate:"), reason)


class TestScaledCutOffs(unittest.TestCase):
    """scaled() must not overwrite a cut-off the caller calibrated."""

    def test_explicit_cut_offs_survive_scaling(self):
        rules = dup.Rules().scaled(2400, dup_df_max=8, theme_df_max=46)
        self.assertEqual(rules.dup_df_max, 8)
        self.assertEqual(rules.theme_df_max, 46)

    def test_omitted_cut_offs_still_scale_with_the_pool(self):
        rules = dup.Rules().scaled(2400)
        self.assertEqual(rules.dup_df_max, max(8, round(0.001 * 2400)))
        self.assertEqual(rules.theme_df_max, max(50, round(0.01 * 2400)))
