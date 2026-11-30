"""Page rendering: progressive enhancement, escaping, and the new context fields."""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from freshfeed import db, render, select

NOW = datetime(2026, 11, 30, 14, 0, tzinfo=timezone.utc)


def _pick(**kw):
    base = dict(
        video_id="vid00000001",
        channel_id="UC1",
        channel_name="Some Channel",
        title="A Title",
        published_at="2026-11-30T10:00:00+00:00",
        views=1234,
        bucket="longform",
        pool="A",
    )
    base.update(kw)
    return select.Pick(**base)


def _render(items, conn=None):
    conn = conn or db.connect(":memory:")
    if (
        conn.execute("SELECT name FROM sqlite_master WHERE name='runs'").fetchone()
        is None
    ):
        db.init(conn)
    sel = select.Selection(items=items)
    sel.pool_a_used = len(items)
    out = Path(tempfile.mkdtemp()) / "today.html"
    render.render_html(conn, sel, out, NOW)
    return out.read_text(encoding="utf-8")


class TestBaseline(unittest.TestCase):
    def test_renders_without_javascript(self):
        doc = _render([_pick()])
        self.assertIn('class="nojs"', doc)
        self.assertIn('id="feed"', doc)
        # the clean link lives in data-url (copy/m3u); the anchors autoplay
        self.assertIn('data-url="https://youtu.be/vid00000001"', doc)
        self.assertIn('target="_blank"', doc)
        # controls are in the HTML but hidden until the script runs
        self.assertIn('class="controls js-only"', doc)
        self.assertIn(".js-only { display: none; }", doc)

    def test_titles_and_attributes_are_escaped(self):
        doc = _render([_pick(title='<b>x</b> & "quoted"', channel_name="<i>chan</i>")])
        self.assertIn("&lt;b&gt;x&lt;/b&gt; &amp;", doc)
        self.assertIn("&lt;i&gt;chan&lt;/i&gt;", doc)
        self.assertNotIn("<b>x</b>", doc)

    def test_javascript_does_not_use_innerHTML(self):
        self.assertNotIn("innerHTML", render.JS)
        self.assertIn("textContent", render.JS)


class TestContext(unittest.TestCase):
    def test_duration_badge_and_runtime(self):
        doc = _render(
            [
                _pick(video_id="vid00000001", duration_s=754),
                _pick(video_id="vid00000002", duration_s=3600),
            ]
        )
        self.assertIn('<span class="dur">12:34</span>', doc)
        self.assertIn("1 h 12 min", doc)
        # full coverage is stated without a "x/y timed" qualifier
        self.assertNotIn("timed", doc)

    def test_runtime_reports_partial_coverage(self):
        doc = _render(
            [
                _pick(video_id="vid00000001", duration_s=600),
                _pick(video_id="vid00000002", duration_s=None),
            ]
        )
        self.assertIn("known (1/2 timed)", doc)

    def test_language_chip_only_when_verified(self):
        with_lang = _render([_pick(lang="en")])
        self.assertIn('class="chip lang"', with_lang)
        without = _render([_pick(lang=None)])
        self.assertNotIn('class="chip lang"', without)

    def test_history_label_says_imported(self):
        doc = _render(
            [
                _pick(
                    channel_watch_count=3,
                    channel_last_watched_at="2026-10-20T10:00:00+00:00",
                )
            ]
        )
        self.assertIn("imported history: watched 3", doc)
        self.assertIn("1d", doc)  # 41 days -> "41d", substring safe

    def test_no_history(self):
        doc = _render([_pick(channel_watch_count=0)])
        self.assertIn("imported history: none", doc)

    def test_affinity_is_labelled_as_similarity(self):
        doc = _render([_pick(affinity=0.62, band="depth", source="rss")])
        self.assertIn("match 0.62", doc)
        self.assertIn("not a probability", doc)
        self.assertIn(">depth<", doc)
        self.assertIn(">rss<", doc)

    def test_grid_hooks_present(self):
        doc = _render([_pick()])
        self.assertIn('id="view"', doc)
        self.assertIn('aria-pressed="false"', doc)
        self.assertIn('body[data-view="grid"]', doc)
        self.assertIn('data-view="list"', doc)


class TestJson(unittest.TestCase):
    def test_new_fields_serialised(self):
        sel = select.Selection(
            items=[_pick(duration_s=754, lang="en", band="depth", source="rss")]
        )
        out = Path(tempfile.mkdtemp()) / "latest.json"
        render.render_json(sel, out, NOW)
        item = json.loads(out.read_text())["items"][0]
        self.assertEqual(item["duration_s"], 754)
        self.assertEqual(item["lang"], "en")
        self.assertEqual(item["band"], "depth")
        self.assertEqual(item["source"], "rss")


class TestPicksForDayContext(unittest.TestCase):
    def test_picks_carry_context_columns(self):
        conn = db.connect(":memory:")
        db.init(conn)
        try:
            db.upsert_channel(
                conn, "UC1", name="Chan", origin="test", active=1, subscribed=0
            )
            conn.execute(
                "UPDATE channels SET watch_count=7, last_watched_at=? WHERE channel_id=?",
                ("2026-10-01T00:00:00+00:00", "UC1"),
            )
            db.upsert_video(conn, "vid00000001", "UC1", "T", None, 0, 100, "rss")
            conn.execute(
                "UPDATE videos SET served_on=?, served_pool='A', band='depth', "
                "affinity=0.5, duration_s=300 WHERE video_id=?",
                ("2026-11-30", "vid00000001"),
            )
            db.set_video_lang(conn, "vid00000001", "en")
            conn.commit()
            picks = select.picks_for_day(conn, "2026-11-30")
            self.assertEqual(len(picks), 1)
            p = picks[0]
            self.assertEqual(p.band, "depth")
            self.assertEqual(p.duration_s, 300)
            self.assertEqual(p.lang, "en")
            self.assertEqual(p.channel_watch_count, 7)
            self.assertEqual(p.affinity, 0.5)
        finally:
            conn.close()



class TestMergeWarnings(unittest.TestCase):
    def test_same_kind_is_replaced_not_duplicated(self):
        from freshfeed import cli

        conn = db.connect(":memory:")
        db.init(conn)
        try:
            cli._merge_warnings(conn, "2026-11-30", ["discovery floor partial: 6/10"])
            cli._merge_warnings(conn, "2026-11-30", ["discovery floor partial: 1/10"])
            stored = json.loads(db.get_rule(conn, "warn:2026-11-30", "[]"))
            self.assertEqual(stored, ["discovery floor partial: 1/10"])
            cli._merge_warnings(conn, "2026-11-30", ["pool A short: 3/5"])
            stored = json.loads(db.get_rule(conn, "warn:2026-11-30", "[]"))
            self.assertEqual(len(stored), 2)
            self.assertIn("pool A short: 3/5", stored)
        finally:
            conn.close()


class TestFilterCss(unittest.TestCase):
    def test_hidden_rule_beats_author_display(self):
        # Regression: li { display: flex } overrode [hidden], so filtering only
        # changed the count and left every card visible.
        self.assertIn("[hidden] { display: none !important; }", render.CSS)

    def test_keyboard_guard_skips_focused_controls(self):
        self.assertIn('closest("button, a, summary")', render.JS)

    def test_active_row_cleared_when_filtered_away(self):
        self.assertIn("items[active].hidden", render.JS)


class TestMergeWarningsNoColon(unittest.TestCase):
    def test_first_word_is_the_kind(self):
        from freshfeed import cli

        conn = db.connect(":memory:")
        db.init(conn)
        try:
            cli._merge_warnings(conn, "2026-11-30", ["only 47/50 items available"])
            cli._merge_warnings(conn, "2026-11-30", ["only 49/50 items available"])
            stored = json.loads(db.get_rule(conn, "warn:2026-11-30", "[]"))
            self.assertEqual(stored, ["only 49/50 items available"])
        finally:
            conn.close()


class TestSettingsPanel(unittest.TestCase):
    def test_panel_exists_with_every_exposed_knob(self):
        doc = _render([_pick()])
        self.assertIn('id="settings"', doc)
        for name in (
            "general.target_items",
            "general.max_per_channel",
            "bands.depth",
            "bands.adjacent",
            "bands.novel",
            "bands.discovery_floor",
            "bands.depth_clamp",
        ):
            self.assertIn(f'data-knob="{name}"', doc, name)
        self.assertIn('id="knob-status"', doc)

    def test_panel_is_js_only_and_wired_to_the_api(self):
        self.assertIn("#settings", render.CSS)
        self.assertIn('"/api/knob"', render.JS)
        self.assertIn('"/api/knobs"', render.JS)


class TestVoteUi(unittest.TestCase):
    def test_vote_buttons_exist_and_are_js_only(self):
        doc = _render([_pick()])
        self.assertEqual(doc.count('data-vote="up"'), 1)
        self.assertEqual(doc.count('data-vote="down"'), 1)
        self.assertIn('class="vote js-only"', doc)

    def test_item_carries_the_video_id_and_a_visible_status_slot(self):
        doc = _render([_pick()])
        self.assertIn('data-video="vid00000001"', doc)
        self.assertIn("data-vote-status", doc)
        self.assertIn('id="vote-live"', doc)
        self.assertIn('id="vote-error"', doc)

    def test_a_file_copy_is_told_why_votes_are_off(self):
        doc = _render([_pick()])
        self.assertIn('id="vote-hint"', doc)
        self.assertIn("Votes are off", doc)
        # the hint only appears when there is no server token
        self.assertIn("document.body.dataset.feedbackToken", render.JS)
        self.assertIn('note.hidden = false', render.JS)


class TestPlayLinks(unittest.TestCase):
    """One click must start playback: every anchor carries autoplay."""

    PLAY = 'href="https://www.youtube.com/watch?v=vid00000001&amp;autoplay=1"'

    def test_all_three_anchors_autoplay(self):
        doc = _render([_pick()])
        self.assertEqual(doc.count(self.PLAY), 3)  # thumbnail, title, watch
        self.assertEqual(doc.count('rel="noopener noreferrer"'), 3)

    def test_thumbnail_is_a_link(self):
        doc = _render([_pick()])
        # the image sits inside the anchor; the duration badge stays outside it
        self.assertRegex(
            doc, r'<div class="thumb"><a [^>]*autoplay=1[^>]*><img [^>]*></a>'
        )

    def test_clean_url_is_kept_for_copy(self):
        doc = _render([_pick()])
        # the li and the copy button keep the canonical link
        self.assertEqual(doc.count('data-url="https://youtu.be/vid00000001"'), 2)
        self.assertIn('data-url="https://youtu.be/vid00000001">copy link', doc)

    def test_enter_opens_the_anchor_not_the_clean_url(self):
        self.assertIn('querySelector(".title a")', render.JS)
        self.assertNotIn("window.open(items[active].dataset.url", render.JS)

if __name__ == "__main__":
    unittest.main()
