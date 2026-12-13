"""Weekly media packages uploaded from the office browser, unpacked safely into ``<root>/incoming/<name>``.

A package arrives as one ``.zip``. Before anything is written where the programming console looks, every member
is checked:

* no absolute paths, no ``..``, no backslashes or drive letters, no links, no encrypted members;
* only media and text types a package uses (:data:`ALLOWED`); Mac and Windows clutter (``__MACOSX``,
  ``.DS_Store``, ``Thumbs.db``) is skipped;
* at most :data:`MAX_FILES` files, a size limit for the whole package, and a compression-ratio limit (a small
  zip that would unpack to a huge size is refused);
* the package has its manifest (``PACKAGE.json``, or ``MANIFEST.json`` for the Dec 11 format) at its top, or in
  the one folder the zip contains.

It is unpacked into a hidden folder next to ``incoming`` and renamed into place only when complete, so a half
written package is never seen. The folder must not exist already (nothing is overwritten).

Concealment: the report counts files and bytes. It never lists member names, which in a blind segment could
describe the pictures.
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import stat
import zipfile
from pathlib import Path, PurePosixPath
from typing import Iterable, List, Optional, Sequence, Tuple

NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
ALLOWED = frozenset({".json", ".jpg", ".jpeg", ".png", ".webp", ".mp4", ".m4v", ".m4a", ".wav", ".mp3",
                     ".txt", ".md", ".srt", ".vtt", ".sha256"})
CLUTTER = ("__MACOSX/", ".DS_Store", "Thumbs.db", "desktop.ini")
MAX_FILES = 2000
MAX_RATIO = 1000          # uncompressed / compressed, for members over 1 MB
CHUNK = 1 << 20


class UploadError(ValueError):
    """Refused; the message is for the owner and never names a member."""


def _clutter(name: str) -> bool:
    return name.startswith("__MACOSX/") or PurePosixPath(name).name in CLUTTER[1:]


def _safe_parts(name: str) -> Tuple[str, ...]:
    if not name or "\x00" in name or "\\" in name or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        raise UploadError("the zip contains a file with an unsafe path; nothing was unpacked")
    parts = tuple(p for p in PurePosixPath(name).parts if p not in ("", "."))
    if not parts or any(p == ".." for p in parts):
        raise UploadError("the zip contains a file with an unsafe path; nothing was unpacked")
    return parts


def _is_link(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return bool(mode) and stat.S_ISLNK(mode)


def plan(infos: Iterable[zipfile.ZipInfo], markers: Sequence[str], max_total: int) -> Tuple[List[Tuple[zipfile.ZipInfo, Tuple[str, ...]]], int, str]:
    """Checks every member and returns (files to write with their target parts, total bytes, marker found)."""
    files: List[Tuple[zipfile.ZipInfo, Tuple[str, ...]]] = []
    total = 0
    for info in infos:
        if _clutter(info.filename):
            continue
        if info.flag_bits & 0x1:
            raise UploadError("the zip is encrypted; upload an unencrypted zip")
        if _is_link(info):
            raise UploadError("the zip contains a link; nothing was unpacked")
        parts = _safe_parts(info.filename)
        if info.is_dir():
            continue
        if any(p.startswith(".") for p in parts):
            continue                               # hidden files are not part of a package
        if PurePosixPath(parts[-1]).suffix.lower() not in ALLOWED:
            raise UploadError("the zip contains a file type a package does not use (allowed: "
                              + ", ".join(sorted(ALLOWED)) + "); nothing was unpacked")
        if info.file_size > (1 << 20) and info.file_size > MAX_RATIO * max(1, info.compress_size):
            raise UploadError("the zip would unpack to far more than its size; nothing was unpacked")
        total += info.file_size
        files.append((info, parts))
        if len(files) > MAX_FILES:
            raise UploadError(f"the zip has more than {MAX_FILES} files")
    if total > max_total:
        raise UploadError(f"the package would unpack to {total / 1e9:.1f} GB, over the {max_total / 1e9:.1f} GB limit")
    if not files:
        raise UploadError("the zip has no package files")
    tops = {parts[0] for _, parts in files}
    names = {parts for _, parts in files}
    if len(tops) == 1 and all(len(parts) > 1 for _, parts in files):
        files = [(i, parts[1:]) for i, parts in files]
        names = {parts for _, parts in files}
    found = next((m for m in markers if (m,) in names), "")
    if not found:
        raise UploadError(f"no {' or '.join(markers)} at the top of the package (or in its one folder)")
    return files, total, found


def extract(zip_path: Path, incoming: Path, name: str, markers: Sequence[str], max_total: int) -> Tuple[Path, List[str]]:
    """Unpacks ``zip_path`` into ``incoming/name`` (which must not exist). Returns the folder and a report."""
    if not NAME.fullmatch(name or ""):
        raise UploadError("the folder name is lowercase letters, digits, '.', '_' and '-' (up to 64)")
    incoming.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest = incoming / name
    if dest.exists() or dest.is_symlink():
        raise UploadError(f"incoming/{name} exists already; choose another name (nothing is overwritten)")
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError):
        raise UploadError("that is not a readable zip file") from None
    work = incoming / f".unpack-{secrets.token_hex(6)}"
    work.mkdir(mode=0o700)
    try:
        with zf:
            files, total, marker = plan(zf.infolist(), markers, max_total)
            written = 0
            for info, parts in files:
                target = work.joinpath(*parts)
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                left = info.file_size
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as out, zf.open(info) as src:
                    while True:
                        chunk = src.read(min(CHUNK, left + 1))
                        if not chunk:
                            break
                        left -= len(chunk)
                        if left < 0:
                            raise UploadError("a file in the zip is larger than it says; nothing was unpacked")
                        out.write(chunk)
                written += info.file_size - left
            if dest.exists():
                raise UploadError(f"incoming/{name} appeared while unpacking; nothing was overwritten")
            os.rename(work, dest)
    except zipfile.BadZipFile:
        shutil.rmtree(work, ignore_errors=True)
        raise UploadError("the zip is damaged; nothing was unpacked") from None
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    kind = "weekly package" if marker != "MANIFEST.json" else "Dec 11 format package (convert it below)"
    return dest, [f"Unpacked {len(files)} files ({written / 1e6:.1f} MB) into incoming/{name}: {kind}.",
                  "Nothing is loaded or on air: check it below first."]


def sweep(incoming: Path, older_than_s: float, now: float) -> int:
    """Removes upload and unpack leftovers (hidden ``.upload-*``/``.unpack-*``) older than ``older_than_s``."""
    n = 0
    try:
        entries = list(incoming.iterdir())
    except OSError:
        return 0
    for p in entries:
        if not p.name.startswith((".upload-", ".unpack-")) or p.is_symlink():
            continue
        try:
            if now - p.stat().st_mtime < older_than_s:
                continue
            shutil.rmtree(p) if p.is_dir() else p.unlink()
            n += 1
        except OSError:
            pass
    return n


def free_bytes(path: Path) -> Optional[int]:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None
