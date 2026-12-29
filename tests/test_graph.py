"""Dependency projections over real local evidence and independent SCC controls."""

import unittest
from importlib.util import find_spec
from itertools import product
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from quant_solution.acquisition.permissions import Action, Decision
from quant_solution.documents.library import scope
from quant_solution.knowledge import graph
from quant_solution.knowledge.graph import Graph, Walk, cycle_groups
from quant_solution.knowledge.notebook import Notebook
from quant_solution.knowledge.records import Anchor, Claim, Link, Review
from quant_solution.project import Project, timestamp

BY = {"actor": "reader", "reason": "Synthetic dependency exercise"}
HAS_NX = find_spec("networkx") is not None


class ComponentsTests(unittest.TestCase):
    def test_all_three_vertex_graphs_against_transitive_closure(self):
        # Positive-length reachability, including direct self-loops.
        pairs = tuple(product("abc", repeat=2))
        for flags in product((False, True), repeat=len(pairs)):
            arcs = {pair for pair, flag in zip(pairs, flags, strict=True) if flag}
            edges = {a: tuple(b for b in "abc" if (a, b) in arcs) for a in "abc"}
            for via in "abc":
                arcs.update((a, b) for a, b in pairs if (a, via) in arcs and (via, b) in arcs)
            expected = {
                tuple(b for b in "abc" if (a, b) in arcs and (b, a) in arcs)
                for a in "abc"
                if (a, a) in arcs
            }
            self.assertEqual(cycle_groups(edges), tuple(sorted(expected)), edges)
            if HAS_NX:
                self.assertEqual(cycle_groups(edges, "networkx"), tuple(sorted(expected)), edges)

    def test_both_backends_reject_malformed_or_oversized_adjacency(self):
        edges: Any
        limit = 131073
        for engine in ("core", "networkx"):
            for edges in (
                {"a": "ab", "ab": ()},
                {"a": iter(("b",)), "b": iter(())},
                {"a": ("A bad ID",)},
                {"A": ("a",)},
                {"a": ("b",) * limit},
            ):
                with self.subTest(engine=engine), self.assertRaises(ValueError):
                    cycle_groups(edges, engine)

    def test_deep_chain_with_sink_and_duplicate_edges(self):
        edges: dict[str, tuple[str, ...]] = {f"k{i}": (f"k{i + 1}",) for i in range(3000)}
        edges["k2999"] = ("k2998", "k2998", "sink")
        self.assertEqual(cycle_groups(edges), (("k2998", "k2999"),))
        self.assertEqual(cycle_groups({}), ())
        if HAS_NX:
            self.assertEqual(cycle_groups(edges, "networkx"), cycle_groups(edges))
        else:
            with self.assertRaisesRegex(RuntimeError, "graph extra"):
                cycle_groups(edges, "networkx")
        with self.assertRaises(ValueError):
            cycle_groups(edges, "unknown")


class GraphTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book = Notebook(Project(folder.name, create=True))
        self.graph = Graph(self.book)
        self.anchor = self.seed("study")

    def decide(self, source, action, decision=Decision.ALLOW, expires=None):
        self.book.library.permissions.decide(
            scope(source),
            action,
            decision,
            reason="Original",
            evidence="Exercise",
            expires_ms=expires,
        )

    def seed(self, source):
        for action in (Action.STORE, Action.EXTRACT, Action.INDEX):
            self.decide(source, action)
        library = self.book.library
        document = library.ingest(source, f"Invented {source} record".encode(), "text")
        return Anchor(library.observations(library.extract(document.id).id)[0].id)

    def propose(self, name, *links, anchor=None):
        return self.book.propose(
            Claim(name, "definition", f"Entry {name}", (anchor or self.anchor,), links=links),
            **BY,
        )

    def test_walk_is_breadth_first_and_reports_only_dependency_cycles(self):
        self.propose("a", Link("requires", "c"), Link("requires", "b"), Link("cites", "d"))
        self.propose("b", Link("derives_from", "c"), Link("requires", "gap"))
        self.propose("c", Link("implements", "a"))
        self.propose("d", Link("related", "a"))
        self.assertEqual(self.graph.cycles(), (("a", "b", "c"),))
        self.assertEqual(
            self.graph.walk("a"),
            Walk(
                ("a", "b", "c"),
                (
                    ("a", "requires", "b"),
                    ("a", "requires", "c"),
                    ("b", "derives_from", "c"),
                    ("c", "implements", "a"),
                ),
                ("gap",),
                False,
            ),
        )
        self.assertEqual(
            self.graph.walk("a", reverse=True, relations=frozenset({"related"})),
            Walk(("a", "d"), (("d", "related", "a"),), (), False),
        )
        self.assertEqual(self.graph.walk("a", reverse=True).nodes, ("a", "c", "b"))
        self.assertEqual(self.graph.walk("a", relations=frozenset()).nodes, ("a",))
        if HAS_NX:
            self.assertEqual(self.graph.cycles(backend="networkx"), self.graph.cycles())

    def test_misaddressed_claim_rejected_before_walk(self):
        self.propose("original")
        with self.assertRaises(ValueError):
            graph.traverse({"redirected": self.book.get("original")}, "redirected")

    def test_limits_are_strict_and_already_seen_edges_survive(self):
        self.propose("a", Link("requires", "b"), Link("requires", "c"))
        self.propose("b", Link("requires", "a"))
        self.propose("c")
        self.assertEqual(self.graph.walk("a", depth=0), Walk(("a",), (), (), True))
        self.assertEqual(
            self.graph.walk("a", limit=2),
            Walk(("a", "b"), (("a", "requires", "b"), ("b", "requires", "a")), (), True),
        )
        self.assertFalse(self.graph.walk("a", limit=3, depth=1).truncated)
        for invalid in (
            {"depth": -1},
            {"depth": True},
            {"depth": 33},
            {"limit": 0},
            {"limit": 513},
            {"limit": True},
            {"reverse": 1},
            {"relations": {"requires"}},
            {"relations": frozenset({"unknown"})},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.graph.walk("a", **invalid)
        with self.assertRaises(KeyError):
            self.graph.walk("missing")

    def test_index_grant_expiry_hides_dependents_and_preserves_literal_links(self):
        self.propose("x", anchor=self.seed("other"))
        self.propose("dependent", Link("requires", "x"))
        self.propose("note", Link("cites", "x"))
        self.assertEqual(self.graph.walk("dependent").nodes, ("dependent", "x"))
        expires = timestamp() + 60_000
        self.decide("other", Action.INDEX, expires=expires)
        with patch("quant_solution.acquisition.permissions.timestamp", return_value=expires):
            for key in ("x", "dependent"):
                with self.assertRaises(KeyError):
                    self.graph.walk(key)
            self.assertEqual(
                self.graph.walk("note", relations=frozenset({"cites"})),
                Walk(("note",), (), ("x",), False),
            )
            self.assertIn("x", self.book.entries())
        self.decide("other", Action.INDEX, Decision.REVOKE)
        with self.assertRaises(KeyError):
            self.graph.walk("dependent")

    def test_review_revocation_breaks_cycle_and_prevents_start(self):
        start = self.propose("a", Link("requires", "b"))
        self.propose("b", Link("requires", "a"))
        self.assertEqual(self.graph.cycles(), (("a", "b"),))
        self.book.review("a", start.token, Review.REVOKE, actor=BY["actor"], reason=BY["reason"])
        self.assertEqual(self.graph.cycles(), ())
        self.assertEqual(self.graph.walk("b").boundary, ("a",))
        with self.assertRaises(KeyError):
            self.graph.walk("a")

    def test_changes_during_walk_and_cycles_are_refused(self):
        self.propose("a")
        for function, operation in (
            ("traverse", lambda: self.graph.walk("a")),
            ("cycle_groups", self.graph.cycles),
        ):
            original = getattr(graph, function)

            def race(*args, function=original, **kwargs):
                result = function(*args, **kwargs)
                self.decide("study", Action.INDEX, Decision.REVOKE)
                return result

            with patch.object(graph, function, race), self.assertRaises(PermissionError):
                operation()
            self.decide("study", Action.INDEX)
