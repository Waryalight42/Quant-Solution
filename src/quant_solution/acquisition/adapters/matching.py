"""Bounded optional BibDedupe review. Bibliographic data travels only via pipes."""

import json
import os
import re
import subprocess
import sys
import unicodedata
from contextlib import redirect_stdout
from pathlib import Path

MAX_RECORDS = 200
TIMEOUT_SECONDS = 30


def title_disagreement(left: str, right: str) -> bool:
    """Flag changed tokens in a proposed pair. An unflagged pair still needs review."""

    def tokens(title: str) -> tuple[str, ...]:
        if type(title) is not str or len(title) > 1024:
            raise ValueError("Expected a short title")
        return tuple(
            re.findall(r"[^\W_]+|[+−×÷<>=%]", unicodedata.normalize("NFC", title).casefold())
        )

    a, b = tokens(left), tokens(right)
    return not a or a != b


def _offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.sendmsg"}:
        raise PermissionError("Matching is offline")


def _worker():
    # Upstream changes a pandas option during import and uses module-wide verbosity.
    # Keep those changes, warnings, and any upstream diagnostic output in the child.
    sys.addaudithook(_offline)
    with open(os.devnull, "w") as sink, redirect_stdout(sink):
        try:
            import pandas as pd
            from bib_dedupe import bib_dedupe as bib
        except ImportError:
            return 3

        rows = json.load(sys.stdin.buffer)
        prepared = bib.prep(pd.DataFrame(rows), cpu=1, verbosity_level=0)
        pairs = bib.block(prepared, cpu=1)
        indexes = set()
        if not pairs.empty:
            for row in bib.match(pairs, cpu=1).itertuples():
                if row.duplicate_label == "duplicate":
                    indexes.add(tuple(sorted((int(row.ID_1), int(row.ID_2)))))
    sys.stdout.buffer.write(json.dumps(sorted(indexes)).encode())
    return 0


def _run(rows):
    env = {
        name: os.environ[name]
        for name in ("SYSTEMROOT", "WINDIR", "TMP", "TEMP", "TMPDIR")
        if name in os.environ
    }
    env.update(
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
        NUMEXPR_NUM_THREADS="1",
        VECLIB_MAXIMUM_THREADS="1",
    )
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(Path(__file__).resolve())],
            check=False,
            input=json.dumps(rows).encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=TIMEOUT_SECONDS,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise TimeoutError("Bibliographic matching timed out") from None
    if result.returncode == 3:
        raise ModuleNotFoundError("Install the matching extra in this Python environment")
    if result.returncode:
        raise RuntimeError("Bibliographic matching failed in the isolated worker")
    return json.loads(result.stdout)


def candidates(records):
    """Propose article pairs only. No merging, downloading, exporting or checkpoints."""
    from ..identity import publication_kind

    eligible = [
        r
        for r in records
        if r.title
        and r.author
        and r.year
        and not r.retracted
        and publication_kind(r) == "journal-article"
    ]
    if len(eligible) < 2 or all(record.doi for record in eligible):
        return
    if len(eligible) > MAX_RECORDS:
        raise ValueError(f"Review at most {MAX_RECORDS} eligible records per matching batch")
    rows = []
    for i, record in enumerate(eligible):
        if max(map(len, (record.title, record.author, record.journal, record.doi))) > 1024:
            raise ValueError("Matching fields cannot exceed 1024 characters")
        rows.append(
            {
                "ID": str(i),
                "title": record.title,
                "author": record.author,
                "year": record.year,
                "journal": record.journal,
                "doi": record.doi,
                "ENTRYTYPE": "article",
            }
        )
    for left, right in _run(rows):
        if not 0 <= left < right < len(eligible):
            raise RuntimeError("Invalid matching result")
        yield eligible[left], eligible[right]


if __name__ == "__main__":
    raise SystemExit(_worker())
