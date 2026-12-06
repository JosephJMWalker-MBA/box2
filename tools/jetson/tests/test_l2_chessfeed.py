"""L2 (Issue #11): the ChessHeat feed shows only what ChessHeat recorded.

The two real records are ChessHeat's own viewer outputs (tests/fixtures/chessheat/PROVENANCE.md). The checks:

* every square value BOX 2 colours equals ChessHeat's own aggregate field for that square: nothing is invented
  or recomputed differently;
* side to move only from the FEN; paired records cross-checked; malformed FENs rejected;
* no engine provenance means no evaluation and no colour; missing evidence stays uncoloured;
* freshness: live, stale (never called live), expired, invalid, missing, no folder;
* studies only with a validator and a source, and solutions only after the reveal;
* synthetic fixtures are watermarked; real records never are.
"""
import copy
import json
import os
import shutil
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_chessfeed as cf  # noqa: E402
import box2_layouts as L  # noqa: E402

FX = Path(__file__).parent / "fixtures" / "chessheat"
REAL = json.loads((FX / "real_attribution_startpos.json").read_text())
PAIRED = json.loads((FX / "real_paired_e2e4.json").read_text())
START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


class FenTests(unittest.TestCase):
    def test_start_position(self):
        f = cf.parse_fen(START)
        self.assertEqual(f.side, "white")
        self.assertEqual(f.side_label, "White to move")
        self.assertEqual(len(f.board), 32)
        self.assertEqual(f.board["e1"], "K")
        self.assertFalse(f.legal_checked, "parseable is not legal: python-chess is not installed here")

    def test_black_to_move(self):
        self.assertEqual(cf.parse_fen(PAIRED["resulting_fen"]).side_label, "Black to move")

    def test_malformed_fens_are_rejected(self):
        bad = [
            "",                                                     # empty
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP w KQkq - 0 1",       # seven ranks
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0",  # five fields
            "rnbqkbnr/pppppppp/9/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",  # nine squares
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKKNR w KQkq - 0 1",  # two white kings
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQ1BNR w kq - 0 1",    # no white king
            "Pnbqkbnr/pppppppp/8/8/8/8/1PPPPPPP/RNBQKBNR w KQkq - 0 1",  # pawn on the last rank
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR x KQkq - 0 1",  # side x
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KKkq - 0 1",  # repeated castling right
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq e3 0 1",  # ep on the wrong rank
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - -1 1",  # negative counter
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 0",   # move zero
            "rnbqkbnr/ppppzppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",   # unknown piece
            "QQQQQQQQ/QQQQQQQQ/QQ6/8/8/8/8/K6k w - - 0 1",                # 19 white pieces
        ]
        for fen in bad:
            with self.subTest(fen=fen):
                with self.assertRaises(cf.FeedError):
                    cf.parse_fen(fen)


class RealRecordTests(unittest.TestCase):
    """The real ChessHeat records: BOX 2's values are ChessHeat's own."""

    def test_attribution_record(self):
        r = cf.parse_record(REAL, "real")
        self.assertEqual(r.kind, "attribution")
        self.assertEqual(r.fen.side, "white")
        self.assertEqual(r.engine.text(), "Stockfish 18, 100,000 nodes")
        self.assertEqual((r.baseline.type, r.baseline.value, r.baseline.perspective), ("cp", 47, "white"))
        self.assertFalse(r.synthetic)

    def test_values_equal_chessheats_own_aggregates(self):
        r = cf.parse_record(REAL, "real")
        pairs = {"mean_cp_regret": "mean_cp_regret", "min_cp_regret": "min_cp_regret",
                 "max_cp_regret": "max_cp_regret", "move_count": "move_count", "mean_cp": "mean_cp_outcome",
                 "best_cp": "best_outcome_cp", "worst_cp": "worst_outcome_cp", "mate_count": "mate_outcomes"}
        for metric, field in pairs.items():
            layer = r.layer(metric)
            for sq, attr in REAL["attributions"].items():
                with self.subTest(metric=metric, square=sq):
                    if metric == "mate_count":
                        self.assertEqual(layer[sq], attr[field])
                    else:
                        self.assertAlmostEqual(layer[sq], float(attr[field]), places=9)

    def test_missing_evidence_stays_uncoloured(self):
        r = cf.parse_record(REAL, "real")
        layer = r.layer("mean_cp_regret")
        self.assertEqual(set(layer), set(REAL["attributions"]))
        self.assertNotIn("e5", layer, "a square without evidence is absent, not zero")
        self.assertEqual(r.layer("mean_cp_regret", "capture"), {}, "no captures from the start position")

    def test_role_filter_matches_the_viewer(self):
        r = cf.parse_record(REAL, "real")
        dest = r.layer("move_count", "destination")
        for sq, attr in REAL["attributions"].items():
            n = sum(1 for m in attr["implicated_moves"] if "destination" in m["roles"])
            with self.subTest(square=sq):
                if n:
                    self.assertEqual(dest[sq], n)
                else:
                    self.assertNotIn(sq, dest)

    def test_paired_record(self):
        r = cf.parse_record(PAIRED, "paired")
        self.assertEqual(r.kind, "paired")
        self.assertEqual(r.fen.text, PAIRED["resulting_fen"])
        self.assertEqual(r.fen.side_label, "Black to move")
        self.assertEqual(r.last_move, "e2e4")
        self.assertFalse(r.transition_checked)
        self.assertEqual(r.baseline.value, PAIRED["after_record"]["baseline_observation"]["value"])
        layer = r.layer("mean_cp_regret")
        for sq, attr in PAIRED["after_attributions"].items():
            self.assertAlmostEqual(layer[sq], float(attr["mean_cp_regret"]), places=9)

    def test_describe_uses_only_the_records_words(self):
        d = cf.describe(cf.parse_record(PAIRED, "p"), "mean_cp_regret")
        self.assertEqual(d["side"], "Black to move")
        self.assertEqual(d["last_move"], "Last move: e2-e4")
        self.assertEqual(d["baseline"], "Engine baseline: +44 cp (White's perspective)")
        self.assertEqual(d["caveat"], cf.CAVEAT)
        self.assertNotIn("synthetic", d)
        self.assertNotIn("meta", d)


class RejectionTests(unittest.TestCase):
    def test_root_side_must_match_the_fen(self):
        bad = copy.deepcopy(REAL)
        bad["root_side"] = "black"
        with self.assertRaises(cf.FeedError):
            cf.parse_record(bad)

    def test_paired_sides_and_move_must_match(self):
        for change in ({"after_side_to_move": "white"}, {"before_side_to_move": "black"},
                       {"transition_move": "d2d4"}, {"transition_move": "e7e5"}, {"transition_move": "e2e9"},
                       {"resulting_fen": START}):
            bad = copy.deepcopy(PAIRED)
            bad.update(change)
            with self.subTest(change=change):
                with self.assertRaises(cf.FeedError):
                    cf.parse_record(bad)

    def test_unknown_shapes_are_rejected(self):
        for data in ([], {"fen": START}, {"fen": START, "attributions": {"z9": {}}},
                     {"fen": START, "attributions": []}, "text"):
            with self.subTest(data=str(data)[:40]):
                with self.assertRaises(cf.FeedError):
                    cf.parse_record(data)

    def test_no_engine_provenance_means_no_evaluation_or_colour(self):
        anon = copy.deepcopy(REAL)
        del anon["engine_name"]
        r = cf.parse_record(anon)
        self.assertEqual(r.metrics(), {})
        self.assertEqual(r.layer("mean_cp_regret"), {})
        d = cf.describe(r)
        for key in ("engine", "baseline", "layer", "caveat"):
            self.assertNotIn(key, d)
        self.assertEqual(d["side"], "White to move")

    def test_bad_baseline_is_not_shown(self):
        for obs in ({"type": "cp", "value": 1.5, "perspective": "white"}, {"type": "wdl", "value": 1, "perspective": "white"},
                    {"type": "cp", "value": 10, "perspective": "nobody"}, None):
            rec = copy.deepcopy(REAL)
            rec["baseline_observation"] = obs
            with self.subTest(obs=obs):
                self.assertIsNone(cf.parse_record(rec).baseline)

    def test_analysis_record_has_no_colour(self):
        r = cf.parse_record(PAIRED["after_record"])
        self.assertEqual(r.kind, "analysis")
        self.assertEqual(r.metrics(), {})
        self.assertEqual(r.baseline.value, 44)


class FakeChess:
    """A stand-in for python-chess: only the calls the adapter makes."""

    class Move:
        def __init__(self, uci):
            self.uci = uci

        @classmethod
        def from_uci(cls, uci):
            return cls(uci)

        def __eq__(self, other):
            return self.uci == other.uci

        def __hash__(self):
            return hash(self.uci)

    class Board:
        GRAPH = {}

        def __init__(self, fen):
            self._fen = fen

        def is_valid(self):
            return True

        @property
        def legal_moves(self):
            return {FakeChess.Move(m) for m in FakeChess.Board.GRAPH.get(self._fen, {})}

        def push(self, mv):
            self._fen = FakeChess.Board.GRAPH[self._fen][mv.uci]

        def fen(self):
            return self._fen


class PythonChessPathTests(unittest.TestCase):
    def test_replay_confirms_or_rejects_the_transition(self):
        FakeChess.Board.GRAPH = {PAIRED["source_fen"]: {"e2e4": PAIRED["resulting_fen"]}}
        with mock.patch.object(cf, "HAS_CHESS", True), mock.patch.object(cf, "chess", FakeChess):
            r = cf.parse_record(PAIRED)
            self.assertTrue(r.transition_checked)
            self.assertTrue(r.fen.legal_checked)
            FakeChess.Board.GRAPH = {PAIRED["source_fen"]: {"e2e4": START}}
            with self.assertRaises(cf.FeedError):
                cf.parse_record(PAIRED)

    def test_study_solution_must_be_legal(self):
        fen = "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1"
        FakeChess.Board.GRAPH = {fen: {"d1d8": "after"}}
        row = {"id": "s", "fen": fen, "solution": ["d1d8"], "source": "x", "validated_by": "owner"}
        with mock.patch.object(cf, "HAS_CHESS", True), mock.patch.object(cf, "chess", FakeChess):
            ok, problems = cf.parse_studies({"studies": [row]})
            self.assertTrue(ok[0].checked)
            bad, problems = cf.parse_studies({"studies": [dict(row, solution=["d1d7"])]})
            self.assertEqual(bad, [])
            self.assertIn("illegal", problems[0])


class StudyTests(unittest.TestCase):
    def test_fixture_studies(self):
        studies, problems = cf.parse_studies(json.loads((FX / "synthetic_studies.json").read_text()))
        self.assertEqual([s.id for s in studies], ["syn-backrank"])
        self.assertTrue(studies[0].synthetic)
        self.assertEqual(studies[0].solution_text(), "d1-d8")
        self.assertTrue(any("validated_by" in p for p in problems))
        self.assertTrue(any("contradicts" in p for p in problems))

    def test_first_move_must_belong_to_the_side_to_move(self):
        row = {"fen": "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", "solution": ["g8h8"], "source": "x",
               "validated_by": "owner"}
        studies, problems = cf.parse_studies({"studies": [row]})
        self.assertEqual(studies, [])

    def test_prompt_with_links_or_markup_is_rejected(self):
        row = {"fen": "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", "solution": ["d1d8"], "source": "x",
               "validated_by": "owner", "prompt": "see https://example.com"}
        self.assertEqual(cf.parse_studies({"studies": [row]})[0], [])


class FeedFolderTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(sup.tmpdir(self))
        self.dir = self.home / "chessheat"
        (self.dir / "library").mkdir(parents=True)
        self.now = time.time()

    def put(self, name, data_or_path, age=0.0):
        p = self.dir / name
        if isinstance(data_or_path, Path):
            shutil.copy(data_or_path, p)
        else:
            p.write_text(json.dumps(data_or_path))
        os.utime(p, (self.now - age, self.now - age))
        return p

    def feed(self, **cfg):
        return cf.ChessFeed(self.home, {"chessheat": cfg} if cfg else None).poll(self.now, force=True)

    def test_no_folder_is_off_and_the_house_sign_still_runs(self):
        shutil.rmtree(self.dir)
        st = self.feed()
        self.assertEqual(st.status, cf.OFF)
        s = L.settings({"layouts": {"enabled": True}})
        for sid in ("chessheat_live", "chess_chill", "position_study"):
            self.assertFalse(L.segment_content(sid, s, st, self.now, self.now).available, sid)
        self.assertTrue(L.segment_content("house_sign", s, st, self.now, self.now).available)

    def test_live_stale_expired(self):
        self.put("current.json", FX / "real_attribution_startpos.json", age=10)
        st = self.feed()
        self.assertEqual(st.status, cf.LIVE)
        self.assertEqual(st.live.sha256, "c1678d77971a104bfb922c08cd43c40ff562b825427996db0c11a2a042e7c6f5")
        self.put("current.json", FX / "real_attribution_startpos.json", age=600)
        st = self.feed()
        self.assertEqual(st.status, cf.STALE)
        s = L.settings({"layouts": {"enabled": True}})
        c = L.segment_content("chessheat_live", s, st, self.now, self.now)
        self.assertTrue(c.available)
        self.assertEqual(c.badge, "CHESSHEAT")
        self.assertNotIn("CHESSHEAT LIVE", json.dumps(c.panel) + json.dumps(c.ticker), "stale is never called live")
        self.assertIn("Last ChessHeat update 10 min ago", json.dumps(c.panel))
        self.put("current.json", FX / "real_attribution_startpos.json", age=7200)
        st = self.feed()
        self.assertEqual(st.status, cf.EXPIRED)
        self.assertIsNone(st.live)
        self.assertFalse(L.segment_content("chessheat_live", s, st, self.now, self.now).available)

    def test_future_dated_record_is_not_live(self):
        self.put("current.json", FX / "real_attribution_startpos.json", age=-3600)
        st = self.feed()
        self.assertEqual(st.status, cf.STALE)
        self.assertTrue(st.problems)

    def test_invalid_current_is_never_shown(self):
        bad = copy.deepcopy(REAL)
        bad["root_side"] = "black"
        self.put("current.json", bad)
        st = self.feed()
        self.assertEqual(st.status, cf.INVALID)
        self.assertIsNone(st.live)
        self.put("current.json", {"fen": "garbage"})
        self.assertEqual(self.feed().status, cf.INVALID)

    def test_oversized_file_is_refused(self):
        p = self.dir / "current.json"
        p.write_text(" " * (cf.MAX_RECORD_BYTES + 1))
        st = self.feed()
        self.assertEqual(st.status, cf.INVALID)
        self.assertIn("larger", st.problems[0])

    def test_parsed_files_are_cached(self):
        self.put("current.json", FX / "real_attribution_startpos.json")
        feed = cf.ChessFeed(self.home)
        with mock.patch.object(cf, "parse_record", wraps=cf.parse_record) as spy:
            feed.poll(self.now, force=True)
            feed.poll(self.now + 1, force=True)
            feed.poll(self.now + 2)  # inside poll_s: not even checked
        self.assertEqual(spy.call_count, 1)

    def test_library_and_metadata(self):
        self.put("library/e2e4.json", FX / "real_paired_e2e4.json")
        self.put("library/e2e4.meta.json", {"title": "After 1. e4", "source": "ChessHeat viewer_delta_test.json",
                                            "verified_by": "owner", "verified_at": "2026-12-06"})
        self.put("library/start.json", FX / "real_attribution_startpos.json")
        self.put("library/start.meta.json", {"title": "Starting position"})  # no source/validator: not shown
        st = self.feed()
        self.assertEqual([r.name for r in st.library], ["e2e4.json", "start.json"])
        self.assertEqual(st.library[0].meta["title"], "After 1. e4")
        self.assertEqual(st.library[1].meta, {})

    def test_metadata_cannot_claim_the_turn_or_link_out(self):
        self.put("library/a.json", FX / "real_attribution_startpos.json")
        self.put("library/a.meta.json", {"title": "Black to move and win", "source": "x", "verified_by": "o"})
        self.put("library/b.json", FX / "real_attribution_startpos.json")
        self.put("library/b.meta.json", {"title": "see http://x.test", "source": "x", "verified_by": "o"})
        st = self.feed()
        self.assertEqual(st.library, [])
        self.assertEqual(len(st.problems), 2)

    def test_synthetic_records_are_watermarked(self):
        self.put("current.json", FX / "synthetic_recurrence.json")
        st = self.feed()
        self.assertTrue(st.live.synthetic)
        self.assertEqual(st.live.kind, "recurrence")
        s = L.settings({"layouts": {"enabled": True}})
        c = L.segment_content("chessheat_live", s, st, self.now, self.now)
        self.assertTrue(c.synthetic and c.board.synthetic)
        self.assertEqual(c.board.scale, "recurrence")
        self.assertEqual(cf.describe(st.live, "line_fraction")["synthetic"], cf.SYNTHETIC_WATERMARK)

    def test_real_fixtures_carry_no_synthetic_key(self):
        for name in ("real_attribution_startpos.json", "real_paired_e2e4.json"):
            self.assertNotIn(cf.SYNTHETIC_KEY, (FX / name).read_text())


class StudySegmentTests(unittest.TestCase):
    def test_solution_only_after_the_reveal(self):
        studies, _ = cf.parse_studies(json.loads((FX / "synthetic_studies.json").read_text()))
        st = cf.FeedState(status=cf.MISSING, studies=studies)
        s = L.settings({"layouts": {"enabled": True}})
        start = 1_800_000_000.0
        before = L.segment_content("position_study", s, st, start + 10, start)
        self.assertNotIn("d1-d8", json.dumps(before.panel))
        self.assertIn("Solution in 0:20", json.dumps(before.panel))
        self.assertEqual(before.board.highlight, ())
        after = L.segment_content("position_study", s, st, start + 31, start)
        self.assertIn("Solution: d1-d8", json.dumps(after.panel))
        self.assertEqual(after.board.highlight, ("d1", "d8"))
        self.assertIn("White to move", json.dumps(after.panel))


if __name__ == "__main__":
    unittest.main()
