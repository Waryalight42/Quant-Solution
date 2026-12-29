"""Disposable lexical and latent indexes. Each query rechecks current access."""

from __future__ import annotations

import math
import re
import sqlite3
import threading
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from ..acquisition.permissions import Action
from ..project import fingerprint, text
from .notebook import Notebook
from .records import Entry, key

type Corpus = dict[str, tuple[str, ...]]
type Score = Callable[[tuple[str, ...]], dict[str, float]]
BACKENDS = ("core", "fts5", "bm25", "tantivy", "latent")


def _fold(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold()


def tokenize(value: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[^\W_]+", _fold(value)))


def _qualifiers(items: tuple[str, ...]) -> frozenset[str]:
    if type(items) is not tuple or len(items) > 24:
        raise ValueError("Use a tuple of up to 24 search qualifiers")
    result = set()
    for item in items:
        if type(item) is not str:
            raise ValueError("Expected a search word")
        word = _fold(text(item, 256))
        if not 1 <= len(word) <= 256 or not word.isalnum():
            raise ValueError("Each qualifier must be a single normalized word")
        result.add(word)
    return frozenset(result)


def terms(entry: Entry) -> tuple[str, ...]:
    claim = entry.claim
    parts = [claim.key, claim.kind, claim.statement, *claim.aliases, *claim.assumptions]
    if claim.formula:
        parts.append(claim.formula.reading)
    return tokenize(" ".join(parts))


def _core(corpus: Corpus) -> Score:
    counts = {k: Counter(v) for k, v in corpus.items()}
    df = Counter(word for counts_i in counts.values() for word in counts_i)

    def score(query):
        weights = {t: math.log((1 + len(corpus)) / (1 + df[t])) + 1 for t in query}
        return {
            k: sum(weights[t] * n[t] / (n[t] + 1) for t in query)
            for k, n in counts.items()
            if any(t in n for t in query)
        }

    return score


def _fts(corpus: Corpus) -> tuple[Score, Callable[[], None]]:
    # Encode normalized terms to avoid interpreting punctuation or MATCH operators.
    db = sqlite3.connect(":memory:", check_same_thread=False)
    try:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("CREATE VIRTUAL TABLE docs USING fts5(id UNINDEXED,body)")
        db.executemany(
            "INSERT INTO docs VALUES(?,?)",
            ((k, " ".join(t.encode().hex() for t in v)) for k, v in corpus.items()),
        )
        db.commit()
    except sqlite3.Error:
        db.close()
        raise RuntimeError("SQLite FTS5 unavailable") from None

    def score(query):
        match = " OR ".join('"' + term.encode().hex() + '"' for term in query)
        return {
            k: -v
            for k, v in db.execute("SELECT id,bm25(docs) FROM docs WHERE docs MATCH ?", (match,))
        }

    return score, db.close


def _bm25(corpus: Corpus) -> Score:
    from rank_bm25 import BM25Plus

    model = BM25Plus(list(corpus.values()), delta=0.0)
    vocab = {k: set(v) for k, v in corpus.items()}

    def score(query):
        return {
            k: float(v)
            for k, v in zip(corpus, model.get_scores(query), strict=True)
            if vocab[k].intersection(query)
        }

    return score


def _tantivy(corpus: Corpus) -> Score:
    import tantivy as t

    builder = t.SchemaBuilder()
    builder.add_text_field("id", stored=True, tokenizer_name="raw")
    builder.add_text_field("body", tokenizer_name="whitespace")
    schema = builder.build()
    index = t.Index(schema)
    writer = index.writer(heap_size=16_000_000, num_threads=1)
    for k, words in corpus.items():
        writer.add_document(t.Document(id=k, body=" ".join(words)))
    writer.commit()
    writer.wait_merging_threads()
    index.reload()

    def score(query):
        request = t.Query.boolean_query(
            [(t.Occur.Should, t.Query.term_query(schema, "body", word)) for word in query]
        )
        engine = index.searcher()
        hits = engine.search(request, limit=len(corpus)).hits
        return {engine.doc(address).get_first("id"): float(score) for score, address in hits}

    return score


def _latent(corpus: Corpus) -> Score:
    """Bounded, local TF-IDF projection onto leading singular vectors."""
    import numpy as np

    if len(corpus) > 128:
        raise ValueError("Latent index requires a smaller selection")
    df = Counter(t for tokens in corpus.values() for t in set(tokens))
    if len(df) > 2048:
        raise ValueError("Latent vocabulary too large")
    positions = {word: i for i, word in enumerate(sorted(df))}

    def vector(tokens):
        v = np.zeros(len(df))
        for word, n in Counter(tokens).items():
            if word in positions:
                v[positions[word]] = (1 + math.log(n)) * (
                    1 + math.log((len(corpus) + 1) / (df[word] + 1))
                )
        return v / max(1e-12, np.linalg.norm(v))

    matrix = np.stack([vector(tokens) for tokens in corpus.values()])
    _, values, vt = np.linalg.svd(matrix, full_matrices=False)
    rank = min(max(2, round(math.sqrt(len(corpus)))), 12, int((values > 1e-9).sum()))
    basis = vt[:rank].T
    reduced = matrix @ basis
    lengths = np.linalg.norm(reduced, axis=1)

    def score(query):
        q = vector(query) @ basis
        norm = np.linalg.norm(q)
        if norm < 1e-9:
            return {}
        sims = reduced @ q / (norm * np.maximum(1e-12, lengths))
        return {k: min(float(v), 1.0) for k, v in zip(corpus, sims, strict=True) if v >= 0.2}

    return score


@dataclass(frozen=True)
class Hit:
    subject: str
    token: str
    statement: str
    kind: str
    status: str
    score: float
    matched: tuple[str, ...]


class Index:
    """Use as a context manager to release in-memory caches deterministically."""

    def __init__(self, notebook: Notebook, *, backend: str = "core"):
        if backend not in BACKENDS:
            raise ValueError("Unknown search backend")
        self.notebook = notebook
        self.backend = backend
        self._lock = threading.RLock()
        self._close: Callable[[], None] | None = None
        self._signature = ""
        self._score: Score | None = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        with self._lock:
            if self._close:
                self._close()
            self._score = None
            self._signature = ""
            self._close = None

    def _view(self, kind: str, status: str) -> dict[str, Entry]:
        if kind != "":
            key(kind)
        if status != "":
            key(status)
        view = self.notebook.entries(Action.INDEX)
        return {
            k: e
            for k, e in view.items()
            if e.status != "revoked"
            and (not kind or e.claim.kind == kind)
            and (not status or e.status == status)
        }

    @contextmanager
    def _selection(self, kind: str, status: str) -> Iterator[dict[str, Entry]]:
        # A cold import, index build or query can outlive a grant. Validate again
        # after scoring, including every row that contributed to corpus statistics.
        with self._lock:
            try:
                generation = self.notebook.generation()
                entries = dict(sorted(self._view(kind, status).items()))
                yield entries
                if entries != self._view(kind, status) or generation != self.notebook.generation():
                    raise PermissionError("Index selection changed during search")
            except Exception:
                self.close()
                raise

    def _prepare(self, entries: dict[str, Entry]) -> Score:
        signature = fingerprint(
            [self.backend, [(k, e.token, e.status) for k, e in entries.items()]]
        )
        if signature != self._signature:
            self.close()
            corpus: Corpus = {}
            size = 0
            for k, entry in entries.items():
                words = terms(entry)
                size += len(words)
                if size > 400_000:
                    raise ValueError("Narrow the requested search index")
                corpus[k] = words
            try:
                if not corpus:
                    self._score = _core(corpus)
                elif self.backend == "fts5":
                    self._score, self._close = _fts(corpus)
                else:
                    methods: dict[str, Any] = {
                        "core": _core,
                        "bm25": _bm25,
                        "tantivy": _tantivy,
                        "latent": _latent,
                    }
                    self._score = methods[self.backend](corpus)
            except (ImportError, OSError):
                raise RuntimeError("Install the optional retrieval extra") from None
            self._signature = signature
        if self._score is None:
            raise RuntimeError("Index unavailable")
        return self._score

    def rebuild(self, *, kind: str = "", status: str = "accepted") -> int:
        with self._selection(kind, status) as entries:
            self.close()
            self._prepare(entries)
            return len(entries)

    def find(
        self,
        query: str,
        *,
        kind: str = "",
        status: str = "accepted",
        limit: int = 10,
        required: tuple[str, ...] = (),
        excluded: tuple[str, ...] = (),
    ) -> tuple[Hit, ...]:
        """Rank the query, then filter claim vocabulary before counting hits."""
        must, avoid = _qualifiers(required), _qualifiers(excluded)
        if must & avoid:
            raise ValueError("A word cannot be both required and excluded")
        words = tuple(dict.fromkeys(tokenize(text(query, 256))))
        if not 1 <= len(words) <= 24 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Expected 1 to 24 search terms and 1 to 100 results")
        with self._selection(kind, status) as entries:
            scores = self._prepare(entries)(words)
            candidates = (
                (k, v)
                for k, v in scores.items()
                if k in entries and type(v) is float and math.isfinite(v) and v > 0
            )
            hits = []
            for subject, score in sorted(candidates, key=lambda p: (-p[1], p[0])):
                e = entries[subject]
                vocabulary = set(terms(e))
                if not must.issubset(vocabulary) or not avoid.isdisjoint(vocabulary):
                    continue
                matched = tuple(w for w in words if w in vocabulary)
                if not matched and self.backend != "latent":
                    continue
                hits.append(
                    Hit(subject, e.token, e.claim.statement, e.claim.kind, e.status, score, matched)
                )
                if len(hits) >= limit:
                    break
            return tuple(hits)
