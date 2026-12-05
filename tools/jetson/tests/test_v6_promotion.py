"""Issue #11 / V6: booking-aware performer promotion and the Twitch chat adapter.

The Jetson side of the website line-up: row validation (only approved, opted-in fields survive; contact details,
odd links and unknown keys are dropped), the signed "lineup" envelope over the link (signature, direction,
audience, expiry, revoked key, older-envelope replay), the cache's freshness rules (a stale line-up keeps the
sets but loses names and links), the stage manager sync (website check-in binds the performer; a cancellation
ends the set and clears the cues; a performed set is not cut off), the post-set bumper (no third-party link on
air), chat answers only in public modes, the service's change-only sync, and the Twitch adapter on a fake socket
(identity by user id, badges to roles, sensitive commands never by role, stale lines dropped, replies rate
limited and never queued, refusals only to moderators, other chat lines to the Issue #10 hooks).

The end-to-end test runs the real booking site (PR #5 + web/director/overlay.py) on PHP's built-in server on
127.0.0.1: a performer books with promotion, the host approves and checks in, the real link carries the line-up
to the Jetson, and the performer's withdrawal removes the name from the site, the Jetson and chat.
"""
import contextlib
import hashlib
import http.cookiejar
import io
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_control  # noqa: E402
import box2_gateway as gw  # noqa: E402
import box2_link  # noqa: E402
import box2_presentation as pr  # noqa: E402
import box2_promo as promo  # noqa: E402
import box2_stage as st  # noqa: E402
import box2_twitch as tw  # noqa: E402

PR5_REF = "origin/codex/private-room-top5"
V3_COMMIT = "eeda4ed032134982fce912eac985e1d0f04e6bb4"  # the V3/V5 add-on as committed, before promotion: the upgrade starting point
WEB = sup.REPO / "web" / "director"
NOW = 1_800_000_000.0


def row(ref="b1", name="Synthetic Comic", **kw):
    r = {"ref": ref, "allotted_s": 600, "checked_in": False, "cancelled": False, "start_epoch": NOW}
    if name is not None:
        r.update(name=name, socials=["https://www.instagram.com/synthetic"], next_show="Dec 12, Akron",
                 ticket_url="https://tickets.example/e/1", expires_epoch=NOW + 86400)
    r.update(kw)
    return r


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


class RowValidationTests(unittest.TestCase):
    def test_only_known_fields_survive(self):
        r = promo.clean_row(row(email="a@b.example", phone="3305550100", full_name="Legal Person",
                                teleprompter_text="secret jokes", extra={"x": 1}))
        self.assertEqual(set(r), {"ref", "allotted_s", "checked_in", "cancelled", "start_epoch", "promo"})
        self.assertEqual(set(r["promo"]), {"name", "socials", "next_show", "ticket_url", "expires_epoch"})
        flat = json.dumps(r)
        for bit in ("a@b.example", "3305550100", "Legal Person", "secret jokes"):
            self.assertNotIn(bit, flat)

    def test_bad_rows_and_names(self):
        for bad in ({"ref": "../etc"}, {"ref": ""}, {"ref": 5}, "x", None, {"ref": "b1", "allotted_s": "lots"}):
            self.assertIsNone(promo.clean_row(bad), bad)
        for name in ("mail a@b.example", "Call 330 555 0100", "see evil.example", "", "\x07\x08"):
            self.assertNotIn("promo", promo.clean_row(row(name=name)), name)
        self.assertNotIn("promo", promo.clean_row(row(expires_epoch=None)), "no expiry: not used")
        self.assertNotIn("promo", promo.clean_row(row(cancelled=True)), "a cancelled set carries no promotion")
        self.assertEqual(promo.clean_row(row(allotted_s=99999))["allotted_s"], 3600.0)

    def test_links(self):
        bad = ["http://instagram.com/x", "javascript:alert(1)", "https://u:p@instagram.com/x",
               "https://instagram.com:8443/x", "https://192.0.2.1/x", "https://[2001:db8::1]/x",
               "https://evil.example/x", "https://instagram.com.evil.example/x", 'https://instagram.com/x"y',
               "https://instagram.com/" + "a" * 200, "https://instagram.com/x\ny", 5, None]
        for u in bad:
            self.assertEqual(promo.https_url(u, social=True), "", u)
        r = promo.clean_row(row(socials=bad + ["https://www.tiktok.com/@s", "https://www.tiktok.com/@s",
                                               "https://bsky.app/p/s", "https://youtube.com/@s", "https://x.com/s"]))
        self.assertEqual(r["promo"]["socials"], [], "only the first three entries are considered")
        r = promo.clean_row(row(socials=["https://www.tiktok.com/@s", "https://www.tiktok.com/@s", "https://bsky.app/p/s"]))
        self.assertEqual(r["promo"]["socials"], ["https://www.tiktok.com/@s", "https://bsky.app/p/s"])
        self.assertEqual(promo.clean_row(row(ticket_url="http://tickets.example/x"))["promo"]["ticket_url"], "")

    def test_bumper_never_draws_a_third_party_link(self):
        r = promo.clean_row(row())
        lines = promo.promo_lines(r, NOW)
        self.assertEqual(lines[0], "Thanks Synthetic Comic! Follow on Instagram: links at box2.yurrmom.com/lineup")
        self.assertIn("tickets at box2.yurrmom.com/lineup", lines[1])
        for line in lines:
            self.assertNotIn("instagram.com", line)
            self.assertNotIn("tickets.example", line)
            self.assertEqual(pr.safe_text(line), line, "already broadcast-safe")
        self.assertEqual(promo.promo_lines(r, NOW + 86401), [], "expired: no bumper")
        bare = promo.clean_row(row(socials=[], next_show="", ticket_url=""))
        self.assertEqual(promo.promo_lines(bare, NOW), ["Thanks Synthetic Comic!"])


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.cache = promo.LineupCache(Path(sup.tmpdir(self)) / "lineup.json", self.clock)

    def test_store_private_newer_only(self):
        ok, why = self.cache.store({"iat": NOW, "rows": [row(), row("b2", name=None), {"ref": "bad ref"}]})
        self.assertTrue(ok, why)
        self.assertEqual(stat.S_IMODE(self.cache.path.stat().st_mode), 0o600)
        self.assertEqual([r["ref"] for r in self.cache.load()["rows"]], ["b1", "b2"])
        self.assertEqual(self.cache.store({"iat": NOW - 5, "rows": []})[0], False, "an older line-up never replaces")
        self.assertEqual(self.cache.store({"iat": NOW, "rows": [row(), row("b2", name=None)]})[0], False,
                         "nor the same one replayed")
        self.assertEqual(len(self.cache.load()["rows"]), 2)
        self.assertTrue(self.cache.store({"iat": NOW, "rows": [row()]})[0], "a change within the same second is news")
        self.assertEqual(len(self.cache.load()["rows"]), 1)
        self.assertEqual(self.cache.store({"rows": []})[0], False)

    def test_freshness(self):
        self.cache.store({"iat": NOW, "rows": [row(checked_in=True), row("b2", name=None)]})
        rows = self.cache.stage_rows(NOW + 10)
        self.assertEqual([(r["ref"], r["name"], r["checked_in"]) for r in rows],
                         [("b1", "Synthetic Comic", True), ("b2", "", False)])
        self.assertTrue(rows[0]["promos"])
        self.assertEqual([r["ref"] for r in self.cache.public_rows(NOW + 10)], ["b1"])
        stale = self.cache.stage_rows(NOW + promo.FRESH_S + 1)
        self.assertEqual([(r["ref"], r["name"], r["promos"]) for r in stale], [("b1", "", []), ("b2", "", [])],
                         "stale: the sets stay, names and links go")
        self.assertEqual(self.cache.public_rows(NOW + promo.FRESH_S + 1), [])
        self.assertIsNone(self.cache.stage_rows(NOW + promo.KEEP_S + 1), "yesterday's line-up is ignored")
        self.assertIsNone(self.cache.stage_rows(NOW - 3600), "a line-up from the future is ignored")
        s = self.cache.summary(NOW + 10)
        self.assertEqual((s["sets"], s["promoted"], s["checked_in"], s["fresh"]), (2, 1, 1, True))

    def test_expiry(self):
        self.cache.store({"iat": NOW, "rows": [row(expires_epoch=NOW + 60)]})
        self.assertEqual(self.cache.stage_rows(NOW + 30)[0]["name"], "Synthetic Comic")
        self.assertEqual(self.cache.stage_rows(NOW + 61)[0]["name"], "")
        self.assertEqual(self.cache.public_rows(NOW + 61), [])


class FakeSite:
    """Answers polls like the PHP site and adds a signed line-up."""

    def __init__(self, secret, kid):
        self.secret, self.kid = secret, kid
        self.rows, self.lineup_env, self.lineup_purpose = [], None, "lineup"
        self.lineup_over = {}

    def lineup(self, now=None):
        now = time.time() if now is None else now
        body = {"v": 1, "typ": "lineup", "aud": "box2-jetson", "src": "website", "id": os.urandom(16).hex(),
                "iat": now, "exp": now + 90, "rows": self.rows}
        body.update(self.lineup_over)
        return gw.seal(self.secret, self.kid, self.lineup_purpose, body)

    def __call__(self, url, data, timeout):
        env = json.loads(data)
        gw.open_envelope(env, {self.kid: self.secret}, "status", now=time.time(), audience="box2-website")
        reply = {"commands": [], "server_time": time.time()}
        if self.lineup_env is not None:
            reply["lineup"] = self.lineup_env
        elif self.rows is not None:
            reply["lineup"] = self.lineup()
        return json.dumps(reply).encode()


class LinkLineupTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.home.set_state(desired="on", view="privacy")
        cfg = json.loads(self.home.paths.config.read_text())
        cfg.update(link={"enabled": True, "url": "https://box2.example.test/director/api/poll"})
        self.home.paths.config.write_text(json.dumps(cfg))
        self.keys = box2_link.KeyStore(self.home.paths.home / "link_secret.json")
        self.kid, secret = self.keys.new()
        self.site = FakeSite(gw.decode_secret(secret), self.kid)
        self.link = box2_link.Link(self.home.paths, transport=self.site)

    def stored(self):
        return [r["ref"] for r in promo.cache_for(self.home.paths).load().get("rows", [])]

    def test_verified_line_up_is_stored_never_executed(self):
        self.site.rows = [row(), row("b2", name=None)]
        r = self.link.poll_once()
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["lineup"], "2 set(s)")
        self.assertEqual(self.stored(), ["b1", "b2"])
        self.assertFalse([e for e in self.home.audit_events() if e["event"] == "gateway_command"],
                         "a line-up is data, not a command")
        st_ = json.loads((self.home.paths.home / "link_status.json").read_text())
        self.assertEqual(st_["last_lineup"], "2 set(s)")

    def test_forged_misdirected_expired_and_old_line_ups_are_refused(self):
        self.site.rows = [row()]
        self.link.poll_once()
        self.site.rows = [row("b9")]
        cases = [("command", {}, "refused (signature)"),                    # a command-key signature
                 ("lineup", {"aud": "box2-website"}, "refused (audience)"),
                 ("lineup", {"typ": "command"}, "refused (audience)"),
                 ("lineup", {"exp": time.time() - 1}, "refused (expired)"),
                 ("lineup", {"exp": time.time() + 3600}, "refused (expired)"),  # valid for too long
                 ("lineup", {"src": "jetson"}, "refused (format)"),
                 ("lineup", {"rows": "nope"}, "refused (format)")]
        for purpose, over, want in cases:
            self.site.lineup_purpose, self.site.lineup_over = purpose, over
            self.assertEqual(self.link.poll_once()["lineup"], want, (purpose, over))
            self.assertEqual(self.stored(), ["b1"])
        self.site.lineup_purpose, self.site.lineup_over = "lineup", {}
        old = self.site.lineup(now=time.time() - 30)
        self.site.lineup_env = old
        self.assertIn("kept the stored one", self.link.poll_once()["lineup"], "an older envelope never replaces")
        self.site.lineup_env = None
        self.site.rows = [row("b1"), row("b3", name=None)]
        self.link.poll_once()
        self.assertEqual(self.stored(), ["b1", "b3"])
        self.site.lineup_env = self.site.lineup()
        self.link.poll_once()
        self.assertIn("kept the stored one", self.link.poll_once()["lineup"], "a replayed envelope does nothing")

    def test_revoked_key_and_size_limit(self):
        self.site.rows = [row("b%d" % i, name="N" * 40, next_show="x" * 80) for i in range(promo.MAX_ROWS)]
        self.assertTrue(self.link.poll_once()["lineup"].endswith("set(s)"), "a full night fits the limit")
        self.site.rows = [row(socials=["https://x.com/" + "a" * 70000])]
        self.assertEqual(self.link.poll_once()["lineup"], "refused (format)", "too large")
        self.site.rows = [row("zz7")]
        env = self.site.lineup()
        self.keys.new()  # a new active key; the old one is revoked
        self.keys.revoke(self.kid)
        self.site.lineup_env = env
        self.link.poll_once()  # the status is signed with the new key: the fake site refuses it
        self.assertNotIn("zz7", self.stored())

    def test_a_website_without_the_promotion_add_on_changes_nothing(self):
        self.site.rows = None
        r = self.link.poll_once()
        self.assertTrue(r["ok"])
        self.assertIsNone(r["lineup"])
        self.assertFalse((self.home.paths.home / "lineup.json").exists())
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            box2_link.main(["status"], self.home.control())
        self.assertIn("Line-up: none received", buf.getvalue())


class Rig:
    def __init__(self):
        self.mono, self.wall = Clock(1000.0), Clock(NOW)
        self.s = st.settings({})
        self.act = st.FakeActuator(self.mono)
        self.worker = st.CueWorker(self.act, self.mono, brightness=self.s["brightness"], volume=self.s["chime_volume"])
        self.m = st.StageManager(self.s, self.worker, mono=self.mono, wall=self.wall)

    def run(self, seconds, present=True, dbfs=-20.0, step=0.1):
        for _ in range(int(round(seconds / step))):
            self.mono.t += step
            self.wall.t += step
            self.m.tick(self.mono.t, True, present, dbfs, True)
            self.worker.step(self.mono.t)


class StageSyncTests(unittest.TestCase):
    def setUp(self):
        self.cache = promo.LineupCache(Path(sup.tmpdir(self)) / "lineup.json", Clock())
        self.rig = Rig()

    def sync(self, rows, at=NOW + 5):
        self.cache.store({"iat": at, "rows": rows})
        return self.rig.m.sync_bookings(self.cache.stage_rows(at + 1))

    def entry(self, ref):
        return next(e for e in self.rig.m.queue if e.ref == ref)

    def test_website_check_in_binds_the_performer_to_timer_and_lower_third(self):
        self.sync([row("b1", checked_in=False), row("b2", name=None)])
        self.assertEqual(self.entry("b1").state, "waiting")
        self.sync([row("b1", checked_in=True), row("b2", name=None)], at=NOW + 10)
        self.assertEqual(self.entry("b1").state, "checked_in")
        self.assertIsNotNone(self.entry("b1").checked_in_epoch)
        self.rig.m.op_start(self.rig.mono())
        self.rig.run(5)  # stable presence (3 s) and speech start the armed timer
        v = self.rig.m.presentation_view()
        self.assertEqual((v.state, v.performer), ("performing", "Synthetic Comic"))
        self.sync([row("b1", checked_in=True), row("b2", name="Next Act", checked_in=True)], at=NOW + 20)
        self.rig.m.op_advance(self.rig.mono())
        v = self.rig.m.presentation_view()
        self.assertEqual((v.state, v.next_performer), ("between", "Next Act"), "the next performer is armed")
        self.assertTrue(any("Thanks Synthetic Comic" in p for p in v.promos), "post-set bumper survives the advance")
        import box2_authority as ba
        plan = pr.plan(NOW, ba.OperatingMode.PUBLIC_STAGE, v, {}, {}, [])
        self.assertEqual(plan.phase, pr.BETWEEN)
        self.assertTrue(any("Thanks Synthetic Comic" in m for m in plan.messages), plan.messages)
        # the performer withdraws (the next sync has no promotion for b1): the bumper goes at once
        self.sync([row("b1", name=None, checked_in=True), row("b2", name="Next Act", checked_in=True)], at=NOW + 30)
        self.assertEqual(self.rig.m.presentation_view().promos, [])
        self.rig.run(5)  # Next Act starts; no bumper while someone is on stage
        self.assertEqual(self.rig.m.presentation_view().state, "performing")

    def test_bumper_expires_and_a_cancelled_set_has_none(self):
        self.sync([row("b1", checked_in=True)])
        self.rig.m.op_start(self.rig.mono())
        self.rig.run(5)
        self.rig.m.op_timer_stop(self.rig.mono())
        self.assertTrue(self.rig.m.presentation_view().promos)
        self.rig.wall.t += st.BUMPER_S + 1
        self.assertEqual(self.rig.m.presentation_view().promos, [], "the bumper retires")
        self.sync([row("b1", checked_in=True), row("b2", checked_in=True)], at=NOW + 50)
        self.rig.m.op_advance(self.rig.mono())
        self.rig.run(5)
        self.sync([row("b1", checked_in=True), row("b2", cancelled=True)], at=NOW + 60)
        self.assertEqual(self.rig.m.presentation_view().promos, [], "a cancelled set gets no thank-you")

    def test_cancellation_ends_the_set_and_clears_cues_but_performed_does_not(self):
        self.sync([row("b1", checked_in=True), row("b2", checked_in=True)])
        self.rig.m.op_start(self.rig.mono())
        self.rig.run(310)  # past the 5-minute spotlight mark
        self.assertEqual(self.rig.m.timer, "running")
        self.sync([row("b1", cancelled=True), row("b2", checked_in=True)], at=NOW + 400)
        self.assertEqual(self.rig.m.timer, "idle")
        self.assertEqual(self.entry("b1").state, "removed")
        self.rig.run(1)
        self.assertFalse(self.rig.act.light_on, "cues cleared at once")
        self.assertTrue(any(e[1] == "light" and e[2][0] for e in self.rig.act.events), "the 5-minute mark had lit it")
        # b2 on stage; the host marks it performed on the website (it drops out of the feed): the set continues
        self.rig.m.op_start(self.rig.mono())
        self.rig.run(5)
        self.assertEqual(self.rig.m.timer, "running")
        self.sync([], at=NOW + 500)
        self.assertEqual(self.rig.m.timer, "running", "a set on stage is never cut off by a feed change")

    def test_stale_line_up_drops_the_name_on_air(self):
        self.sync([row("b1", checked_in=True)])
        self.rig.m.op_start(self.rig.mono())
        self.rig.run(5)
        self.assertEqual(self.rig.m.presentation_view().performer, "Synthetic Comic")
        self.rig.m.sync_bookings(self.cache.stage_rows(NOW + 5 + promo.FRESH_S + 1))
        v = self.rig.m.presentation_view()
        self.assertEqual((v.state, v.performer), ("performing", ""), "the timer runs on; the name goes")

    def test_lineup_status_shows_the_website_line_up(self):
        import box2_stage_cli
        home = sup.Home(sup.tmpdir(self))
        tmp = home.paths.status.with_suffix(".tmp")
        tmp.write_text(json.dumps({"state": "running", "stage_manager": self.rig.m.snapshot(),
                                   "lineup": {"present": True, "sets": 3, "checked_in": 1, "promoted": 2, "fresh": False}}))
        tmp.replace(home.paths.status)
        text = box2_stage_cli.status_text(box2_control.Control(home.paths, origin="cli"))
        self.assertIn("Website line-up: 3 set(s), 1 checked in, 2 promoted (STALE", text)

    def test_service_syncs_only_on_change(self):
        import box2_stream as bs
        calls = []
        fake = SimpleNamespace(lineup=self.cache, _lineup_digest=None,
                               stage_manager=SimpleNamespace(sync_bookings=lambda rows: calls.append(rows)))
        self.cache.store({"iat": NOW, "rows": [row()]})
        self.assertTrue(bs.DirectorStream._sync_lineup(fake, NOW + 1))
        self.assertFalse(bs.DirectorStream._sync_lineup(fake, NOW + 2), "unchanged: no sync")
        self.assertTrue(bs.DirectorStream._sync_lineup(fake, NOW + promo.FRESH_S + 1), "went stale: names drop")
        self.assertEqual(calls[-1][0]["name"], "")
        self.assertFalse(bs.DirectorStream._sync_lineup(fake, NOW + promo.KEEP_S + 1), "too old: left alone")
        self.assertEqual(len(calls), 2)


def write_status(home, sm):
    tmp = home.paths.status.with_suffix(".tmp")
    tmp.write_text(json.dumps({"state": "running", "stage_manager": sm}))
    tmp.replace(home.paths.status)


class ChatInfoTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.home.set_state(desired="on", view="privacy")
        cfg = json.loads(self.home.paths.config.read_text())
        cfg["gateway"] = {"sources": {"twitch": {"enabled": True}}}
        self.home.paths.config.write_text(json.dumps(cfg))
        self.clock = Clock(time.time())
        self.g = gw.Gateway(self.home.paths, clock=self.clock, info_provider=promo.info_provider(self.home.paths))
        self.viewer = gw.Principal("twitch", "twitch:42", frozenset({"viewer"}))
        promo.cache_for(self.home.paths).store({"iat": time.time(), "rows": [
            row("b1", checked_in=True), row("b2", name="Second Act", socials=[], ticket_url="", next_show=""),
            row("b3", name=None)]})
        write_status(self.home, {"timer": "running", "current": "b1", "next": "b2"})

    def ask(self, cmd):
        self.clock.t += 31
        return self.g.chat(self.viewer, cmd).message

    def test_only_in_public_modes_and_only_promoted_performers(self):
        private = [self.ask(c) for c in ("!comic", "!socials", "!tickets")]
        self.assertFalse(any("Synthetic" in m for m in private), "standby: nothing about anyone")
        self.home.set_state(view="privacy", private=True)
        self.assertEqual([self.ask(c) for c in ("!comic", "!socials", "!tickets")], private,
                         "private: the same neutral answers as standby")
        self.home.set_state(view="stage", private=None)
        self.assertEqual(self.ask("!comic"), "On stage now: Synthetic Comic. More: https://box2.yurrmom.com/lineup")
        self.assertEqual(self.ask("!socials"), "Synthetic Comic: https://www.instagram.com/synthetic")
        self.assertIn("tickets: https://tickets.example/e/1", self.ask("!tickets"))
        self.assertEqual(self.ask("!next"), "Up next at BOX 2: Second Act.")
        write_status(self.home, {"timer": "running", "current": "b3", "next": "b3"})
        self.assertEqual(self.ask("!comic"), "No performer info is posted right now.", "not promoted: no name")
        self.assertNotIn("b3", self.ask("!next"))
        write_status(self.home, {"timer": "stopped", "current": "b2", "next": None})
        self.assertEqual(self.ask("!socials"), "No performer links are posted right now.")
        self.assertEqual(self.ask("!comic"), "Just performed: Second Act. More: https://box2.yurrmom.com/lineup")

    def test_stale_line_up_or_stopped_service_says_nothing(self):
        self.home.set_state(view="stage", private=None)
        self.assertIn("Synthetic Comic", self.ask("!comic"))
        p = promo.cache_for(self.home.paths)
        d = p.load()
        d["iat"] = time.time() - promo.FRESH_S - 5
        box2_control.write_json_atomic(p.path, d, mode=0o600)
        self.assertNotIn("Synthetic", self.ask("!comic"))
        promo.cache_for(self.home.paths).store({"iat": time.time(), "rows": [row("b1")]})
        self.assertIn("Synthetic Comic", self.ask("!comic"))
        self.home.paths.status.unlink()
        self.assertNotIn("Synthetic", self.ask("!comic"), "no stage manager running: no claim about the stage")


# --------------------------------------------------------------------------- Twitch
class FakeSock:
    def __init__(self, chunks):
        self.chunks, self.sent, self.closed = list(chunks), [], False

    def sendall(self, b):
        self.sent.append(b.decode())

    def recv(self, n):
        return self.chunks.pop(0) if self.chunks else b""

    def close(self):
        self.closed = True


def line(text, user_id="42", badges="", channel="cantonrefinery", sent=None, msg_id="m-1", extra=""):
    sent = int((time.time() if sent is None else sent) * 1000)
    tags = f"badges={badges};display-name=Viewer\\sOne;id={msg_id};tmi-sent-ts={sent};user-id={user_id}{extra}"
    return f"@{tags} :viewer!viewer@viewer.tmi.twitch.tv PRIVMSG #{channel} :{text}"


class TwitchTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.home.set_state(desired="on", view="privacy")
        cfg = json.loads(self.home.paths.config.read_text())
        cfg["gateway"] = {"sources": {"twitch": {"enabled": True, "roles": {
            "moderator": ["public.read", "status.read", "cue.clear", "view.public", "capture.private"]}}}}
        cfg["twitch"] = {"enabled": True, "nick": "box2bot"}
        self.home.paths.config.write_text(json.dumps(cfg))
        self.clock = Clock(time.time())
        self.g = gw.Gateway(self.home.paths, clock=self.clock)
        self.hooked = []
        self.chat = tw.TwitchChat(self.home.paths, gateway=self.g, clock=self.clock,
                                  hooks=[lambda p, m: self.hooked.append((p.subject, m.text))])
        self.chat.sock = FakeSock([])

    def say(self, text, **kw):
        self.chat.sock.sent.clear()
        reply = self.chat.handle(tw.parse_line(line(text, sent=self.clock(), **kw)))
        return reply, list(self.chat.sock.sent)

    def test_parsing_identity_and_roles(self):
        m = tw.parse_line(line("!time", badges="moderator/1,subscriber/12", extra=";mod=1"))
        self.assertEqual((m.command, m.channel, m.text, m.tags["display-name"]),
                         ("PRIVMSG", "cantonrefinery", "!time", "Viewer One"))
        p = tw.principal_for(m)
        self.assertEqual((p.source, p.subject), ("twitch", "twitch:42"))
        self.assertEqual(p.roles, frozenset({"viewer", "moderator", "subscriber"}))
        self.assertEqual(tw.roles_for({"badges": "broadcaster/1"}), frozenset({"viewer", "broadcaster"}))
        self.assertEqual(tw.roles_for({"badges": "staff/1,admin/1,global_mod/1"}), frozenset({"viewer"}),
                         "Twitch staff badges grant nothing here")
        self.assertIsNone(tw.principal_for(tw.parse_line(line("!time", user_id="abc"))), "no numeric id: ignored")
        self.assertIsNone(tw.parse_line(""))
        self.assertEqual(tw.parse_line("PING :tmi.twitch.tv").params, ["tmi.twitch.tv"])

    def test_public_reply_rate_limited_never_queued(self):
        reply, sent = self.say("!time")
        self.assertTrue(reply.startswith("It is "))
        self.assertEqual(sent, [f"@reply-parent-msg-id=m-1 PRIVMSG #cantonrefinery :{reply}\r\n"])
        self.clock.t += 0.5
        reply, sent = self.say("!schedule", user_id="43")
        self.assertEqual((reply, sent), (None, []), "too soon: dropped, not queued")
        self.assertEqual(self.chat.counts["dropped_replies"], 1)
        self.clock.t += 6  # past the channel-wide 5 s cooldown of !schedule
        self.assertIsNotNone(self.say("!schedule", user_id="44")[0])

    def test_role_never_grants_sensitive_commands_and_refusals_are_quiet_for_viewers(self):
        reply, sent = self.say("!b2 status")
        self.assertEqual((reply, sent), (None, []), "a viewer's refusal is not broadcast")
        self.clock.t += 5
        reply, _ = self.say("!b2 status", badges="moderator/1")
        self.assertIn("not live", reply)
        self.clock.t += 5
        reply, _ = self.say("!b2 stage", badges="moderator/1")
        self.assertIn("owner grant", reply)
        self.assertEqual(self.home.decision().mode.value, "standby", "nothing went on air")
        self.clock.t += 5
        reply, _ = self.say("!b2 private", badges="moderator/1")
        self.assertNotEqual(self.home.decision().mode.value, "private", "capture.private is never a role grant")
        self.assertTrue(any("ignored" in p for p in self.g.config().problems))
        ev = [e for e in self.home.audit_events() if e["event"] == "gateway_command"]
        self.assertEqual(ev[-1]["subject"], "twitch:42")
        self.assertEqual(ev[-1]["display"], "Viewer One")

    def test_stale_other_channel_and_non_commands(self):
        self.assertEqual(self.chat.handle(tw.parse_line(line("!time", sent=self.clock() - 120))), None)
        self.assertEqual(self.chat.counts["replies"], 0, "a stale line is never answered or run")
        self.assertIsNone(self.chat.handle(tw.parse_line(line("!time", channel="someoneelse"))))
        self.assertEqual(self.chat.counts["lines"], 1)
        self.say("!nuts")
        self.say("vote 3")
        self.assertEqual(self.hooked, [("twitch:42", "!nuts"), ("twitch:42", "vote 3")],
                         "Issue #10 chat features receive what is not a command")

    def test_replies_cannot_inject_lines_or_chat_commands(self):
        self.assertEqual(tw.clean_reply("ok\r\nPRIVMSG #x :pwned"), "ok PRIVMSG #x :pwned")
        self.assertEqual(tw.clean_reply("/ban someone"), " /ban someone")
        self.assertEqual(len(tw.clean_reply("x" * 1000)), tw.MAX_REPLY)
        self.chat.sock = FakeSock([])
        self.chat.send("PRIVMSG #c :a\r\nJOIN #evil")
        self.assertEqual(self.chat.sock.sent, ["PRIVMSG #c :a  JOIN #evil\r\n"])
        _, sent = self.say("!time", msg_id="bad\\sid")
        self.assertTrue(sent[0].startswith("PRIVMSG"), "a malformed parent id is not echoed")

    def test_session_handshake_ping_and_reconnect(self):
        now = self.clock()
        sock = FakeSock([b"PING :tmi.twitch.tv\r\n" + line("!time", sent=now).encode()[:30],
                         line("!time", sent=now).encode()[30:] + b"\r\n", b":tmi.twitch.tv RECONNECT\r\n"])
        chat = tw.TwitchChat(self.home.paths, gateway=self.g, clock=self.clock, connect=lambda: sock)
        why = chat.session(chat.config(), "a" * 30)
        self.assertEqual(why, "server asked to reconnect")
        self.assertEqual(sock.sent[:4], ["CAP REQ :twitch.tv/tags twitch.tv/commands\r\n", f"PASS oauth:{'a' * 30}\r\n",
                                         "NICK box2bot\r\n", "JOIN #cantonrefinery\r\n"])
        self.assertIn("PONG :tmi.twitch.tv\r\n", sock.sent)
        self.assertTrue(any(s.startswith("@reply-parent-msg-id=m-1 PRIVMSG") for s in sock.sent), "split line joined")
        self.assertTrue(sock.closed)
        bad = FakeSock([b":tmi.twitch.tv NOTICE * :Login authentication failed\r\n"])
        chat = tw.TwitchChat(self.home.paths, gateway=self.g, clock=self.clock, connect=lambda: bad)
        with self.assertRaisesRegex(gw.GatewayError, "refused the chat token"):
            chat.session(chat.config(), "a" * 30)
        status = json.loads((self.home.paths.home / "twitch_status.json").read_text())
        self.assertNotIn("a" * 30, json.dumps(status), "the token is never written to status")

    def test_config_and_token_file(self):
        self.assertFalse(tw.TwitchConfig.from_config({}, self.home.paths.home).enabled, "off by default")
        c = tw.TwitchConfig.from_config({"twitch": {"enabled": True}}, self.home.paths.home)
        self.assertFalse(c.enabled)
        self.assertIn("nick", c.problem)
        c = tw.TwitchConfig.from_config({"twitch": {"enabled": True, "nick": "b", "channel": "x;y"}}, self.home.paths.home)
        self.assertIn("channel", c.problem)
        self.assertEqual(tw.TwitchConfig.from_config({"twitch": {"reply_interval_s": 0}}, Path("/")).reply_interval_s, 1.6)
        tok = self.home.paths.home / "twitch_token"
        with self.assertRaisesRegex(gw.GatewayError, "no token file"):
            tw.read_token(tok)
        tok.write_text("oauth:" + "b" * 30 + "\n")
        os.chmod(tok, 0o644)
        with self.assertRaisesRegex(gw.GatewayError, "mode 600"):
            tw.read_token(tok)
        os.chmod(tok, 0o600)
        self.assertEqual(tw.read_token(tok), "b" * 30)
        tok.write_text("not a token at all!")
        with self.assertRaisesRegex(gw.GatewayError, "does not hold"):
            tw.read_token(tok)
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            tw.main(["status"], self.home.control())
        self.assertIn("Twitch chat: on (#cantonrefinery, bot box2bot)", buf.getvalue())
        self.assertNotIn("b" * 30, buf.getvalue())

    def test_installer_ships_the_v6_modules(self):
        text = (sup.REPO / "tools" / "jetson" / "install_service.sh").read_text()
        for f in ("box2_promo.py", "box2_twitch.py", "box2-twitch.service"):
            self.assertIn(f, text)
        unit = (sup.REPO / "tools" / "jetson" / "box2-twitch.service").read_text()
        self.assertIn("twitch run", unit)


# --------------------------------------------------------------------------- end to end, real PHP site
def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class WebsitePromotionEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("php"):
            raise AssertionError("php is required for the website tests (CI installs it)")
        cls.tmp = Path(tempfile.mkdtemp(prefix="box2-promo-"))
        site = cls.tmp / "site"
        site.mkdir()
        if subprocess.run(["git", "rev-parse", "--verify", "-q", PR5_REF], cwd=sup.REPO,
                          capture_output=True).returncode != 0:
            subprocess.run(["git", "fetch", "-q", "origin", "codex/private-room-top5:refs/remotes/" + PR5_REF[7:]],
                           cwd=sup.REPO, check=True, timeout=120)
        archive = subprocess.run(["git", "archive", PR5_REF], cwd=sup.REPO, capture_output=True, check=True)
        subprocess.run(["tar", "-x", "-C", str(site)], input=archive.stdout, check=True)
        subprocess.run([sys.executable, str(WEB / "overlay.py"), str(site)], check=True, capture_output=True)
        cls.site = site
        cls.home = sup.Home(cls.tmp / "jetson")
        cls.home.set_state(desired="on", view="privacy")
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        keys = box2_link.KeyStore(cls.home.paths.home / "link_secret.json")
        kid, secret = keys.new()
        cfg = json.loads(cls.home.paths.config.read_text())
        cfg.update(link={"enabled": True, "url": cls.base + "/director/api/poll", "interval_s": 2},
                   gateway={"sources": {"website": {"enabled": True}, "twitch": {"enabled": True}}})
        cls.home.paths.config.write_text(json.dumps(cfg))
        php_cfg = cls.tmp / "config.php"
        php_cfg.write_text(
            "<?php return ['base_url'=>'%s','environment'=>'local','storage_path'=>'%s','public_path'=>'%s',"
            "'secret'=>str_repeat('s',64),'admin_password_hash'=>password_hash('synthetic-host-password',PASSWORD_DEFAULT),"
            "'allow_bookings'=>true,'venue_public_enabled'=>true,'mail_transport'=>'disabled',"
            "'director_link_enabled'=>true,'director_link_keys'=>['%s'=>'%s'],'director_link_revoked'=>[]];"
            % (cls.base, cls.tmp / "var", site / "public", kid, secret))
        cls.env = dict(os.environ, BOX2_CONFIG=str(php_cfg))
        # a show night starting 20-30 minutes from now (any time of day), two hours long
        ny = ZoneInfo("America/New_York")
        start = (datetime.now(ny) + timedelta(minutes=20)).replace(second=0, microsecond=0)
        start += timedelta(minutes=(10 - start.minute % 10) % 10)
        end = start + timedelta(hours=2)
        booking = (
            "$_SERVER['REMOTE_ADDR']='127.0.0.1'; require 'app/bootstrap.php'; migrate();"
            "$n=schedule_night('%s','%s','%s'); $s=availability($n);"
            "$base=['slot_id'=>$s[0]['id'],'stage_name'=>'Synthetic Comic','full_name'=>'Legal Person','email'=>'synthetic@example.test',"
            "'phone'=>'330-555-0100','performance_type'=>'standup','orientation_agreed'=>'1','orientation_version'=>BOX2_TERMS,"
            "'terms_agreed'=>'1','livestream_allowed'=>'1','promo_opt_in'=>'1','promo_display_name'=>'Synthetic <Comic>',"
            "'promo_social_1'=>'https://www.instagram.com/synthetic','promo_ticket_url'=>'https://tickets.example/e/1'];"
            "$r=promotion_book($base); echo json_encode(['id'=>$r['booking']['id'],'link'=>$r['promotion_link']]);"
            % (start.strftime("%Y-%m-%d"), start.strftime("%H:%M"), end.strftime("%H:%M")))
        out = subprocess.run(["php", "-r", booking], cwd=site, env=cls.env, capture_output=True, text=True, check=True)
        cls.booking = json.loads(out.stdout)
        cls.server = subprocess.Popen(["php", "-S", f"127.0.0.1:{cls.port}", "-t", "public", "public/router.php"],
                                      cwd=site, env=cls.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", cls.port), 0.1).close()
                break
            except OSError:
                time.sleep(0.05)
        cls.jar = http.cookiejar.CookieJar()
        cls.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cls.jar),
                                                 urllib.request.ProxyHandler({}), NoRedirect())
        cls.link = box2_link.Link(cls.home.paths)

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        cls.server.wait(5)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, path, data=None):
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        try:
            with self.opener.open(urllib.request.Request(self.base + path, data=body), timeout=10) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def csrf(self, html):
        return re.search(r'name="csrf" value="([a-f0-9]+)"', html).group(1)

    def public_names(self):
        return [r["promo"]["name"] for r in promo.cache_for(self.home.paths).public_rows()]

    def test_book_approve_check_in_link_and_withdraw(self):
        bid = self.booking["id"]
        self.assertRegex(self.booking["link"], r"/promotion\?token=[a-f0-9]{32}$")
        code, _ = self.req("/admin/promotions")
        self.assertEqual(code, 302, "the host desk needs a sign-in")
        _, html = self.req("/lineup")
        self.assertNotIn("Synthetic", html, "not public before approval")
        self.assertTrue(self.link.poll_once()["ok"])
        self.assertEqual(self.public_names(), [])
        self.assertEqual([r["ref"] for r in promo.cache_for(self.home.paths).load()["rows"]], [bid],
                         "the set is in the line-up without a name")
        # the host signs in, approves and checks in
        _, html = self.req("/admin/login")
        code, _ = self.req("/admin/login", {"csrf": self.csrf(html), "password": "synthetic-host-password"})
        self.assertEqual(code, 302)
        _, html = self.req("/admin/promotions")
        self.assertIn("awaiting approval", html)
        self.assertIn("NOT checked: not shown", html)
        token = self.csrf(html)
        for action in ("approve", "verify_ticket"):
            code, _ = self.req("/admin/promotions", {"csrf": token, "booking": bid, "action": action})
            self.assertEqual(code, 302, action)
        code, html = self.req("/admin/promotions", {"csrf": token, "booking": bid, "action": "expiry", "days": "999"})
        self.assertEqual(code, 422, "a bad expiry is refused with the page shown")
        code, _ = self.req("/admin/promotions", {"csrf": "0" * 64, "booking": bid, "action": "revoke"})
        self.assertNotEqual(code, 302, "no CSRF token, no change")
        subprocess.run(["php", "-r", "require 'app/bootstrap.php'; query(\"UPDATE bookings SET status='checked_in' WHERE id=?\",['%s']);" % bid],
                       cwd=self.site, env=self.env, check=True)
        _, html = self.req("/lineup")
        self.assertIn("Synthetic &lt;Comic&gt;", html)
        self.assertNotIn("Legal Person", html)
        self.assertNotIn("synthetic@example.test", html)
        self.assertIn('href="https://tickets.example/e/1"', html)
        # the Jetson receives it over the signed link
        self.assertTrue(self.link.poll_once()["ok"])
        self.assertEqual(self.public_names(), ["Synthetic <Comic>"], "drawn as text on air; escaped on the website")
        rows = promo.cache_for(self.home.paths).stage_rows()
        self.assertEqual((rows[0]["ref"], rows[0]["checked_in"], rows[0]["name"]), (bid, True, "Synthetic <Comic>"))
        raw = (self.home.paths.home / "lineup.json").read_text()
        for bit in ("Legal Person", "synthetic@example.test", "330-555-0100"):
            self.assertNotIn(bit, raw)
        self.assertEqual(stat.S_IMODE((self.home.paths.home / "lineup.json").stat().st_mode), 0o600)
        # the performer withdraws with their link: gone from the site, the Jetson and chat
        path = urllib.parse.urlsplit(self.booking["link"])
        _, html = self.req(path.path + "?" + path.query)
        token = re.search(r'name="token" value="([a-f0-9]{32})"', html).group(1)
        code, html = self.req("/promotion", {"csrf": self.csrf(html), "token": token})
        self.assertEqual(code, 200)
        self.assertIn("Promotion withdrawn", html)
        _, html = self.req("/lineup")
        self.assertNotIn("Synthetic", html)
        self.link.poll_once()
        self.assertEqual(self.public_names(), [])
        self.assertEqual(promo.cache_for(self.home.paths).stage_rows()[0]["name"], "")

    def test_overlay_upgrades_a_v3_site_to_the_same_result_and_is_idempotent(self):
        work = Path(tempfile.mkdtemp(prefix="box2-overlay-"))
        self.addCleanup(shutil.rmtree, work, True)
        archive = subprocess.run(["git", "archive", PR5_REF], cwd=sup.REPO, capture_output=True, check=True).stdout
        if subprocess.run(["git", "cat-file", "-e", V3_COMMIT + "^{commit}"], cwd=sup.REPO,
                          capture_output=True).returncode != 0:  # a shallow CI checkout
            subprocess.run(["git", "fetch", "-q", "--depth=1", "origin", V3_COMMIT], cwd=sup.REPO, check=True, timeout=120)
        v3 = subprocess.run(["git", "archive", V3_COMMIT, "web/director"], cwd=sup.REPO, capture_output=True,
                            check=True).stdout
        for d in ("fresh", "upgraded", "v3src"):
            (work / d).mkdir()
        for d in ("fresh", "upgraded"):
            subprocess.run(["tar", "-x", "-C", str(work / d)], input=archive, check=True)
        subprocess.run(["tar", "-x", "-C", str(work / "v3src")], input=v3, check=True)
        run = lambda overlay, site, *a: subprocess.run([sys.executable, str(overlay), str(site), *a],
                                                       capture_output=True, text=True)
        self.assertEqual(run(work / "v3src" / "web" / "director" / "overlay.py", work / "upgraded").returncode, 0)
        self.assertEqual(run(WEB / "overlay.py", work / "upgraded").returncode, 0)
        self.assertEqual(run(WEB / "overlay.py", work / "fresh").returncode, 0)
        self.assertIn("0 file(s) would change", run(WEB / "overlay.py", work / "fresh", "--check").stdout)
        files = lambda root: {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
        a, b = files(work / "fresh"), files(work / "upgraded")
        self.assertEqual(sorted(a), sorted(b))
        self.assertEqual([k for k in a if a[k] != b[k]], [], "an upgraded V3 site equals a fresh install")
        (work / "fresh" / "app" / "views" / "book.php").write_text("<?php // changed by hand\n")
        bad = run(WEB / "overlay.py", work / "fresh")
        self.assertEqual(bad.returncode, 1)
        self.assertIn("Nothing was changed", bad.stderr)

    def test_php_promotion_checks(self):
        shutil.copyfile(WEB / "tests" / "promotion.php", self.site / "tests" / "promotion.php")
        out = subprocess.run(["php", "tests/promotion.php"], cwd=self.site, capture_output=True, text=True, timeout=300,
                             env={k: v for k, v in os.environ.items() if k != "BOX2_CONFIG"})
        self.assertEqual(out.returncode, 0, out.stdout[-1500:] + out.stderr[-1500:])
        self.assertNotIn("FAIL", out.stdout)
        self.assertIn("promotion checks passed", out.stdout)


if __name__ == "__main__":
    unittest.main()
