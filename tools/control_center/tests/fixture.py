"""A copy of an installed ``~/box2-stream`` folder, built from git exactly as the guarded installer lays it out.

The file list and every checksum come from the install manifests in ``docs/hotfix`` (the deployed ab97b31, and
the show-start fix c74ccbb), so the Control Center is tested against byte-identical copies of what runs on the
Jetson, not against the repository's newer modules. A file whose checksum differs fails the build.

Also: a test password, and a running Control Center in its own process (the installed modules have plain names
such as ``box2_control``, which must not mix with any other copy in the test process).
"""
from __future__ import annotations

import atexit
import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Dict, Optional, Tuple

REPO = Path(__file__).resolve().parents[3]
MANIFESTS = {
    "ab97b31": REPO / "docs/hotfix/p1/expected-before-ab97b31.sha256",
    "c74ccbb": REPO / "docs/hotfix/issue14/expected-after-c74ccbb.sha256",
}
# Where a revision comes from when this checkout does not have it (a CI checkout has only the pushed branches).
BUNDLES = {"c74ccbb": REPO / "docs/hotfix/issue14/issue14-hotfix.bundle"}
PASSWORD = "control center test password"
_GIT_DIRS: Dict[str, Path] = {}


def _git_dir(rev: str) -> Path:
    """A git directory that has ``rev``. The checkout's own, or a temporary one that borrows the checkout's objects
    and fetches the shipped bundle: the checkout itself is never written."""
    if rev in _GIT_DIRS:
        return _GIT_DIRS[rev]
    common = Path(subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=REPO,
                                 check=True, capture_output=True, text=True).stdout.strip())
    if subprocess.run(["git", "cat-file", "-e", f"{rev}^{{commit}}"], cwd=REPO, capture_output=True).returncode == 0:
        _GIT_DIRS[rev] = common
        return common
    bundle = BUNDLES.get(rev)
    if bundle is None or not bundle.is_file():
        raise AssertionError(f"{rev} is not in this checkout and no bundle ships it")
    holder = Path(tempfile.mkdtemp(prefix=f"cc-{rev}-"))
    atexit.register(shutil.rmtree, holder, True)
    tmp = holder / "git"
    subprocess.run(["git", "init", "-q", "--bare", str(tmp)], check=True, capture_output=True)
    (tmp / "objects/info/alternates").write_text(str(common / "objects") + "\n")
    # No background maintenance: it could still be writing when the folder is removed.
    subprocess.run(["git", "-c", "gc.auto=0", "-c", "maintenance.auto=false", "--git-dir", str(tmp), "fetch", "-q",
                    str(bundle), "refs/heads/*:refs/heads/*"], check=True, capture_output=True)
    _GIT_DIRS[rev] = tmp
    return tmp


def git_show(rev: str, path: str) -> bytes:
    return subprocess.run(["git", "--git-dir", str(_git_dir(rev)), "show", f"{rev}:{path}"], check=True,
                          capture_output=True).stdout


def _source(name: str) -> str:
    return name if name.startswith("stage_director/") else f"tools/jetson/{name}"


def build_installed(rev: str, dest: Path) -> Path:
    """Writes the installed folder for ``rev`` into ``dest`` and checks every file against the manifest."""
    dest.mkdir(parents=True, exist_ok=True)
    for line in MANIFESTS[rev].read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        digest, name = line.split(None, 1)
        if name.startswith("../"):
            continue                                       # the systemd unit lives outside the folder
        data = git_show(rev, _source(name))
        if hashlib.sha256(data).hexdigest() != digest:
            raise AssertionError(f"{name} at {rev} does not match the install manifest")
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    for name, src in (("jokes.json", "tools/jetson/jokes.json"), ("ticker.json", "tools/jetson/ticker.json.example")):
        (dest / name).write_bytes(git_show("ab97b31", src))
    (dest / "INSTALLED_FROM.txt").write_text(f"{rev} (test fixture)\n")
    sys.path.insert(0, str(REPO))
    try:
        from tools.programming.console import set_password
    finally:
        sys.path.remove(str(REPO))
    set_password(dest / "console_auth.json", PASSWORD)
    return dest


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """``python3 -m tools.control_center serve`` in its own process, on a free port."""

    def __init__(self, code: Path, root: Path, home: Path, extra=()):
        self.port = free_port()
        env = dict(os.environ, PYTHONPATH=str(REPO), PYTHONDONTWRITEBYTECODE="1")
        env.pop("BOX2_HOME", None)
        self.log = open(root.parent / f"server-{self.port}.log", "w")
        self.proc = subprocess.Popen([sys.executable, "-m", "tools.control_center", "serve", "--code", str(code),
                                      "--root", str(root), "--home", str(home), "--port", str(self.port), *extra],
                                     cwd=REPO, env=env, stdout=self.log, stderr=subprocess.STDOUT)
        deadline = time.time() + 60
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise AssertionError(f"the Control Center exited: {Path(self.log.name).read_text()[-2000:]}")
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return
            except OSError:
                time.sleep(0.2)
        raise AssertionError("the Control Center did not start")

    def stop(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.log.close()


class Client:
    """A browser stand-in: cookies, the sign-in nonce, CSRF tokens and the Origin header."""

    def __init__(self, port: int):
        self.port = port
        self.cookies: Dict[str, str] = {}
        self.csrf = ""

    def request(self, method: str, path: str, body: Optional[bytes] = None, headers: Optional[Dict[str, str]] = None,
                form: Optional[Dict[str, str]] = None, origin: bool = True) -> Tuple[int, Dict[str, str], bytes]:
        h = {"Host": f"127.0.0.1:{self.port}"}
        if self.cookies:
            h["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if form is not None:
            body = urllib.parse.urlencode(form).encode()
            h["Content-Type"] = "application/x-www-form-urlencoded"
        if origin and method in ("POST", "PUT"):
            h["Origin"] = f"http://127.0.0.1:{self.port}"
        h.update(headers or {})
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=120)
        conn.request(method, path, body=body, headers=h)
        r = conn.getresponse()
        data = r.read()
        conn.close()
        for k, v in r.getheaders():
            if k.lower() == "set-cookie":
                name, _, rest = v.partition("=")
                if "Max-Age=0" in v:
                    self.cookies.pop(name, None)
                else:
                    self.cookies[name] = rest.split(";")[0]
        return r.status, {k.lower(): v for k, v in r.getheaders()}, data

    def login(self, password: str = PASSWORD) -> int:
        _, _, page = self.request("GET", "/login")
        nonce = re.search(rb"name='login_csrf' value='([^']+)'", page).group(1).decode()
        status, _, _ = self.request("POST", "/login", form={"login_csrf": nonce, "password": password})
        return status

    def page(self, path: str) -> bytes:
        status, _, data = self.request("GET", path)
        if status != 200:
            raise AssertionError(f"GET {path}: {status} {data[:300]!r}")
        m = re.search(rb"name='csrf' content='([^']+)'", data)
        if m:
            self.csrf = m.group(1).decode()
        return data

    def act(self, path: str, **form: str) -> Tuple[int, Dict]:
        status, _, data = self.request("POST", path, form={"csrf": self.csrf, **form},
                                       headers={"Accept": "application/json"})
        return status, json.loads(data)

    def post(self, path: str, **form: str) -> Tuple[int, Dict[str, str], bytes]:
        return self.request("POST", path, form={"csrf": self.csrf, **form})

    def live(self) -> Dict:
        status, _, data = self.request("GET", "/api/live", headers={"Accept": "application/json"})
        assert status == 200, status
        return json.loads(data)
