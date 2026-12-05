#!/usr/bin/env python3
"""Apply the Director link add-on to a copy of the BOX2 booking site (PR #5 layout) — Issue #11 V3.

    python3 web/director/overlay.py SITE_DIR            # edit SITE_DIR in place (use a copy or a branch)
    python3 web/director/overlay.py SITE_DIR --check    # only report whether every anchor is present

It copies three new files and makes six small, exact insertions. Every insertion is anchored on a line that
must occur exactly once; if any anchor is missing or repeated, nothing is changed and the script exits 1, so a
changed site is never half-patched. Re-running on an already patched site changes nothing.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILES = (("app/director.php", "app/director.php"), ("app/views/director.php", "app/views/director.php"),
         ("migrations/004_director_link.sql", "migrations/004_director_link.sql"))
MARK = "director"

EDITS = (
    ("app/bootstrap.php", "require_once __DIR__ . '/editorial.php';\n",
     "require_once __DIR__ . '/editorial.php';\nrequire_once __DIR__ . '/director.php';\n"),
    ("public/index.php",
     "    if ($_SERVER['REQUEST_METHOD']==='POST' && !forms_ready()) throw new RuntimeException('Secure forms are unavailable on this connection.',403);\n",
     "    if ($_SERVER['REQUEST_METHOD']==='POST' && !forms_ready()) throw new RuntimeException('Secure forms are unavailable on this connection.',403);\n"
     "    if ($route==='/director/api/poll') director_api(); // the Jetson's signed outbound poll; no session\n"),
    ("public/index.php", "        } else throw new RuntimeException('Page not found.',404);\n",
     "        } elseif ($route==='/admin/director/command') {\n"
     "            require_admin();director_queue($_POST);\n"
     "            $_SESSION['notice']='Queued for the Jetson. Its answer appears under Recent commands within a few seconds.';\n"
     "            header('Location: '.url('/admin/director'));exit;\n"
     "        } else throw new RuntimeException('Page not found.',404);\n"),
    ("public/index.php", "'/admin','/admin/login','/admin/editorial'],true)) {",
     "'/admin','/admin/login','/admin/editorial','/admin/director'],true)) {"),
    ("public/index.php",
     "    if (str_starts_with($route,'/admin/') && !in_array($route,['/admin/login','/admin/editorial'],true)) $route='/admin';\n",
     "    if ($route==='/admin/director/command') $route='/admin/director';\n"
     "    if (str_starts_with($route,'/admin/') && !in_array($route,['/admin/login','/admin/editorial','/admin/director'],true)) $route='/admin';\n"),
    ("app/views/layout.php", "'/admin/editorial'=>'Private Top 5 desk',", "'/admin/editorial'=>'Private Top 5 desk','/admin/director'=>'Director',"),
    ("app/views/layout.php", "'/admin/editorial'=>'editorial',", "'/admin/editorial'=>'editorial', '/admin/director'=>'director',"),
    ("app/views/admin.php", "<p><a href=\"<?= e(url('/admin/editorial')) ?>\">Private weekly Top 5 ledger</a></p>",
     "<p><a href=\"<?= e(url('/admin/editorial')) ?>\">Private weekly Top 5 ledger</a> · "
     "<a href=\"<?= e(url('/admin/director')) ?>\">Director (Jetson link)</a></p>"),
    ("config.example.php", "    'meta_pixel_id' => '', // Reserved; no Meta integration is shipped in this MVP.\n",
     "    'meta_pixel_id' => '', // Reserved; no Meta integration is shipped in this MVP.\n"
     "    'director_link_enabled' => false, // Jetson link (Issue #11): see web/director/INSTALL.md\n"
     "    'director_link_keys' => [], // ['k1' => secret from \"box2-stream link key new\"]; private config only\n"
     "    'director_link_revoked' => [],\n"),
)


def plan(site: Path):
    problems, todo = [], []
    texts = {}
    for rel, anchor, replacement in EDITS:
        path = site / rel
        if rel not in texts:
            if not path.is_file():
                problems.append(f"{rel}: missing")
                continue
            texts[rel] = path.read_text()
        text = texts[rel]
        if replacement in text:
            continue  # already applied
        n = text.count(anchor)
        if n != 1:
            problems.append(f"{rel}: anchor found {n} times: {anchor.strip()[:70]}")
            continue
        texts[rel] = text.replace(anchor, replacement, 1)
        todo.append(rel)
    return problems, todo, texts


def main(argv) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    site = Path(argv[0]).resolve()
    if not (site / "public" / "index.php").is_file():
        print(f"{site} does not look like the BOX2 booking site (no public/index.php)", file=sys.stderr)
        return 1
    problems, todo, texts = plan(site)
    if problems:
        for p in problems:
            print(f"ANCHOR PROBLEM {p}", file=sys.stderr)
        print("Nothing was changed.", file=sys.stderr)
        return 1
    if "--check" in argv:
        print(f"All anchors present; {len(set(todo))} file(s) would change.")
        return 0
    for src, dst in FILES:
        (site / dst).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HERE / src, site / dst)
    for rel in sorted(set(todo)):
        (site / rel).write_text(texts[rel])
    print(f"Director add-on applied to {site}: {len(FILES)} files copied, {len(set(todo))} file(s) edited.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
