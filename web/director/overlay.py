#!/usr/bin/env python3
"""Apply the Director link add-on to a copy of the BOX2 booking site (PR #5 layout) — Issue #11 V3.

    python3 web/director/overlay.py SITE_DIR            # edit SITE_DIR in place (use a copy or a branch)
    python3 web/director/overlay.py SITE_DIR --check    # only report whether every anchor is present

It copies the add-on's files (V3 Director link, V6 promotion) and makes small, exact insertions. Every insertion is anchored on a line that
must occur exactly once; if any anchor is missing or repeated, nothing is changed and the script exits 1, so a
changed site is never half-patched. Re-running on an already patched site changes nothing.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILES = tuple((f, f) for f in (
    "app/director.php", "app/views/director.php", "migrations/004_director_link.sql",
    # V6: performer promotion (opt-in, host-approved) and the public line-up
    "app/promotion.php", "app/views/lineup.php", "app/views/promotion.php", "app/views/promotions.php",
    "app/views/book-promotion.php", "migrations/005_performer_promotion.sql"))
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
     "'/admin','/admin/login','/admin/editorial','/admin/director','/admin/promotions','/lineup','/promotion'],true)) {",
     ("'/admin','/admin/login','/admin/editorial','/admin/director'],true)) {",)),
    ("public/index.php",
     "    if (str_starts_with($route,'/admin/') && !in_array($route,['/admin/login','/admin/editorial'],true)) $route='/admin';\n",
     "    if ($route==='/admin/director/command') $route='/admin/director';\n"
     "    if (str_starts_with($route,'/admin/') && !in_array($route,['/admin/login','/admin/editorial','/admin/director','/admin/promotions'],true)) $route='/admin';\n",
     ("    if ($route==='/admin/director/command') $route='/admin/director';\n"
      "    if (str_starts_with($route,'/admin/') && !in_array($route,['/admin/login','/admin/editorial','/admin/director'],true)) $route='/admin';\n",)),
    ("app/views/layout.php", "'/admin/editorial'=>'Private Top 5 desk',", "'/admin/editorial'=>'Private Top 5 desk','/admin/director'=>'Director',"),
    ("app/views/layout.php", "'/admin/editorial'=>'editorial',", "'/admin/editorial'=>'editorial', '/admin/director'=>'director',"),
    ("app/views/admin.php", "<p><a href=\"<?= e(url('/admin/editorial')) ?>\">Private weekly Top 5 ledger</a></p>",
     "<p><a href=\"<?= e(url('/admin/editorial')) ?>\">Private weekly Top 5 ledger</a> · "
     "<a href=\"<?= e(url('/admin/director')) ?>\">Director (Jetson link)</a> · "
     "<a href=\"<?= e(url('/admin/promotions')) ?>\">Performer promotions</a></p>",
     ("<p><a href=\"<?= e(url('/admin/editorial')) ?>\">Private weekly Top 5 ledger</a> · "
      "<a href=\"<?= e(url('/admin/director')) ?>\">Director (Jetson link)</a></p>",)),
    # ---- V6: performer promotion
    ("app/bootstrap.php", "require_once __DIR__ . '/director.php';\n",
     "require_once __DIR__ . '/director.php';\nrequire_once __DIR__ . '/promotion.php';\n"),
    ("public/index.php",
     "        if ($route==='/book') {if (!flag($_POST,'refresh_options')) $result=create_booking($_POST);}\n",
     "        if ($route==='/book') {if (!flag($_POST,'refresh_options')) $result=promotion_book($_POST);}\n"),
    ("public/index.php", "        elseif ($route==='/writers') $result=submit_writer($_POST);\n",
     "        elseif ($route==='/writers') $result=submit_writer($_POST);\n"
     "        elseif ($route==='/promotion') {throttle('promotion_withdraw',12);promotion_withdraw($_POST);$notice='Promotion withdrawn: your name and links are no longer shown. Your booking is unchanged.';}\n"
     "        elseif ($route==='/admin/promotions') {require_admin();$_SESSION['notice']=promotion_admin($_POST);header('Location: '.url('/admin/promotions'));exit;}\n"),
    ("app/views/layout.php", "'/book'=>'Book a set',",
     "'/book'=>'Book a set','/lineup'=>'Line-up','/promotion'=>'Your promotion','/admin/promotions'=>'Promotions',"),
    ("app/views/layout.php", "'/'=>'home', '/book','/respond'=>'book',",
     "'/'=>'home', '/lineup'=>'lineup', '/promotion'=>'promotion', '/admin/promotions'=>'promotions', '/book','/respond'=>'book',"),
    ("app/views/layout.php", "<a href=\"<?= e(url('/book')) ?>\">Book</a><a href=\"<?= e(url('/rules')) ?>\">Orientation</a>",
     "<a href=\"<?= e(url('/book')) ?>\">Book</a><a href=\"<?= e(url('/lineup')) ?>\">Line-up</a><a href=\"<?= e(url('/rules')) ?>\">Orientation</a>"),
    ("app/views/book.php", "<label>Teleprompter notes (private to authorized hosts)<textarea",
     "<?php require __DIR__.'/book-promotion.php'; ?>\n<label>Teleprompter notes (private to authorized hosts)<textarea"),
    ("app/views/book.php", "<?php if (isset($result['links'])): ?><p><a href=\"<?= e($result['links']['confirm']) ?>\">Confirm</a>",
     "<?php if (!empty($result['promotion_note'])): ?><p><?= e($result['promotion_note']) ?><?php if (!empty($result['promotion_link'])): ?> "
     "<a href=\"<?= e($result['promotion_link']) ?>\">Withdraw my promotion</a><?php endif; ?></p><?php endif; ?>\n"
     "<?php if (isset($result['links'])): ?><p><a href=\"<?= e($result['links']['confirm']) ?>\">Confirm</a>"),
    ("config.example.php", "    'meta_pixel_id' => '', // Reserved; no Meta integration is shipped in this MVP.\n",
     "    'meta_pixel_id' => '', // Reserved; no Meta integration is shipped in this MVP.\n"
     "    'director_link_enabled' => false, // Jetson link (Issue #11): see web/director/INSTALL.md\n"
     "    'director_link_keys' => [], // ['k1' => secret from \"box2-stream link key new\"]; private config only\n"
     "    'director_link_revoked' => [],\n"),
)


def plan(site: Path):
    problems, todo = [], []
    texts = {}
    for rel, anchor, replacement, *legacy in EDITS:
        path = site / rel
        if rel not in texts:
            if not path.is_file():
                problems.append(f"{rel}: missing")
                continue
            texts[rel] = path.read_text()
        text = texts[rel]
        if replacement in text:
            continue  # already applied
        # An edit may name the complete text an earlier version of this add-on put there (its whole replacement,
        # never a fragment of it): re-running then upgrades it in place.
        found = [a for a in (anchor, *(legacy[0] if legacy else ())) if text.count(a) == 1]
        if not found:
            problems.append(f"{rel}: anchor found {text.count(anchor)} times: {anchor.strip()[:70]}")
            continue
        texts[rel] = text.replace(found[0], replacement, 1)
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
