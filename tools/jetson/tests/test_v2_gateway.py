"""Issue #11 / V2: the shared command gateway.

Authorization (sources, roles, owner grants, sensitive capabilities), revocation and expiry, the kill switch,
signed envelopes (signature, key revocation, audience and direction, expiry, replay), argument validation,
chat grammar and staleness, public read-only commands that never disclose private use, rate limits, audit and
the owner CLI. No network, Twitch or website is involved.
"""
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timezone

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_control  # noqa: E402
import box2_gateway as gw  # noqa: E402

SECRET = gw.decode_secret(gw.new_secret())
MOD = frozenset({"moderator"})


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

    def configure(self, **gateway):
        cfg = json.loads(self.home.paths.config.read_text())
        cfg["gateway"] = gateway
        self.home.paths.config.write_text(json.dumps(cfg))

    def gateway(self, **kw):
        return gw.Gateway(self.home.paths, clock=self.clock, **kw)

    def events(self):
        return [e for e in self.home.audit_events() if e["event"] == "gateway_command"]

    def mode(self):
        return self.home.decision().mode.value


class AuthorizationTests(Base):
    def test_remote_sources_ship_off_and_local_owner_is_never_blocked(self):
        g = self.gateway()
        r = g.execute(gw.Principal("website", "website:owner"), "view.private")
        self.assertEqual((r.ok, r.reason), (False, "source_disabled"))
        self.assertEqual(self.mode(), "standby", "nothing changed")
        self.assertEqual(self.events()[-1]["reason"], "source_disabled")
        r = g.execute(gw.Principal.owner("console"), "view.private")
        self.assertTrue(r.ok, r.message)
        self.assertEqual(self.mode(), "private")

    def test_website_defaults_are_safe_and_sensitive_needs_a_named_grant(self):
        self.configure(sources={"website": {"enabled": True,
                                            "capabilities": ["status.read", "view.safe", "view.public"]}})
        g = self.gateway()
        self.assertIn("view.public: ignored", " ".join(g.config().problems).replace("lists ", ""))
        web = gw.Principal("website", "website:owner")
        self.assertTrue(g.execute(web, "view.private").ok)
        r = g.execute(web, "view.stage", {"confirm_public": True})
        self.assertEqual((r.ok, r.reason), (False, "capability"))
        self.assertIn("owner grant", r.message)
        g.ledger.grant("website:owner", "view.public", "owner", self.clock(), self.clock() + 3600)
        r = g.execute(web, "view.stage")
        self.assertEqual((r.ok, r.reason), (False, "confirm"), "the website must confirm, like the console")
        r = g.execute(web, "view.stage", {"confirm_public": True})
        self.assertTrue(r.ok, r.message)
        self.assertEqual(self.mode(), "public_stage")
        self.clock.t += 3601
        r = g.execute(web, "view.stage", {"confirm_public": True})
        self.assertEqual(r.reason, "capability", "the grant expired")
        g.ledger.grant("website:*", "view.public", "owner", self.clock())
        self.clock.t += 20
        self.assertTrue(g.execute(web, "view.stage", {"confirm_public": True}).ok, "website:* covers any admin")
        self.assertEqual(g.ledger.revoke("website:*", "view.public", "owner", self.clock()), 1)
        self.clock.t += 20
        self.assertEqual(g.execute(web, "view.stage", {"confirm_public": True}).reason, "capability", "revoked")

    def test_a_moderator_role_never_grants_capture_or_public_visibility(self):
        self.configure(sources={"twitch": {"enabled": True, "roles": {
            "moderator": ["public.read", "view.safe", "capture.private", "view.public", "capture.public",
                          "stream.on", "view.auto"]}}})
        g = self.gateway()
        self.assertTrue(any("never grants" in p for p in g.config().problems))
        mod = gw.Principal("twitch", "twitch:41234", MOD, "SomeMod")
        caps = g.capabilities(mod)
        self.assertFalse(caps & gw.SENSITIVE, caps)
        for text in ("!b2 stage confirm", "!b2 auto confirm"):
            r = g.chat(mod, text)
            self.assertEqual((r.ok, r.reason), (False, "capability"), text)
        r = g.execute(mod, "rehearse.private", {"minutes": 10})
        self.assertEqual(r.reason, "capability")
        self.assertEqual(self.mode(), "standby")
        self.assertTrue(g.chat(mod, "!b2 private").ok, "the owner put view.safe in the moderator role")
        with self.assertRaises(gw.GatewayError):
            g.ledger.grant("twitch:*", "view.public", "owner", self.clock())
        g.ledger.grant("twitch:41234", "view.public", "owner", self.clock())
        self.assertTrue(g.chat(mod, "!b2 stage confirm").ok, "only a named owner grant allows it")
        self.assertEqual(self.mode(), "public_stage")
        refusal = [e for e in self.events() if e["reason"] == "capability"][0]
        self.assertEqual((refusal["subject"], refusal["display"]), ("twitch:41234", "SomeMod"))

    def test_finish_into_the_schedule_needs_view_auto(self):
        self.configure(sources={"website": {"enabled": True}})
        g = self.gateway()
        g.execute(gw.Principal.owner("console"), "rehearse.private", {"minutes": 5})
        web = gw.Principal("website", "website:owner")
        r = g.execute(web, "session.finish", {"then": "auto"})
        self.assertFalse(r.ok)
        self.assertIn("view.auto", r.message)
        self.assertEqual(self.mode(), "private_rehearsal")
        r = g.execute(web, "session.finish", {"then": "standby"})
        self.assertTrue(r.ok, r.message)
        self.assertEqual(self.mode(), "standby")

    def test_mode_policy_arguments_and_audit_hygiene(self):
        self.configure(sources={"website": {"enabled": True}})
        g = self.gateway()
        owner = gw.Principal.owner("console")
        r = g.execute(owner, "record.start", {"title": "x"})
        self.assertEqual(r.reason, "mode", "public recording only in a public mode")
        r = g.execute(owner, "rehearse.private", {"minutes": "lots"})
        self.assertEqual(r.reason, "args")
        r = g.execute(owner, "rehearse.private", {"minutes": 5, "shell": "rm -rf /"})
        self.assertEqual(r.reason, "args")
        r = g.execute(owner, "rehearse.private", {"minutes": 5, "title": "secret\x00title about my aunt\n",
                                                  "guest_consent": "form #3"})
        self.assertTrue(r.ok, r.message)
        text = json.dumps(self.events())
        self.assertNotIn("my aunt", text, "titles never reach the gateway audit")
        self.assertNotIn("form #3", text, "the M5 command layer records the consent reference itself")
        self.assertNotIn("rm -rf", text, "refused values are not logged, only argument names")
        for cid in ("shell", "ptz.move", "config.set", "sessions.delete", "firmware"):
            self.assertEqual(g.execute(gw.Principal("website", "website:owner"), cid).reason, "unknown_command")

    def test_malformed_gateway_config_fails_closed(self):
        cfg = json.loads(self.home.paths.config.read_text())
        cfg["gateway"] = ["enabled"]
        self.home.paths.config.write_text(json.dumps(cfg))
        g = self.gateway()
        self.assertTrue(g.config().problems)
        self.assertEqual(g.execute(gw.Principal("website", "website:owner"), "status").reason, "source_disabled")
        self.assertTrue(g.execute(gw.Principal.owner("cli"), "status").ok)


class KillSwitchTests(Base):
    def test_pause_all_one_source_or_one_command_and_local_unaffected(self):
        self.configure(sources={"website": {"enabled": True}, "twitch": {"enabled": True}})
        c = self.home.control()
        import box2_gateway_cli as cli
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["off"], c)
        g = self.gateway()
        web, mod = gw.Principal("website", "website:owner"), gw.Principal("twitch", "twitch:9", MOD)
        self.assertEqual(g.execute(web, "view.private").reason, "kill_switch")
        self.assertTrue(g.execute(gw.Principal.owner("console"), "view.private").ok)
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["on"], c)
            cli.main(["off", "--source", "twitch"], c)
        self.assertTrue(g.execute(web, "view.standby").ok)
        self.assertEqual(g.execute(mod, "status").reason, "kill_switch")
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["on", "--source", "twitch"], c)
            cli.main(["off", "--command", "view.private"], c)
        self.assertEqual(g.execute(web, "view.private").reason, "command_disabled")
        self.assertTrue(g.execute(mod, "status").ok)
        self.assertEqual(self.home.state()["gateway"]["commands_off"], ["view.private"], "survives a restart")
        cmds = [e["command"] for e in self.home.audit_events() if e["event"] == "operator_command"]
        self.assertIn("gateway-off", cmds)


class EnvelopeTests(Base):
    def body(self, **kw):
        b = {"v": 1, "typ": "command", "aud": "box2-jetson", "id": os.urandom(12).hex(), "iat": self.clock(),
             "exp": self.clock() + 60, "src": "website", "sub": "owner", "cmd": "view.private", "args": {}}
        b.update(kw)
        return b

    def setUp(self):
        super().setUp()
        self.configure(sources={"website": {"enabled": True}})
        self.g = self.gateway()
        self.keys = {"k1": SECRET}

    def run_env(self, env, **kw):
        return self.g.execute_envelope(env, self.keys, **kw)

    def test_valid_once_then_replay_refused(self):
        env = gw.seal(SECRET, "k1", "command", self.body())
        r = self.run_env(env)
        self.assertTrue(r.ok, r.message)
        self.assertEqual(self.mode(), "private")
        self.home.set_state(private=None)
        r = self.run_env(env)
        self.assertEqual((r.ok, r.reason), (False, "replay"))
        self.assertEqual(self.mode(), "standby", "the replay changed nothing")
        ev = [e for e in self.events() if e.get("envelope")]
        self.assertEqual(ev[0]["subject"], "website:owner")

    def test_expired_future_too_long_tampered_wrong_key_revoked_and_direction(self):
        t = self.clock()
        cases = {
            "expired": gw.seal(SECRET, "k1", "command", self.body(iat=t - 100, exp=t - 1)),
            "future": gw.seal(SECRET, "k1", "command", self.body(iat=t + 300, exp=t + 360)),
            "too long": gw.seal(SECRET, "k1", "command", self.body(exp=t + 3600)),
        }
        for name, env in cases.items():
            self.assertEqual(self.run_env(env).reason, "expired", name)
        env = gw.seal(SECRET, "k1", "command", self.body())
        env["body"] = env["body"].replace("view.private", "view.stage")
        self.assertEqual(self.run_env(env).reason, "signature", "tampered")
        other = gw.decode_secret(gw.new_secret())
        self.assertEqual(self.run_env(gw.seal(other, "k1", "command", self.body())).reason, "signature")
        self.assertEqual(self.run_env(gw.seal(SECRET, "k9", "command", self.body())).reason, "key")
        self.assertEqual(self.run_env(gw.seal(SECRET, "k1", "command", self.body()), revoked=["k1"]).reason, "key")
        status = gw.seal(SECRET, "k1", "status", self.body(typ="status"))
        self.assertEqual(self.run_env(status).reason, "signature", "a status envelope is never a command")
        self.assertEqual(self.run_env(gw.seal(SECRET, "k1", "command", self.body(aud="someone-else"))).reason,
                         "audience")
        for bad in (None, {"kid": "k1"}, {"kid": "k1", "body": "x" * 20000, "sig": "0"}):
            self.assertEqual(self.run_env(bad).reason, "format")
        self.assertEqual(self.mode(), "standby", "none of them changed anything")

    def test_envelope_runs_the_same_policy(self):
        r = self.run_env(gw.seal(SECRET, "k1", "command", self.body(cmd="view.stage", args={"confirm_public": True})))
        self.assertEqual(r.reason, "capability")
        r = self.run_env(gw.seal(SECRET, "k1", "command", self.body(src="twitch")))
        self.assertEqual(r.reason, "source")


class ChatTests(Base):
    def setUp(self):
        super().setUp()
        self.configure(sources={"twitch": {"enabled": True}})
        self.g = self.gateway()
        self.viewer = gw.Principal("twitch", "twitch:777", frozenset({"viewer"}))

    def test_grammar(self):
        self.assertEqual(gw.parse_chat("!time"), ("public.time", {}))
        self.assertEqual(gw.parse_chat("  !COMIC "), ("public.comic", {}))
        self.assertEqual(gw.parse_chat("!b2 extend 2"), ("timer.extend", {"minutes": "2"}))
        self.assertEqual(gw.parse_chat("!b2 stage confirm"), ("view.stage", {"confirm_public": True}))
        for text in ("hello", "!b2", "!b2 rm -rf", "!b2 standby now", "!unknown", "!time; !b2 stage", "!b2 ptz 1 2"):
            self.assertIsNone(gw.parse_chat(text), text)

    def test_stale_messages_are_dropped_not_queued(self):
        mod = gw.Principal("twitch", "twitch:5", MOD)
        self.assertIsNone(self.g.chat(mod, "!b2 status", sent_epoch=self.clock() - 120))
        self.assertEqual(self.events()[-1]["reason"], "stale")
        self.assertTrue(self.g.chat(mod, "!b2 status", sent_epoch=self.clock() - 2).ok)

    def test_public_commands_never_disclose_private_use(self):
        replies = {}
        for view, extra in (("standby", {"view": "privacy", "private": None}),
                            ("private", {"view": "privacy", "private": True})):
            self.home.set_state(**extra)
            replies[view] = []
            for i, cmd in enumerate(("!comic", "!socials", "!tickets", "!next")):
                self.clock.t += 31
                replies[view].append(self.g.chat(self.viewer, cmd).message)
        self.assertEqual(replies["standby"], replies["private"])
        g2 = self.gateway(info_provider=lambda kind, ctx: f"SECRET {kind} info")
        self.home.set_state(view="privacy", private=True)
        self.clock.t += 60
        self.assertNotIn("SECRET", g2.chat(self.viewer, "!comic").message, "the provider is not asked in private")
        self.home.set_state(view="stage", private=None)
        self.clock.t += 60
        self.assertEqual(g2.chat(self.viewer, "!comic").message, "SECRET comic info")

    def test_moderator_status_in_a_private_rehearsal_is_neutral(self):
        gw.Gateway(self.home.paths).execute(gw.Principal.owner("console"), "rehearse.private", {"minutes": 5})
        self.assertEqual(self.mode(), "private_rehearsal")
        msg = self.g.chat(gw.Principal("twitch", "twitch:5", MOD), "!b2 status").message
        self.assertIn("not live", msg)
        for word in ("rivate", "ehears", "ecord"):
            self.assertNotIn(word, msg)

    def test_time_is_zoned_and_dst_safe(self):
        self.clock.t = datetime(2026, 7, 4, 1, 30, tzinfo=timezone.utc).timestamp()
        self.assertEqual(self.g.chat(self.viewer, "!time").message, "It is 9:30 PM EDT at BOX 2.")
        self.clock.t = datetime(2026, 12, 6, 2, 30, tzinfo=timezone.utc).timestamp()
        self.assertEqual(self.g.chat(self.viewer, "!time").message, "It is 9:30 PM EST at BOX 2.")
        self.clock.t = datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc).timestamp()  # 1:30 EDT, fall-back night
        self.assertIn("The show is on now", self.g.chat(self.viewer, "!next").message)
        self.clock.t = datetime(2026, 11, 1, 7, 30, tzinfo=timezone.utc).timestamp()  # 2:30 EST: after the show
        self.assertIn("Next show: Sun Nov 1, 9:00 PM EST", self.g.chat(self.viewer, "!next").message)

    def test_rate_limits(self):
        self.assertTrue(self.g.chat(self.viewer, "!time").ok)
        r = self.g.chat(self.viewer, "!time")
        self.assertEqual((r.ok, r.reason, r.message), (False, "rate", ""), "cooldown: no reply")
        other = gw.Principal("twitch", "twitch:778", frozenset({"viewer"}))
        self.assertEqual(self.g.chat(other, "!time").reason, "rate", "a global cooldown per command too")
        self.clock.t += 31
        self.assertTrue(self.g.chat(other, "!time").ok)
        self.assertFalse([e for e in self.events() if e["command"] == "public.time"], "public reads are not logged")
        self.configure(sources={"twitch": {"enabled": True}})
        g = self.gateway()
        g.ledger.grant("twitch:5", "view.public", "owner", self.clock())
        mod = gw.Principal("twitch", "twitch:5", MOD)
        self.assertTrue(g.chat(mod, "!b2 stage confirm").ok)
        self.assertEqual(g.chat(mod, "!b2 stage confirm").reason, "rate")


class GatewayCliTests(Base):
    def cli(self, *args, rc=0):
        env = dict(os.environ, BOX2_HOME=str(self.home.paths.home))
        out = subprocess.run([sys.executable, str(sup.JETSON / "box2_stream.py"), "gateway", *args],
                             capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(out.returncode, rc, out.stdout + out.stderr)
        return out

    def test_grant_try_revoke_status(self):
        self.configure(sources={"twitch": {"enabled": True}})
        self.assertIn("REFUSED (capability)", self.cli("try", "twitch:5", "--roles", "moderator",
                                                       "!b2 stage confirm").stdout)
        out = self.cli("grant", "twitch:5", "view.public", "--hours", "4", "--note", "Fri host")
        self.assertIn("SENSITIVE", out.stdout)
        self.assertIn("ALLOWED", self.cli("try", "twitch:5", "--roles", "moderator", "!b2 stage confirm").stdout)
        self.assertEqual(self.mode(), "standby", "try never executes")
        self.assertIn("Fri host", self.cli("grants").stdout)
        self.assertIn("Revoked 1", self.cli("revoke", "twitch:5").stdout)
        self.assertIn("revoked", self.cli("grants", "--all").stdout)
        self.assertIn("Refused", self.cli("grant", "twitch:*", "capture.private", rc=2).stderr)
        self.assertIn("Refused", self.cli("grant", "twitch:5", "shell", rc=2).stderr)
        st = json.loads(self.cli("status", "--json").stdout)
        self.assertTrue(st["sources"]["twitch"]["enabled"])
        self.assertEqual(oct((self.home.paths.home / "gateway.db").stat().st_mode & 0o777), "0o600")
        self.assertIn("SENSITIVE", self.cli("capabilities").stdout)


if __name__ == "__main__":
    unittest.main()
