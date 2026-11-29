"""Telemetry sidecar tests: state machine, CDP framing, id extraction, port.

Groups 14-16 of the proposal's test plan.  No network, no app, no writes outside
``tmp``/in-memory databases.
"""

import json
import tempfile
import unittest
from pathlib import Path

from freshfeed import cdp, config, db, telemetry

VID = "AAAAAAAAAAA"


def _s(t, d=600.0, p=False, e=False, r=4, id=VID, title=None):
    return {"t": t, "d": d, "p": p, "e": e, "r": r, "id": id, "title": title}


def new_conn():
    conn = db.connect(":memory:")
    db.init(conn)
    return conn


def _no_path(*_a, **_k):
    raise AssertionError("find_port(port=...) must not touch the filesystem")


class TestStateMachine(unittest.TestCase):
    def test_straight_play(self):
        tr = telemetry.SessionTracker(min_session_s=5)
        tr.feed(0.0, _s(t=0.0))
        for i in range(1, 11):
            tr.feed(float(i), _s(t=float(i)))
        s = tr.flush()
        self.assertEqual(s.video_id, VID)
        self.assertEqual(s.played_s, 10.0)
        self.assertEqual(s.coverage_s, 10.0)
        self.assertEqual(s.seeks, 0)
        self.assertEqual(s.pauses, 0)
        self.assertEqual(s.completed, 0)
        self.assertAlmostEqual(s.attention, 10.0 / 600.0)

    def test_long_pause_session_survives(self):
        tr = telemetry.SessionTracker(min_session_s=5)
        tr.feed(0.0, _s(t=0.0))
        for i in range(1, 11):
            tr.feed(float(i), _s(t=float(i)))  # played 10
        tr.feed(11.0, _s(t=10.0, p=True))  # pause -> pauses += 1
        tr.feed(251.0, _s(t=10.0, p=True))  # 4-minute pause
        tr.feed(252.0, _s(t=10.0, p=False))  # resume (no advance yet)
        for i in range(1, 11):
            tr.feed(252.0 + i, _s(t=10.0 + i))  # played 20
        s = tr.flush()
        self.assertEqual(s.played_s, 20.0)
        self.assertEqual(s.coverage_s, 20.0)
        self.assertEqual(s.pauses, 1)
        self.assertEqual(s.seeks, 0)

    def test_seek_through_coverage_excludes_skip(self):
        tr = telemetry.SessionTracker(min_session_s=5)
        tr.feed(0.0, _s(t=0.0))
        for i in range(1, 6):
            tr.feed(float(i), _s(t=float(i)))  # played 5, interval [0,5]
        tr.feed(6.0, _s(t=60.0))  # position jump 5 -> 60: a seek
        for i in range(1, 6):
            tr.feed(6.0 + i, _s(t=60.0 + i))  # played 10, interval [60,65]
        s = tr.flush()
        self.assertEqual(s.played_s, 10.0)
        self.assertEqual(s.coverage_s, 10.0)  # the 55 s skip adds nothing
        self.assertEqual(s.seeks, 1)
        self.assertEqual(s.max_pos_s, 65.0)

    def test_rewatch_played_twice_coverage(self):
        tr = telemetry.SessionTracker(min_session_s=5)
        tr.feed(0.0, _s(t=0.0))
        for i in range(1, 21):
            tr.feed(float(i), _s(t=float(i)))  # 0 -> 20
        tr.feed(21.0, _s(t=0.0))  # rewind: |dt| = 20 -> seek
        for i in range(1, 21):
            tr.feed(21.0 + i, _s(t=float(i)))  # 0 -> 20 again
        s = tr.flush()
        self.assertEqual(s.played_s, 40.0)
        self.assertEqual(s.coverage_s, 20.0)  # played 2x coverage
        self.assertEqual(s.seeks, 1)

    def test_completion_by_max_position(self):
        tr = telemetry.SessionTracker(min_session_s=5)
        tr.feed(0.0, _s(t=0.0, d=20.0))
        for i in range(1, 20):
            tr.feed(float(i), _s(t=float(i), d=20.0))  # to t=19 >= 0.95*20
        s = tr.flush()
        self.assertEqual(s.completed, 1)
        self.assertEqual(s.played_s, 19.0)

    def test_completion_by_ended(self):
        tr = telemetry.SessionTracker(min_session_s=5)
        tr.feed(0.0, _s(t=0.0, d=20.0))
        for i in range(1, 6):
            tr.feed(float(i), _s(t=float(i), d=20.0))  # play 0 -> 5
        tr.feed(6.0, _s(t=5.0, d=20.0, e=True))  # ends early
        s = tr.flush()
        self.assertEqual(s.completed, 1)
        self.assertEqual(s.played_s, 5.0)

    def test_abandon_no_advance_flushes(self):
        tr = telemetry.SessionTracker(min_session_s=5)
        tr.feed(0.0, _s(t=0.0))
        for i in range(1, 11):
            tr.feed(float(i), _s(t=float(i)))  # played 10, last advance at t=10
        flushed = []
        for i in range(11, 41):
            flushed += tr.feed(float(i), _s(t=10.0))  # idle while playing
        self.assertEqual(len(flushed), 1)
        self.assertEqual(flushed[0].played_s, 10.0)
        self.assertEqual(flushed[0].coverage_s, 10.0)
        self.assertEqual(flushed[0].completed, 0)
        self.assertIsNone(tr.current_id)

    def test_sub_min_session_discarded(self):
        tr = telemetry.SessionTracker(min_session_s=5)
        tr.feed(0.0, _s(t=0.0))
        for i in range(1, 4):
            tr.feed(float(i), _s(t=float(i)))  # played 3 < 5
        self.assertIsNone(tr.flush())

    def test_reopen_after_flush(self):
        tr = telemetry.SessionTracker(min_session_s=5)
        tr.feed(0.0, _s(t=0.0))
        for i in range(1, 11):
            tr.feed(float(i), _s(t=float(i)))
        first = tr.flush()
        self.assertEqual(first.video_id, VID)
        self.assertEqual(first.played_s, 10.0)
        # the same id plays again after the flush -> a NEW session
        tr.feed(100.0, _s(t=0.0))
        for i in range(1, 11):
            tr.feed(100.0 + i, _s(t=float(i)))
        second = tr.flush()
        self.assertEqual(second.video_id, VID)
        self.assertEqual(second.played_s, 10.0)
        self.assertNotEqual(first.started_at, second.started_at)

    def test_buffering_stall_does_not_split(self):
        tr = telemetry.SessionTracker(min_session_s=5)
        tr.feed(0.0, _s(t=0.0, r=4))
        for i in range(1, 11):
            tr.feed(float(i), _s(t=float(i), r=4))  # played 10
        flushed = []
        for i in range(11, 51):
            flushed += tr.feed(float(i), _s(t=10.0, r=2))  # 40 s of buffering
        self.assertEqual(flushed, [])
        for i in range(1, 11):
            tr.feed(50.0 + i, _s(t=10.0 + i, r=4))  # played 20
        s = tr.flush()
        self.assertEqual(s.played_s, 20.0)
        self.assertEqual(s.coverage_s, 20.0)


class FakeSocket:
    def __init__(self):
        self._in = bytearray()
        self.outbound = bytearray()
        self.closed = False
        self.timeout = None

    def recv(self, n):
        if not self._in:
            return b""
        out = bytes(self._in[:n])
        del self._in[:n]
        return out

    def sendall(self, data):
        self.outbound += data

    def settimeout(self, t):
        self.timeout = t

    def close(self):
        self.closed = True

    def feed(self, data):
        self._in += data


class TestCdpFraming(unittest.TestCase):
    def test_outbound_masked(self):
        frame = cdp.encode_frame(cdp.OP_TEXT, b"hello", mask=True)
        self.assertTrue(frame[1] & 0x80)  # MASK bit set
        op, payload, fin = cdp.decode_frame(frame)
        self.assertEqual(op, cdp.OP_TEXT)
        self.assertEqual(payload, b"hello")
        self.assertTrue(fin)

    def test_inbound_unmasked(self):
        frame = cdp.encode_frame(cdp.OP_TEXT, b"{}", mask=False)
        self.assertFalse(frame[1] & 0x80)  # server frames are unmasked
        op, payload, fin = cdp.decode_frame(frame)
        self.assertEqual(payload, b"{}")

    def test_length_encodings(self):
        for n, marker in [(0, 0), (125, 125), (126, 126), (65535, 126), (65536, 127)]:
            payload = b"x" * n
            frame = cdp.encode_frame(cdp.OP_TEXT, payload, mask=False)
            self.assertEqual(frame[1] & 0x7F, marker, f"n={n}")
            op, out, fin = cdp.decode_frame(frame)
            self.assertEqual(op, cdp.OP_TEXT)
            self.assertEqual(out, payload)

    def test_ping_pong(self):
        sock = FakeSocket()
        client = cdp.CDP(sock)
        sock.feed(cdp.encode_frame(cdp.OP_PING, b"hi", mask=False))
        sock.feed(
            cdp.encode_frame(cdp.OP_TEXT, b'{"id":1,"result":{"ok":true}}', mask=False)
        )
        msg = client._recv_message()
        self.assertEqual(msg, b'{"id":1,"result":{"ok":true}}')
        frames = list(cdp.iter_frames(bytes(sock.outbound)))
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0][0], cdp.OP_PONG)
        self.assertEqual(frames[0][1], b"hi")

    def test_close_disconnect(self):
        sock = FakeSocket()
        client = cdp.CDP(sock)
        sock.feed(cdp.encode_frame(cdp.OP_CLOSE, b"", mask=False))
        with self.assertRaises(cdp.CDPError):
            client._recv_message()
        self.assertTrue(sock.closed)
        frames = list(cdp.iter_frames(bytes(sock.outbound)))
        self.assertEqual(frames[0][0], cdp.OP_CLOSE)

    def test_call_roundtrip_masked_outbound(self):
        sock = FakeSocket()
        client = cdp.CDP(sock)
        sock.feed(
            cdp.encode_frame(cdp.OP_TEXT, b'{"id":1,"result":{"value":42}}', mask=False)
        )
        result = client.call("Runtime.evaluate", {"expression": "1"})
        self.assertEqual(result, {"value": 42})
        frames = list(cdp.iter_frames(bytes(sock.outbound)))
        self.assertEqual(frames[0][0], cdp.OP_TEXT)
        self.assertTrue(bytes(sock.outbound)[1] & 0x80)  # masked outbound
        req = json.loads(frames[0][1].decode())
        self.assertEqual(req["method"], "Runtime.evaluate")
        self.assertEqual(req["id"], 1)


class TestIdExtraction(unittest.TestCase):
    def test_valid_hash(self):
        self.assertEqual(
            telemetry.extract_video_id("#/watch/dQw4w9WgXcQ"), "dQw4w9WgXcQ"
        )

    def test_invalid_hash(self):
        self.assertIsNone(telemetry.extract_video_id("#/shorts/dQw4w9WgXcQ"))
        self.assertIsNone(telemetry.extract_video_id("#/"))
        self.assertIsNone(telemetry.extract_video_id(""))
        self.assertIsNone(telemetry.extract_video_id(None))

    def test_title_fallback(self):
        probe = {
            "t": 1.0,
            "d": 10.0,
            "p": False,
            "e": False,
            "r": 4,
            "hash": "#/home",
            "title": "My Video",
        }
        s = telemetry._to_sample(probe)
        self.assertIsNone(s["id"])
        self.assertEqual(s["title"], "My Video")

    def test_null_id_increments_counter_and_persists(self):
        conn = new_conn()
        try:
            cfg = config.Config()
            tr = telemetry.SessionTracker(min_session_s=5)
            tr.feed(0.0, _s(t=0.0, id=None, title="Some Video"))
            for i in range(1, 11):
                tr.feed(float(i), _s(t=float(i), id=None, title="Some Video"))
            session = tr.flush()
            self.assertIsNotNone(session)
            telemetry.persist_session(conn, session, cfg)
            self.assertEqual(db.get_rule(conn, "telemetry_id_miss"), "1")
            row = conn.execute("SELECT * FROM watch_sessions").fetchone()
            self.assertIsNone(row["video_id"])
            self.assertEqual(row["played_s"], 10.0)
        finally:
            conn.close()


class TestPersistWatched(unittest.TestCase):
    def test_counts_as_watched(self):
        conn = new_conn()
        try:
            cfg = config.Config()
            tr = telemetry.SessionTracker(min_session_s=5)
            tr.feed(0.0, _s(t=0.0, d=100.0))
            for i in range(1, 41):
                tr.feed(float(i), _s(t=float(i), d=100.0))  # coverage 40
            session = tr.flush()
            telemetry.persist_session(conn, session, cfg)
            row = conn.execute(
                "SELECT * FROM watched WHERE video_id=?", (VID,)
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["origin"], "telemetry")
        finally:
            conn.close()


class TestDbSessions(unittest.TestCase):
    def test_schema_idempotent_and_helpers(self):
        conn = new_conn()
        try:
            db.init(conn)  # second run must be a no-op
            tables = {
                r["name"]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            self.assertIn("watch_sessions", tables)
            rid = db.add_session(
                conn,
                VID,
                "2026-11-29T00:00:00+00:00",
                "2026-11-29T00:10:00+00:00",
                600.0,
                120.0,
                120.0,
                120.0,
                0,
                1,
                0,
            )
            self.assertIsNotNone(rid)
            rows = db.sessions_since(conn, "2026-11-29T00:00:00+00:00")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["video_id"], VID)
            self.assertEqual(rows[0]["pauses"], 1)
            self.assertEqual(db.sessions_since(conn, "2026-11-30T00:00:00+00:00"), [])
        finally:
            conn.close()


class TestFindPort(unittest.TestCase):
    def test_reads_port_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "DevToolsActivePort").write_text("9222\n/devtools/browser/abc-def\n")
            self.assertEqual(telemetry.find_port(user_data_dir=d), 9222)

    def test_missing_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(telemetry.find_port(user_data_dir=Path(tmp)))

    def test_port_override_short_circuits_filesystem(self):
        # Regression: the override must be used verbatim and never touch the
        # filesystem (the old positional signature fed it into Path()).
        orig_path = telemetry.Path
        telemetry.Path = _no_path
        try:
            self.assertEqual(telemetry.find_port(port=7777), 7777)
        finally:
            telemetry.Path = orig_path

    def test_no_port_missing_default_dir_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            orig = telemetry.DEFAULT_USER_DATA_DIR
            telemetry.DEFAULT_USER_DATA_DIR = str(Path(tmp) / "absent")
            try:
                self.assertIsNone(telemetry.find_port())
            finally:
                telemetry.DEFAULT_USER_DATA_DIR = orig

    def test_default_dir_via_monkeypatched_const(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "DevToolsActivePort").write_text("9222\n/devtools/browser/abc-def\n")
            orig = telemetry.DEFAULT_USER_DATA_DIR
            telemetry.DEFAULT_USER_DATA_DIR = str(d)
            try:
                self.assertEqual(telemetry.find_port(), 9222)
            finally:
                telemetry.DEFAULT_USER_DATA_DIR = orig

    def test_positional_arguments_rejected(self):
        # The keyword-only signature makes the original positional misuse
        # (port passed as the first argument) impossible at the call site.
        with self.assertRaises(TypeError):
            telemetry.find_port(7777)


if __name__ == "__main__":
    unittest.main()
