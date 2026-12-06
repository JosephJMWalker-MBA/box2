"""D1 (Issue #11, K1): the console's on-air line follows the authority's separate room video and audio flags.

Before this fix the console read "ON AIR: stage camera and microphone (PUBLIC)" whenever the room camera *or*
the microphone was on air, so standby (wall-sign camera, no room sound) looked like the public stage.
"""
import itertools
import json
import unittest

try:
    from tools.jetson.tests import m5_support as sup  # noqa: F401
    from tools.jetson.tests.test_m5_console import ConsoleTestBase
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore  # noqa: F401
    from tests.test_m5_console import ConsoleTestBase  # type: ignore

import box2_authority as ba  # noqa: E402
import box2_console  # noqa: E402

MODES = [m for m in ba.OperatingMode]


def policies():
    for mute, captions in itertools.product((True, False), (True, False)):
        yield ba.AuthorityPolicy.from_config({"mute_mic_in_privacy": mute, "live_captions_enabled": captions})


class OnAirLineTests(unittest.TestCase):
    def line(self, mode, policy):
        auths = ba.authorities_for(mode, policy).as_dict()
        return auths, box2_console.on_air_line(mode.value, auths)

    def test_standby_is_the_wall_sign_without_room_sound(self):
        _, (text, cls) = self.line(ba.OperatingMode.STANDBY, ba.AuthorityPolicy())
        self.assertEqual(cls, "sign")
        self.assertIn("wall sign", text)
        self.assertIn("No room sound", text)
        self.assertNotIn("microphone", text)
        self.assertNotIn("PUBLIC", text)

    def test_standby_with_the_microphone_left_on_says_so(self):
        policy = ba.AuthorityPolicy.from_config({"mute_mic_in_privacy": False})
        _, (text, cls) = self.line(ba.OperatingMode.STANDBY, policy)
        self.assertEqual(cls, "public")
        self.assertIn("wall sign", text)
        self.assertIn("microphone", text)

    def test_public_modes_are_unchanged(self):
        for mode in ba.PUBLIC_MODES:
            _, (text, cls) = self.line(mode, ba.AuthorityPolicy())
            self.assertEqual((text, cls), ("ON AIR: stage camera and microphone (PUBLIC)", "public"))

    def test_private_modes_and_off_are_unchanged(self):
        for mode in (ba.OperatingMode.PRIVATE, ba.OperatingMode.PRIVATE_REHEARSAL):
            _, (text, cls) = self.line(mode, ba.AuthorityPolicy())
            self.assertEqual(cls, "private")
            self.assertIn("house programming only", text)
        _, (text, cls) = self.line(ba.OperatingMode.OFF, ba.AuthorityPolicy())
        self.assertEqual(cls, "off")

    def test_never_understates_for_any_mode_and_policy(self):
        for mode, policy in itertools.product(MODES, policies()):
            with self.subTest(mode=mode.value, policy=policy):
                auths, (text, cls) = self.line(mode, policy)
                if mode == ba.OperatingMode.OFF:
                    continue
                if auths["room_audio"]:
                    self.assertIn("microphone", text)
                    self.assertEqual(cls, "public")
                if auths["room_video"]:
                    self.assertIn("camera", text)
                    self.assertNotEqual(cls, "private")
                if not (auths["room_video"] or auths["room_audio"]):
                    self.assertIn("Nothing from the room", text)
                    self.assertNotIn("camera", text)
                    self.assertNotIn("microphone", text)

    def test_unknown_mode_falls_back_to_the_flags(self):
        self.assertEqual(box2_console.on_air_line("mystery", {"room_video": True, "room_audio": True})[1], "public")
        self.assertIn("microphone", box2_console.on_air_line("mystery", {"room_audio": True})[0])


class ConsoleStandbyTests(ConsoleTestBase):
    def test_dashboard_and_status_api_in_standby(self):
        self.login()
        self.post("/action/restore-standby")
        self.assertEqual(self.home.decision().mode.value, "standby")
        _, page = self.request("GET", "/")
        self.assertIn(b"room camera framed on the wall sign", page)
        self.assertNotIn(b"ON AIR: stage camera and microphone", page)
        self.assertIn(b"air-sign", page)
        _, status = self.request("GET", "/api/status")
        st = json.loads(status)
        self.assertEqual(st["air_class"], "sign")
        self.assertIn("No room sound", st["on_air_text"])
        self.assertEqual(st["on_air"], "room camera (wall sign), house programming",
                         "the console agrees with the authority's own on-air text")

    def test_stylesheet_has_the_sign_state(self):
        _, css = self.request("GET", "/static/console.css", cookie=False)
        self.assertIn(b".status.air-sign", css)


if __name__ == "__main__":
    unittest.main()
