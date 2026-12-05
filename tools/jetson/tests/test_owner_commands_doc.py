"""The owner's runbooks are executable: every command in them is run, or at least spell-checked.

Each ```bash block in the checked documents must be preceded by one marker line:

* ``<!-- verify: run -->``      every line is a ``box2-stream`` command that must exit 0;
* ``<!-- verify: refuses -->``  every line is a ``box2-stream`` command that must exit 2 with "Refused";
* ``<!-- verify: syntax -->``   not run (needs a person, the network, systemd or a long-running server);
                                every ``box2-stream`` command named in it must exist.

The run is what the owner does: the program is installed with ``install_service.sh`` into a temporary
home (``~/box2-stream``), and each command runs as ``python3 ~/box2-stream/box2_stream.py ...`` in the
order of the document. No camera, NVR, network or stream service is involved. A session with the example
id used in the document, a broadcast ring and an audit history are seeded so that review, export,
preservation and deletion act on real files.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_authority  # noqa: E402
import box2_control  # noqa: E402
import box2_session_cli  # noqa: E402
import box2_sessions as bs  # noqa: E402
import box2_transcribe  # noqa: E402

RUNBOOKS = sup.REPO / "docs" / "runbooks"
OWNER = RUNBOOKS / "OWNER_COMMANDS.md"
MODES = RUNBOOKS / "OPERATING_MODES.md"
EXAMPLE_ID = "20261205-214501-pr-3f9a"
FAKE_PASSWORD, FAKE_KEY = "nvr-pass-DOC-7731", "live_doc_streamkey_5521"
MARKER = re.compile(r"^<!-- verify: (run|refuses|syntax) -->$")
FAST = {"dry-run": "8", "capture-selftest": "5"}  # shorter runs; the commands are otherwise as written


def bash_blocks(path):
    """[(marker or None, first line number, [lines])] for every ```bash block."""
    lines = Path(path).read_text().splitlines()
    out, i = [], 0
    while i < len(lines):
        if lines[i].strip() == "```bash":
            prev = lines[i - 1].strip() if i else ""
            m = MARKER.match(prev)
            body, j = [], i + 1
            while j < len(lines) and lines[j].strip() != "```":
                body.append(lines[j])
                j += 1
            out.append((m.group(1) if m else None, i + 1, body))
            i = j
        i += 1
    return out


def known_commands():
    src = (sup.JETSON / "box2_stream.py").read_text()
    main = src[src.index("\ndef main():"):]
    names = set(re.findall(r"command == '([a-z0-9-]+)'", main))
    for group in re.findall(r"command in \(([^)]*)\)", main):
        names.update(re.findall(r"'([a-z0-9-]+)'", group))
    names.update(box2_session_cli.COMMANDS)
    names.discard("dry-run-child")  # internal
    return names


def commands_named(text):
    # "-C ~ box2-stream stage-director" in a tar command lists folders; it is not a command.
    # Paths (~/box2-stream/...) and folder lists are not commands.
    return re.findall(r"(?<![\w/.~-])(?<!~ )box2-stream ([a-z][a-z0-9-]*)", text)


class Sandbox:
    """An installed copy in a temporary home, with production-shaped settings and fake credentials."""

    def __init__(self, testcase):
        self.root = Path(tempfile.mkdtemp(prefix="box2-ownerdoc-"))
        testcase.addCleanup(shutil.rmtree, self.root, True)
        inst = subprocess.run(["bash", str(sup.JETSON / "install_service.sh"), "--prefix", str(self.root),
                               "--no-systemd"], capture_output=True, text=True, timeout=300, env=self.env())
        testcase.assertEqual(inst.returncode, 0, inst.stdout[-2000:] + inst.stderr[-2000:])
        self.prog = self.root / "box2-stream"
        self.ssd = self.root / "ssd"
        self.paths = box2_control.Paths.from_home(self.prog)
        cfg = json.loads((self.prog / "config.json.example").read_text())
        cfg.update(nvr_mac="02:00:5e:00:53:01", nvr_password=FAKE_PASSWORD, twitch_key=FAKE_KEY,
                   clip_dir=str(self.ssd / "box2-clips"), music_dir=str(self.ssd / "media" / "box2-music"),
                   sessions={"dir": str(self.ssd / "box2-sessions"), "asr_engine": "none"})
        self.paths.config.write_text(json.dumps(cfg, indent=1))
        os.chmod(self.paths.config, 0o600)
        self.paths.state.write_text(json.dumps({"desired": "on", "view": "auto"}))

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items() if k not in ("BOX2_HOME", "BOX2_STAGE_DIR")}
        # "python3" (in the installer and in the documented commands) is the interpreter running these tests.
        env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
        env.update(HOME=str(self.root), TMPDIR=str(self.root), **extra)
        return env

    def run(self, line):
        """One documented line, exactly as the owner types it (``box2-stream`` = the installed program)."""
        for cmd, secs in FAST.items():
            if f"box2-stream {cmd} " in line:
                line = re.sub(r"--seconds \d+", f"--seconds {secs}", line)
        script = f'box2-stream() {{ python3 ~/box2-stream/box2_stream.py "$@"; }}\n{line}\n'
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=300, env=self.env(),
                              cwd=str(self.root))

    def seed(self):
        """The example session, a broadcast ring of the last minute and an audit history from two hours ago."""
        cfg = self.paths.cfg()
        store = bs.SessionStore(self.paths.sessions_dir(cfg) / "sessions.db", self.paths.sessions_dir(cfg))
        clip = sup.make_media(self.root / "seed.mp4", seconds=2)
        s = store.create_session(bs.KIND_PRIVATE_REHEARSAL, session_id=EXAMPLE_ID, title="new closer",
                                 authorized_by="owner", origin="cli", now=time.time() - 7200)
        store.mark_recording(s["id"])
        for seq in range(3):
            shutil.copyfile(clip, store.media_dir(s) / f"seg-{seq:05d}.mp4")
            store.add_segment(s["id"], seq, f"seg-{seq:05d}.mp4", seq * 60.0, 60.0)
        run = store.start_asr_run(s["id"], "faster-whisper", "base.en", {})
        store.add_observations(s["id"], 0, run, [{"start": 20.0, "end": 24.5, "text": " so the airline food bit"},
                                                 {"start": 31.0, "end": 35.0, "text": " and that is the tag"}], 0.0)
        store.finish_asr_run(run)
        store.finish(s["id"], "operator ended the session", now=time.time() - 7000)
        ring = self.paths.clip_base(cfg) / "ring"
        now = time.time()
        for i in range(3):
            seg = sup.make_media(ring / f"seg_{i:04d}.ts", seconds=3, fmt="mpegts")
            os.utime(seg, (now - 40 + 15 * i, now - 40 + 15 * i))
        start = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        self.paths.audit.write_text(json.dumps({"ts_utc": start, "event": "service_start", "mode": "standby",
                                                "reason": "outside_nightly_window"}) + "\n")
        return store


class OwnerCommandsDocTests(unittest.TestCase):
    def check_markers(self, path):
        blocks = bash_blocks(path)
        self.assertTrue(blocks, path)
        unmarked = [line for marker, line, _ in blocks if marker is None]
        self.assertEqual(unmarked, [], f"{path.name}: ```bash blocks without a verify marker at lines {unmarked}")
        return blocks

    def check_names(self, path):
        known = known_commands()
        text = path.read_text()
        unknown = sorted({c for c in commands_named(text) if c not in known})
        self.assertEqual(unknown, [], f"{path.name} names commands the program does not have")

    def execute(self, path, sandbox):
        ran = refused = 0
        for marker, line_no, body in bash_blocks(path):
            if marker == "syntax":
                continue
            for line in body:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                with self.subTest(doc=path.name, line=line_no, command=line):
                    self.assertTrue(line.startswith("box2-stream "), "runnable blocks hold box2-stream commands only")
                    out = sandbox.run(line)
                    text = out.stdout + out.stderr
                    self.assertNotIn("Traceback", text)
                    for secret in (FAKE_PASSWORD, FAKE_KEY):
                        self.assertNotIn(secret, text)
                    if marker == "run":
                        self.assertEqual(out.returncode, 0, text[-2500:])
                        ran += 1
                    else:
                        self.assertEqual(out.returncode, 2, text[-2500:])
                        self.assertIn("Refused", out.stderr)
                        refused += 1
        return ran, refused

    def test_owner_command_reference_runs_as_written(self):
        self.check_markers(OWNER)
        self.check_names(OWNER)
        box = Sandbox(self)
        store = box.seed()
        ran, refused = self.execute(OWNER, box)
        self.assertGreaterEqual(ran, 40)
        self.assertGreaterEqual(refused, 3)
        # What the document said would happen, happened.
        self.assertIsNone(store.get(EXAMPLE_ID), "deleted at the end of the document")
        exports = box.root / "box2-exports"
        self.assertTrue((exports / EXAMPLE_ID / "manifest.json").exists())
        self.assertTrue((exports / f"{EXAMPLE_ID}-2.zip").exists(), "the second export never overwrites the first")
        self.assertFalse((exports / f"{EXAMPLE_ID}-2").exists(), "--zip leaves the zip only")
        kinds = {s["kind"] for s in store.list_sessions(limit=100)}
        self.assertIn(bs.KIND_PRESERVED_BROADCAST, kinds, "preserve kept the seeded ring")
        st = box2_control.read_state(box.paths)
        self.assertEqual((st.get("desired"), st.get("view")), ("on", "auto"))
        self.assertIsNone(box2_control.active_request(st), "the document leaves no session running")
        audit = [json.loads(x) for x in box.paths.audit.read_text().splitlines()]
        self.assertIn("sessions-delete", [a.get("command") for a in audit])

    def test_operating_modes_runbook_runs_as_written(self):
        self.check_markers(MODES)
        self.check_names(MODES)
        box = Sandbox(self)
        ran, _ = self.execute(MODES, box)
        self.assertGreaterEqual(ran, 6)

    def test_settings_table_matches_the_program_defaults(self):
        text = OWNER.read_text()
        table = dict(re.findall(r"^\| `([a-z_]+\.[a-z_]+)` \| `([^`]+)` \|", text, flags=re.M))
        settings = box2_control.session_settings({})
        policy = box2_authority.AuthorityPolicy.from_config({})
        engine = box2_transcribe.engine_from_config({})
        actual = {
            "private_rehearsal.enabled": policy.private_rehearsal,
            "private_rehearsal.max_minutes": policy.private_rehearsal_max_minutes,
            "private_rehearsal.default_minutes": settings["default_minutes"],
            "sessions.dir": str(box2_control.SSD_ROOT / "box2-sessions"),
            "sessions.min_free_gb_to_start": settings["min_free_gb_to_start"],
            "sessions.stop_free_gb": settings["stop_free_gb"],
            "sessions.segment_seconds": settings["segment_seconds"],
            "sessions.source_stream": settings["source_stream"],
            "sessions.transcription": policy.session_transcription,
            "sessions.public_capture": policy.public_session_capture,
            "sessions.asr_engine": engine.name,
            "sessions.asr_model": engine.model,
            "sessions.cancelled_retention_hours": settings["cancelled_retention_hours"],
        }

        def show(v):
            if isinstance(v, bool):
                return "true" if v else "false"
            return f"{v:g}" if isinstance(v, (int, float)) else str(v)

        self.assertEqual(set(table), set(actual), "the table lists exactly these settings")
        for key, value in actual.items():
            with self.subTest(setting=key):
                self.assertEqual(table[key], show(value))
        self.assertEqual(str(box2_transcribe.DEFAULT_MODEL_DIR), "/mnt/ssd/models/box2-asr")
        self.assertIn(str(box2_transcribe.DEFAULT_MODEL_DIR), text)

    def test_every_runbook_command_exists(self):
        for path in sorted(RUNBOOKS.glob("*.md")):
            with self.subTest(doc=path.name):
                self.check_names(path)


if __name__ == "__main__":
    unittest.main()
