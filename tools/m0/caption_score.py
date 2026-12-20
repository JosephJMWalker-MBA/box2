"""Offline word alignment. Read-only, aggregate output, never rewrite or print a transcript."""
from __future__ import annotations

import argparse
import json
import re
import unicodedata
from pathlib import Path


def words(text):
    normalized = unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    return re.findall(r"[^\W_]+(?:'[^\W_]+)*", normalized)


def score(reference, hypothesis):
    """Exact word edit distance with linear space. Prefer more matches when edit costs tie."""
    ref, hyp = words(reference), words(hypothesis)
    if not ref:
        raise ValueError("empty reference")
    # Cost, negative matches, substitutions, deletions, insertions.
    row = [(j, 0, 0, 0, j) for j in range(len(hyp) + 1)]
    for i, a in enumerate(ref, 1):
        nxt = [(i, 0, 0, i, 0)]
        for j, b in enumerate(hyp, 1):
            e, m, s, d, ins = row[j-1]
            sub = int(a != b)
            diag = e+sub, m+sub-1, s+sub, d, ins
            e, m, s, d, ins = row[j]
            delete = e+1, m, s, d+1, ins
            e, m, s, d, ins = nxt[-1]
            insert = e+1, m, s, d, ins+1
            nxt.append(min(diag, delete, insert))
        row = nxt
    e, m, s, d, ins = row[-1]
    return dict(reference=len(ref), hypothesis=len(hyp), matches=-m, substitutions=s,
                deletions=d, insertions=ins, wer=e/len(ref))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("verified_text", type=Path)
    p.add_argument("captions_jsonl", type=Path, help="one selected reading only, original final rows in order")
    a = p.parse_args()
    hyp = " ".join(json.loads(line)["text"] for line in a.captions_jsonl.read_text().splitlines() if line.strip())
    print(json.dumps(score(a.verified_text.read_text(), hyp)))
