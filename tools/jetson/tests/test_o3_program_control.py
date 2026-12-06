"""Issue #11 Oration / O3: programs through the shared gateway and the control layer.

A profile is chosen and described as a draft (nothing changes on air), then begun as private practice (a private
rehearsal carrying the program) or on air (which needs the grant for putting the stage on air unless the stage is
already public). A program's details leave the broadcast whenever the room stops supporting it: the mode leaves
the public stage, a private rehearsal starts, or the practice session is finished or cancelled. Private fields
never reach the website, chat, the audit log or the public summary.
"""
import json
import os
import subprocess
import sys
import unittest

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_control  # noqa: E402
import box2_gateway as gw  # noqa: E402
import box2_profiles  # noqa: E402
import box2_sessions  # noqa: E402

SECRET_NOTE = "PRIVATE-NOTE-7731 call my sister after"
CLI = gw.Principal.owner("cli")
CONSOLE = gw.Principal.owner("console")
WEB = gw.Principal("website", "website:owner")
MOD = gw.Principal("twitch", "twitch:41234", frozenset({"moderator"}), "SomeMod")


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.home.set_state(desired="on", view="privacy")  # standby, whatever the hour
        self.clock = Clock()
        self.g = gw.Gateway(self.home.paths, clock=self.clock)

    def configure(self, **gateway):
        cfg = json.loads(self.home.paths.config.read_text())
        cfg["gateway"] = gateway
        self.home.paths.config.write_text(json.dumps(cfg))

    def run_ok(self, p, cid, args=None):
        r = self.g.execute(p, cid, args or {})
        self.assertTrue(r.ok, f"{cid}: {r.reason} {r.message}")
        return r.message

    def mode(self):
        return self.home.decision().mode.value

    def program(self):
        return box2_profiles.ProgramStore(self.home.paths.home).load()

    def scripture(self, p=CLI, rights="public_domain"):
        self.run_ok(p, "profile.select", {"profile": "scripture"})
        values = {"speaker": "Ruth Example", "book": "John", "chapter": "3", "verses": "16-21",
                  "translation": "KJV", "notes": SECRET_NOTE}
        if rights:
            values["rights"] = rights
        self.run_ok(p, "profile.set", {"values": json.dumps(values)})

    def raw_audit(self):
        try:
            return self.home.paths.audit.read_text()
        except OSError:
            return ""


class DraftTests(Base):
    def test_select_describe_preview_change_nothing_on_air(self):
        self.assertIn("scripture", self.run_ok(CLI, "profile.list"))
        self.scripture()
        self.assertEqual(self.mode(), "standby")
        self.assertIsNone(self.program()["live"])
        show = self.run_ok(CLI, "profile.show")
        self.assertIn("Draft: Scripture reading (not on air)", show)
        self.assertIn(SECRET_NOTE, show, "the owner at the Jetson sees their own notes")
        self.assertIn("Ready to go public.", show)
        prev = self.run_ok(CLI, "profile.preview")
        self.assertIn("John 3:16-21", prev)
        self.assertNotIn(SECRET_NOTE, prev, "a private field is never part of what would go on air")
        self.assertEqual(self.mode(), "standby")

    def test_invalid_values_are_refused_whole_and_unknown_profiles_rejected(self):
        self.run_ok(CLI, "profile.select", {"profile": "scripture"})
        r = self.g.execute(CLI, "profile.set", {"values": json.dumps({"speaker": "A", "rights": "probably_fine"})})
        self.assertFalse(r.ok)
        self.assertEqual(self.program()["draft"]["metadata"], {}, "all or nothing")
        r = self.g.execute(CLI, "profile.select", {"profile": "nonesuch"})
        self.assertEqual(r.reason, "refused_by_command")
        r = self.g.execute(CLI, "profile.set", {"values": "[1, 2]"})
        self.assertEqual(r.reason, "refused_by_command")

    def test_news_items_are_labelled_and_reported_items_need_source_and_date(self):
        self.run_ok(CLI, "profile.select", {"profile": "news"})
        r = self.g.execute(CLI, "profile.news.add", {"headline": "Council votes on budget", "kind": "reported"})
        self.assertFalse(r.ok, "reported without a source and date")
        msg = self.run_ok(CLI, "profile.news.add", {"headline": "Council votes on budget", "kind": "reported",
                                                    "source": "AP", "date": "2026-12-05"})
        self.assertIn("REPORTED BY AP", msg)
        self.run_ok(CLI, "profile.news.add", {"headline": "Budget is too timid", "kind": "commentary"})
        prev = self.run_ok(CLI, "profile.preview")
        self.assertIn("COMMENTARY: Budget is too timid", prev)
        self.run_ok(CLI, "profile.news.remove", {"number": 1})
        self.assertEqual(len(self.program()["draft"]["news"]), 1)
        self.assertIn("Draft cleared.", self.run_ok(CLI, "profile.clear"))
        self.assertIsNone(self.program()["draft"])


class PrivatePracticeTests(Base):
    def test_private_practice_needs_no_public_details_and_ends_with_its_session(self):
        self.run_ok(CLI, "profile.select", {"profile": "speech_practice"})
        msg = self.run_ok(CLI, "profile.begin", {"audience": "private", "minutes": 30})
        self.assertIn("private practice", msg)
        self.assertEqual(self.mode(), "private_rehearsal")
        live = self.program()["live"]
        self.assertEqual((live["audience"], live["profile"]), ("private", "speech_practice"))
        session = self.home.store().get(live["session_id"])
        self.assertEqual(session["kind"], box2_sessions.KIND_PRIVATE_REHEARSAL)
        prov = json.loads(session["provenance_json"])
        self.assertEqual(prov["program"]["profile"], "speech_practice")
        self.assertEqual(prov["program"]["program_id"], live["id"])
        self.assertEqual(box2_control.Control(self.home.paths).program_summary("public"), {},
                         "private practice is never in the public status")
        out = self.run_ok(CLI, "session.finish", {})
        self.assertIn("Program ended", out)
        self.assertIsNone(self.program()["live"])
        self.assertEqual(self.program()["ended"][-1]["reason"], "session finished")

    def test_a_rehearsal_that_cannot_start_leaves_no_live_program(self):
        self.run_ok(CLI, "profile.select", {"profile": "scripture"})
        self.home.set_state(desired="off")  # private rehearsal refuses while the stream is off
        r = self.g.execute(CLI, "profile.begin", {"audience": "private"})
        self.assertEqual(r.reason, "refused_by_command")
        self.assertIn("stream is off", r.message)
        data = self.program()
        self.assertIsNone(data["live"], "a refused rehearsal leaves no program behind")
        self.assertEqual(data["ended"][-1]["reason"], "private rehearsal did not start")

    def test_cancel_and_view_changes_end_private_practice(self):
        self.scripture(rights="")
        self.run_ok(CLI, "profile.begin", {"audience": "private"})
        self.assertEqual(self.program()["live"]["audience"], "private")
        self.assertIn("Program ended", self.run_ok(CLI, "session.cancel", {}))
        self.assertIsNone(self.program()["live"])
        self.run_ok(CLI, "profile.begin", {"audience": "private"})
        self.run_ok(CLI, "view.standby", {})
        self.assertIsNone(self.program()["live"], "standby ends the rehearsal and with it the program")

    def test_profile_end_finishes_private_practice(self):
        self.run_ok(CLI, "profile.select", {"profile": "literary"})
        self.run_ok(CLI, "profile.begin", {"audience": "private"})
        sid = self.program()["live"]["session_id"]
        self.run_ok(CLI, "profile.end", {})
        self.assertIsNone(self.program()["live"])
        self.assertNotIn(self.home.store().get(sid)["state"], box2_sessions.ACTIVE_STATES)
        self.assertEqual(self.mode(), "standby")


class PublicProgramTests(Base):
    def test_readings_need_verified_rights_before_going_public(self):
        self.scripture(rights="")
        r = self.g.execute(CLI, "profile.begin", {"audience": "public"})
        self.assertEqual(r.reason, "refused_by_command")
        self.assertIn("rights", r.message)
        self.assertEqual(self.mode(), "standby", "a refused program leaves the room as it was")
        self.run_ok(CLI, "profile.set", {"field": "rights", "value": "unverified"})
        self.assertFalse(self.g.execute(CLI, "profile.begin", {"audience": "public"}).ok)
        self.run_ok(CLI, "profile.set", {"field": "rights", "value": "public_domain"})
        self.run_ok(CLI, "profile.begin", {"audience": "public"})
        self.assertEqual(self.mode(), "public_stage")

    def test_public_program_clears_when_the_room_leaves_the_stage(self):
        for leave in ("view.standby", "view.private", "rehearse.private"):
            with self.subTest(leave=leave):
                self.home.set_state(desired="on", view="privacy", private=None, private_rehearsal=None)
                self.scripture()
                msg = self.run_ok(CLI, "profile.begin", {"audience": "public"})
                self.assertIn("on air", msg)
                self.assertEqual(self.mode(), "public_stage")
                self.assertEqual(box2_control.Control(self.home.paths).program_summary("public"),
                                 {"profile": "scripture", "label": "Scripture reading"})
                self.run_ok(CLI, leave, {"minutes": 5} if leave == "rehearse.private" else {})
                self.assertIsNone(self.program()["live"], leave)
                self.assertEqual(box2_control.Control(self.home.paths).program_summary("public"), {})
                if leave == "rehearse.private":
                    self.run_ok(CLI, "session.cancel", {})

    def test_profile_end_returns_to_the_comedy_presentation_or_takes_the_stage_off_air(self):
        self.scripture()
        self.run_ok(CLI, "profile.begin", {"audience": "public"})
        self.run_ok(CLI, "profile.end", {})
        self.assertIsNone(self.program()["live"])
        self.assertEqual(self.mode(), "public_stage", "stay: the stage continues as the stand-up show")
        self.run_ok(CLI, "profile.begin", {"audience": "public"})
        self.run_ok(CLI, "profile.end", {"then": "standby"})
        self.assertEqual(self.mode(), "standby")

    def test_timed_public_rehearsal_and_recording_carry_the_program(self):
        self.run_ok(CLI, "profile.select", {"profile": "public_address"})
        self.run_ok(CLI, "profile.set", {"values": json.dumps({"speaker": "Ruth Example", "title": "Budget night"})})
        self.run_ok(CLI, "profile.begin", {"audience": "public", "rehearsal_minutes": 15, "record": True})
        self.assertEqual(self.mode(), "public_rehearsal")
        live = self.program()["live"]
        self.assertTrue(live["session_id"])
        s = self.home.store().get(live["session_id"])
        self.assertEqual(s["kind"], box2_sessions.KIND_PUBLIC_PERFORMANCE)
        self.assertEqual(json.loads(s["provenance_json"])["program"]["profile"], "public_address")
        self.run_ok(CLI, "record.stop", {})
        self.assertIsNotNone(self.program()["live"], "stopping the recording leaves the program on air")
        self.run_ok(CLI, "view.standby", {})
        self.assertIsNone(self.program()["live"])

    def test_one_program_at_a_time_and_unavailable_profiles_refused(self):
        self.scripture()
        self.run_ok(CLI, "profile.begin", {"audience": "public"})
        r = self.g.execute(CLI, "profile.begin", {"audience": "public"})
        self.assertIn("already live", r.message)
        self.run_ok(CLI, "profile.end", {"then": "standby"})
        r = self.g.execute(CLI, "profile.select", {"profile": "piano"})
        self.assertIn("not available", r.message, "piano waits for an instrument-audio design")
        self.assertEqual(self.mode(), "standby")

    def test_stand_up_profile_keeps_the_comedy_presentation(self):
        self.run_ok(CLI, "profile.select", {"profile": "standup"})
        self.run_ok(CLI, "profile.begin", {"audience": "public"})
        self.assertEqual(self.mode(), "public_stage")
        catalog = box2_profiles.load_catalog({})
        self.assertIsNone(box2_profiles.public_view(catalog, self.program()["live"], 0.0, ()),
                          "stand-up is the legacy presentation")


class AuthorityTests(Base):
    def test_remote_sources_need_profile_manage_and_never_get_it_by_default(self):
        self.configure(sources={"website": {"enabled": True}})
        r = self.g.execute(WEB, "profile.select", {"profile": "scripture"})
        self.assertEqual(r.reason, "capability")
        self.assertNotIn("profile.manage", gw.SENSITIVE, "describing a program is not itself sensitive")
        for src in gw.DEFAULT_SOURCE_CAPS.values():
            self.assertNotIn("profile.manage", src)
        for role in gw.DEFAULT_ROLE_CAPS.values():
            self.assertNotIn("profile.manage", role)

    def test_selecting_a_profile_never_grants_what_beginning_needs(self):
        self.configure(sources={"website": {"enabled": True,
                                            "capabilities": ["status.read", "view.safe", "capture.stop",
                                                             "profile.manage"]}})
        self.scripture(p=WEB)
        r = self.g.execute(WEB, "profile.begin", {"audience": "public", "confirm_public": True})
        self.assertFalse(r.ok)
        self.assertIn("view.public", r.message)
        r = self.g.execute(WEB, "profile.begin", {"audience": "private"})
        self.assertIn("capture.private", r.message)
        self.assertEqual(self.mode(), "standby")
        self.assertIsNone(self.program()["live"])
        self.g.ledger.grant("website:owner", "view.public", "owner", self.clock(), self.clock() + 3600)
        r = self.g.execute(WEB, "profile.begin", {"audience": "public"})
        self.assertIn("Tick the confirmation", r.message, "the website confirms, like the console")
        r = self.g.execute(WEB, "profile.begin", {"audience": "public", "record": True, "confirm_public": True})
        self.assertIn("capture.public", r.message)
        self.clock.t += 20
        self.run_ok(WEB, "profile.begin", {"audience": "public", "confirm_public": True})
        self.assertEqual(self.mode(), "public_stage")
        self.run_ok(WEB, "profile.end", {"then": "standby"})
        self.assertEqual(self.mode(), "standby")

    def test_already_public_stage_needs_only_profile_manage(self):
        self.configure(sources={"website": {"enabled": True, "capabilities": ["profile.manage"]}})
        self.run_ok(CLI, "view.stage", {})
        self.scripture(p=WEB)
        self.run_ok(WEB, "profile.begin", {"audience": "public"})
        self.assertEqual(self.program()["live"]["audience"], "public")
        r = self.g.execute(WEB, "profile.end", {"then": "standby"})
        self.assertIn("view.safe", r.message, "taking the stage off air is its own capability")
        self.run_ok(WEB, "profile.end", {})
        self.assertEqual(self.mode(), "public_stage")

    def test_ending_private_practice_remotely_needs_capture_stop(self):
        self.configure(sources={"website": {"enabled": True, "capabilities": ["profile.manage"]}})
        self.run_ok(CLI, "profile.select", {"profile": "speech_practice"})
        self.run_ok(CLI, "profile.begin", {"audience": "private"})
        r = self.g.execute(WEB, "profile.end", {})
        self.assertIn("capture.stop", r.message)
        self.assertIsNotNone(self.program()["live"])
        self.run_ok(CLI, "profile.end", {})

    def test_chat_selects_a_profile_and_replies_without_describing_it(self):
        self.configure(sources={"twitch": {"enabled": True, "roles": {"moderator": ["public.read", "profile.manage"]}}})
        self.assertEqual(gw.parse_chat("!b2 profile scripture"), ("profile.select", {"profile": "scripture"}))
        r = self.g.chat(MOD, "!b2 profile scripture", sent_epoch=self.clock())
        self.assertTrue(r.ok, r.message)
        self.assertEqual(r.message, "Done.")
        self.assertEqual(self.program()["draft"]["profile"], "scripture")
        self.assertEqual(self.mode(), "standby")
        r = self.g.chat(MOD, "!b2 endprogram", sent_epoch=self.clock())
        self.assertFalse(r.ok, "nothing is live")


class PrivacyTests(Base):
    def test_private_fields_never_reach_remote_sources_audit_or_public_status(self):
        self.configure(sources={"website": {"enabled": True, "capabilities": ["profile.manage", "status.read"]}})
        self.scripture(p=CLI)
        web_show = self.run_ok(WEB, "profile.show")
        self.assertNotIn(SECRET_NOTE, web_show)
        self.assertIn("private, shown only on the Jetson", web_show)
        self.assertIn(SECRET_NOTE, self.run_ok(CONSOLE, "profile.show"))
        self.run_ok(CLI, "profile.begin", {"audience": "public"})
        self.run_ok(CLI, "profile.end", {"then": "standby"})
        audit = self.raw_audit()
        self.assertIn("program_begin", audit)
        self.assertIn("program_end", audit)
        for leak in (SECRET_NOTE, "Ruth Example", "16-21"):
            self.assertNotIn(leak, audit, "the audit records what happened, never what was entered")
        for e in self.home.audit_events():
            if e.get("command") == "profile.set":
                self.assertNotIn("value", e.get("args", {}))
                self.assertNotIn("values", e.get("args", {}))

    def test_ended_programs_keep_no_metadata(self):
        self.scripture()
        self.run_ok(CLI, "profile.begin", {"audience": "public"})
        self.run_ok(CLI, "view.standby", {})
        data = self.program()
        self.assertIsNone(data["live"])
        self.assertNotIn("metadata", json.dumps(data["ended"]))
        self.assertNotIn("Ruth Example", json.dumps(data["ended"]))
        self.assertEqual(data["ended"][-1]["reason"], "operator changed mode (standby)")
        self.assertIsNotNone(data["draft"], "the draft stays for next time; only the live copy is cleared")

    def test_status_carries_the_owner_summary_locally(self):
        self.scripture()
        st = box2_control.Control(self.home.paths).status()
        self.assertEqual(st["program"]["draft"]["profile"], "scripture")
        self.assertIsNone(st["program"]["live"])


class CliTests(Base):
    def cli(self, *args, ok=True):
        env = dict(os.environ, BOX2_HOME=str(self.home.paths.home))
        r = subprocess.run([sys.executable, str(sup.JETSON / "box2_stream.py"), "profile", *args],
                           capture_output=True, text=True, timeout=60, env=env)
        if ok:
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        else:
            self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        return r.stdout + r.stderr

    def test_the_owner_flow_from_the_command_line(self):
        self.assertIn("speech_practice", self.cli("list"))
        self.cli("select", "scripture")
        self.assertIn("required to go public", self.cli("fields"))
        self.cli("set", "speaker=Ruth Example", "book=John", "chapter=3", "verses=16-21", "translation=KJV",
                 f"notes={SECRET_NOTE}")
        self.assertIn("rights", self.cli("begin", "public", ok=False), "rights are not verified yet")
        self.assertEqual(self.mode(), "standby")
        png = self.home.root / "preview.png"
        out = self.cli("preview", "--png", str(png))
        self.assertIn("Lower third: Ruth Example / John 3:16-21 - KJV", out)
        self.assertNotIn(SECRET_NOTE, out)
        self.assertGreater(png.stat().st_size, 1000)
        self.assertIn("exists", self.cli("preview", "--png", str(png), ok=False), "never overwrites a file")
        self.cli("set", "rights=public_domain")
        self.assertIn("on air", self.cli("begin", "public"))
        self.assertEqual(self.mode(), "public_stage")
        self.assertIn("Program ended", self.cli("end", "--then", "standby"))
        self.assertEqual(self.mode(), "standby")
        self.assertIn("FIELD=VALUE", self.cli("set", "speaker", ok=False))

    def test_news_and_private_practice_from_the_command_line(self):
        self.cli("select", "news")
        self.cli("news", "add", "Council votes on budget", "--kind", "reported", "--source", "AP",
                 "--date", "2026-12-05")
        self.cli("news", "add", "Budget is too timid", "--kind", "commentary")
        out = self.cli("preview")
        self.assertIn("REPORTED BY AP, Dec 5: Council votes on budget", out)
        self.assertIn("COMMENTARY: Budget is too timid", out)
        self.cli("news", "remove", "2")
        self.assertIn("private practice", self.cli("begin", "private", "--minutes", "10"))
        self.assertEqual(self.mode(), "private_rehearsal")
        self.cli("end")
        self.assertEqual(self.mode(), "standby")


if __name__ == "__main__":
    unittest.main()
