"""Replay a complete, disposable study using invented records and optional local formula review."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol

from ..acquisition import demo
from ..acquisition.jobs import Queue
from ..acquisition.permissions import Action, Decision, Permissions
from ..acquisition.pipeline import Catalogue
from ..documents.detection import detect
from ..documents.library import Document, scope
from ..documents.money import read_amount
from ..integrations.tools import Tools
from ..knowledge.gaps import Objective, investigate
from ..knowledge.graph import Graph
from ..knowledge.notebook import Conflict, Notebook
from ..knowledge.records import Anchor, Claim, Formula, Link, Review, Revision
from ..knowledge.search import Index
from ..project import Project, fingerprint
from ..verification.math import parse
from .quantimpact.evidence import CONVENTIONS, Assessment, assess_npv

_SOURCE = "harvest-note"
_TARGET = "harvest.npv"
_REVIEWER = "scripted-synthetic-reviewer"
_LOCAL = "local-formula-reviewer"
_NOTE = """One period is one year. Use an effective decimal rate of 0.10
-80 + 99 / (1 + 0.10)
-USD 80.00
USD 99.00
"""


@dataclass(frozen=True)
class ReviewCard:
    """A single revision shown to the local reviewer. No file or project handle."""

    token: str
    location: str
    source: str
    timing: str
    reading: str
    status: str
    assumptions: tuple[str, ...]


@dataclass(frozen=True)
class Attestation:
    token: str
    transcription: str
    acknowledge: tuple[str, ...]


class Reviewer(Protocol):
    """Trusted local UI hooks. Returning None at either step stops the exercise."""

    def correct(self, card: ReviewCard) -> str | None:
        """Transcribe the source exactly."""

    def attest(self, card: ReviewCard) -> Attestation | None:
        """Inspect the normalized correction and explicitly accept its assumptions."""


def _require(ok: bool, stage: str) -> None:
    if not ok:
        raise RuntimeError(f"Walkthrough check failed during {stage}")


def _blocked(error: type[Exception], operation: Callable[[], object]) -> str:
    try:
        operation()
    except error as conflict:
        return type(conflict).__name__
    raise RuntimeError("An operation unexpectedly succeeded")


def _catalogue(project: Project, query: str, replay: dict) -> dict:
    jobs = replay["jobs"]
    queue = Queue(Project(project.root))
    loaded = queue.catalogue(*jobs)
    catalogue = Catalogue.restore(loaded.checkpoint(project.root / "snapshot"))
    _require(
        catalogue.history() == loaded.history() and catalogue.works() == loaded.works(),
        "catalogue restoration",
    )
    versions = {v.kind: v for v in catalogue.versions()}
    article, preprint, notice = (versions[k] for k in ("journal-article", "preprint", "correction"))
    relations = {(r.kind, r.source, r.target) for r in catalogue.relationships()}
    providers = sorted(r.provider for r in article.records)
    received = sum(queue.status(j)["received"] for j in jobs)
    repeated = received - len(catalogue.history())
    _require(
        repeated == 1
        and providers == ["crossref", "openalex"]
        and all(r.doi == demo.PAPER for r in article.records)
        and preprint.work_id == article.work_id != notice.work_id
        and ("is-preprint-of", preprint.id, article.id) in relations
        and ("correction-of", notice.id, article.id) in relations,
        "identity resolution",
    )
    states = [queue.status(j)["state"] for j in jobs]
    attempts = [a for job in jobs for a in queue.audit(job)]
    _require(
        all(s == "done" for s in states)
        and replay["download_denied"]
        and replay["year_revisions"] == ["2024", "2025"]
        and sum(a["outcome"] == "uncertain" and a["charged"] == 1 for a in attempts) == 1,
        "discovery replay",
    )
    return {
        "query": query,
        "states": states,
        "attempts": len(attempts),
        "received": received,
        "replayed_duplicates": repeated,
        "observations": len(catalogue.history()),
        "article_providers": providers,
        "article": article.id,
        "year_revisions": replay["year_revisions"],
        "works": len(catalogue.works()),
        "versions": sorted(versions),
        "relationships": sorted(r[0] for r in relations),
        "download_denied": replay["download_denied"],
    }


@dataclass(frozen=True)
class _Study:
    revision: str
    rate: Decimal
    amounts: tuple[Decimal, ...]
    target: Fraction
    injected: Fraction

    def objective(self, base: Objective) -> Objective:
        return replace(base, inputs=(("rate", str(self.rate)),), assumptions=CONVENTIONS)

    def assess(self, book: Notebook, *, perturb: bool) -> Assessment:
        return assess_npv(
            book,
            _TARGET,
            self.revision,
            marker="USD",
            rate=self.rate,
            assumptions=CONVENTIONS,
            reported=float(self.injected if perturb else self.target),
            threshold=0.0,
            materiality=1.0,
            injected=perturb,
        )


def _accept(
    book: Notebook, event: Revision, *, assumptions: tuple[str, ...] = (), reading: str = ""
) -> Revision:
    return book.review(
        event.claim.key,
        event.token,
        Review.ACCEPT,
        actor=_REVIEWER,
        reason="Compared the invented note and its declarations by scripted review",
        acknowledge=assumptions,
        transcription=reading,
    )


def _review(book: Notebook, doc: Document, reviewer: Reviewer | None) -> tuple[_Study, dict]:
    extraction = book.library.extract(doc.id)
    rows = book.library.observations(extraction.id)
    located = [(r, c) for r in rows for c in detect(r.region, quantities=True)]
    ((origin, candidate),) = [(r, c) for r, c in located if c.reason != "quantity"]
    (timing,) = [r for r in rows if r.region.raw.startswith("One period ")]
    rate = Decimal(timing.region.raw.split()[-1])
    amounts = []
    anchors = []
    for row, c in located:
        if c.reason == "quantity":
            amount = read_amount(c.raw)
            if amount is None or amount.marker != "USD":
                raise RuntimeError("Ambiguous synthetic payment")
            amounts.append(amount.value)
            anchors.append(Anchor(row.id, c.start, c.end))
    _require(len(amounts) == 2 and amounts[0] < 0 < amounts[1], "signed cash-flow extraction")
    # Independent, exact one-period calculation from complete currency lines.
    target = Fraction(amounts[0]) + Fraction(amounts[1]) / (1 + Fraction(rate))
    term = Claim("period", "definition", timing.region.raw, (Anchor(timing.id),))
    period = book.propose(term, actor=_REVIEWER, reason="Locate timing and the effective rate")
    _accept(book, period)

    # The sign error is injected into a proposed reading only. Source bytes stay immutable.
    wrong = candidate.raw.replace("+", "-", 1)
    identity = Claim(
        "discount",
        "identity",
        "Discount the later receipt and add the opening amount.",
        (Anchor(origin.id, candidate.start, candidate.end),),
        links=(Link("requires", term.key),),
        assumptions=CONVENTIONS,
        formula=Formula(wrong, str(target)),
    )
    draft = book.propose(identity, actor=_REVIEWER, reason="Inject a transcription sign error")
    witness = draft.check["counterexample"]
    _require(
        draft.check["status"] == "contradiction"
        and witness["basis"] == "rational"
        and Fraction(witness["right"]) == target,
        "contradiction detection",
    )
    conflict = _blocked(
        Conflict, lambda: _accept(book, draft, assumptions=CONVENTIONS, reading=wrong)
    )
    unsupported = investigate(
        book,
        Objective(
            "Is the discount calculation supported?", (identity.key,), assumptions=CONVENTIONS
        ),
    )
    _require(unsupported.withheld, "withhold unsupported result")

    original = book.library.get(origin.id).region.raw
    span = identity.anchors[0].excerpt(original)
    card = ReviewCard(
        draft.token,
        candidate.locator,
        span,
        timing.region.raw,
        wrong,
        draft.check["status"],
        draft.claim.declarations,
    )
    actor = _REVIEWER if reviewer is None else _LOCAL
    reading = span if reviewer is None else reviewer.correct(card)
    if reading is None:
        raise Conflict("Formula correction declined")
    if type(reading) is not str or reading != span:
        raise Conflict("Retype the complete original formula span")
    reconstructed = parse(reading).normalized
    correction = book.correct(
        replace(identity, formula=Formula(reconstructed, str(target))),
        draft.token,
        actor=actor,
        reason="Restore the receipt sign from the original span",
    )
    _require(
        correction.check["status"] == "consistent" and not book.get(identity.key).accepted,
        "correction requires fresh review",
    )
    missing_ack = _blocked(Conflict, lambda: _accept(book, correction, reading=reconstructed))
    if reviewer is None:
        approved = _accept(book, correction, assumptions=CONVENTIONS, reading=reconstructed)
    else:
        revised = replace(
            card,
            token=correction.token,
            reading=reconstructed,
            status=correction.check["status"],
            assumptions=correction.claim.declarations,
        )
        reply = reviewer.attest(revised)
        if reply is None:
            raise Conflict("Formula attestation declined")
        if (
            type(reply) is not Attestation
            or type(reply.token) is not str
            or reply.token != revised.token
            or type(reply.transcription) is not str
            or reply.transcription != revised.reading
            or type(reply.acknowledge) is not tuple
            or any(type(item) is not str for item in reply.acknowledge)
        ):
            raise Conflict("Attest the current corrected revision and its exact reading")
        approved = book.review(
            identity.key,
            reply.token,
            Review.ACCEPT,
            actor=actor,
            reason="Local callback attested the corrected reading and conventions",
            acknowledge=reply.acknowledge,
            transcription=reply.transcription,
        )

    schedule = Claim(
        _TARGET,
        "financial_application",
        "Harvest cashflows in USD are ordered from the initial cost to the one-year receipt.",
        tuple(anchors),
        links=(Link("requires", identity.key),),
        assumptions=CONVENTIONS,
    )
    proposal = book.propose(
        schedule, actor=_REVIEWER, reason="Check amount order against the signed lines"
    )
    final = _accept(book, proposal, assumptions=CONVENTIONS)
    _require(
        book.library.get(origin.id).region.raw == original and book.get(_TARGET).accepted,
        "preserve evidence across correction",
    )
    study = _Study(final.token, rate, tuple(amounts), target, Fraction(witness["left"]))
    return study, {
        "artifact": doc.artifact.digest,
        "reference": doc.reference,
        "engine": extraction.engine,
        "locations": [r.region.locator for r in rows],
        "expression_location": candidate.locator,
        "original": original,
        "mistyped": wrong,
        "counterexample": witness,
        "draft_status": draft.check["status"],
        "blocked_approval": conflict,
        "withheld": unsupported.withheld,
        "reconstructed": reconstructed,
        "correction_status": correction.check["status"],
        "missing_acknowledgement": missing_ack,
        "declarations": list(book.get(_TARGET).revision.acknowledged),
        "formula_history": [r.action.value for r in book.history(identity.key)],
        "reviewer": final.actor,
        "formula_reviewer": approved.actor,
        "formula_attested": approved.transcription == reconstructed,
    }


def _investigate(book: Notebook, study: _Study, objective: Objective) -> dict:
    graph = Graph(book).walk(_TARGET)
    with Index(book) as index:
        count = index.rebuild()
        hits = index.find("harvest cashflows")
    incomplete = investigate(book, objective)
    complete = investigate(book, study.objective(objective))
    _require(
        graph.nodes == (_TARGET, "discount", "period")
        and not graph.truncated
        and bool(hits)
        and hits[0].token == study.revision
        and incomplete.withheld
        and "rate" in incomplete.missing
        and set(incomplete.undeclared) == set(CONVENTIONS)
        and not complete.withheld
        and {f.subject for f in complete.supported} == set(graph.nodes),
        "prerequisite and rate review",
    )
    return {
        "indexed": count,
        "hits": [h.subject for h in hits],
        "dependencies": graph.edges,
        "initially_withheld": incomplete.withheld,
        "missing": incomplete.missing,
        "undeclared": incomplete.undeclared,
        "verified_targets": complete.verified_targets,
        "supported": [f.subject for f in complete.supported],
    }


def _recover(project: Project, query: str) -> dict:
    # Exercise explicit owner recovery after the replay worker has stopped.
    class Stopped(Exception):
        pass

    def stop(_request):
        raise Stopped()

    queue = Queue(project)
    job = queue.submit("crossref", query, run="interrupted-replay")
    _blocked(Stopped, lambda: queue.step(job, replay=stop))
    saved = Queue(Project(project.root))
    (attempt,) = saved.audit(job)
    states = [saved.status(job)["state"]]
    _require(attempt["outcome"] == "reserved", "interruption receipt")
    saved.resolve(job, attempt["id"])
    states.append(saved.status(job)["state"])
    saved.resume(job)
    states.append(saved.status(job)["state"])
    saved.step(job, replay=demo.fixtures)
    reopened = Queue(Project(project.root))
    states.append(reopened.status(job)["state"])
    first, last = reopened.audit(job)
    _require(
        first["outcome"] == "uncertain"
        and first["charged"] == 1
        and last["outcome"] == "accepted"
        and states == ["running", "held", "retry", "done"],
        "charged recovery",
    )
    return {
        "states": states,
        "outcomes": [first["outcome"], last["outcome"]],
        "uncertain_charged": bool(first["charged"]),
        "received": reopened.status(job)["received"],
    }


def _evaluate(book: Notebook, study: _Study, objective: Objective) -> dict:
    coverage = _investigate(book, study, objective)
    control = study.assess(book, perturb=False)
    altered = study.assess(book, perturb=True)
    case = altered.impact["cases"][0]
    _require(
        Fraction(control.reference_numerator, control.reference_denominator) == study.target
        and not control.impact["decision_reversals"]
        and case["decision_reversal"]
        and case["material"]
        and case["reversal_resolved"]
        and control.estimate == altered.estimate
        and control.observations == altered.observations,
        "controlled reversal",
    )
    reopened = Notebook(Project(book.project.root))
    repeated = study.assess(reopened, perturb=True)
    _require(
        altered == repeated and coverage == _investigate(reopened, study, objective),
        "recalculation after reopen",
    )
    return {
        "coverage": coverage,
        "cashflows": [str(v) for v in study.amounts],
        "marker": control.marker,
        "rate": control.rate,
        "exact_npv": str(study.target),
        "estimate": control.estimate,
        "control_reversals": control.impact["decision_reversals"],
        "injected": altered.injected,
        "perturbation": {
            field: case[field]
            for field in (
                "reported",
                "absolute_error",
                "threshold",
                "materiality",
                "decision_reversal",
                "proposal",
                "reversal_resolved",
            )
        },
        "reproduced": altered == repeated,
    }


def run(*, reviewer: Reviewer | None = None) -> dict:
    """Study fixed fixtures in a new temporary directory. Only formula review is replaceable."""
    with TemporaryDirectory(prefix="quant-study-") as folder:
        root = Path(folder)
        study_dir = root / "project"
        study_dir.mkdir()  # Must be new. No caller can supply a populated project.
        project = Project(study_dir, create=True)
        objective = Objective(
            "Clockwork harvest net present value?", (_TARGET,), variables=("rate",)
        )
        query = objective.question.removesuffix("?")
        metadata = _catalogue(project, query, demo.discover(project, query))
        note = root / "exercise.txt"
        note.write_text(_NOTE, encoding="utf-8", newline="\n")
        book = Notebook(project)
        ledger = Permissions(project)
        subject = scope(_SOURCE)

        def allow(action: Action) -> None:
            ledger.decide(
                subject,
                action,
                Decision.ALLOW,
                reason="Use only in this temporary exercise",
                evidence="Original synthetic note generated here",
            )

        denied_import = _blocked(PermissionError, lambda: book.library.import_file(_SOURCE, note))
        allow(Action.STORE)
        doc = book.library.import_file(_SOURCE, note, reference=metadata["article"])
        denied_extraction = _blocked(PermissionError, lambda: book.library.extract(doc.id))
        allow(Action.EXTRACT)
        allow(Action.INDEX)
        study, review = _review(book, doc, reviewer)
        calculation = _evaluate(book, study, objective)
        recovery = _recover(project, metadata["query"])
        book = Notebook(Project(study_dir))
        after = study.assess(book, perturb=True)
        _require(
            after.estimate == calculation["estimate"],
            "calculation after job recovery",
        )

        selection = {_TARGET: study.revision}
        client = Tools(book.project, allow=frozenset({"search", "compute"}))
        search = {"query": "harvest"}
        denied_export = _blocked(PermissionError, lambda: book.export(selection))
        hidden = client.call("search", search)["hits"]
        allow(Action.EXPORT)
        stale = book.history(_TARGET)[0].token
        stale_export = _blocked(Conflict, lambda: book.export({_TARGET: stale}))
        denied_sharing = _blocked(
            PermissionError, lambda: book.export(selection, redistribute=True)
        )
        package = book.export(selection)
        (item,) = package["items"]
        _require(
            item["token"] == study.revision
            and item["key"] == _TARGET
            and item["statement_review"] == "scripted"
            and tuple(ref["observation"] for ref in item["evidence"]) == after.observations
            and item["other_prerequisites"] == 1
            and not package["redistribution_checked"]
            and all(
                "excerpt" not in ref and ref["artifact"] == doc.artifact.digest
                for ref in item["evidence"]
            ),
            "selective export",
        )
        visible = client.call("search", search)["hits"]
        model = client.call_for_model("search", search)["hits"]
        sdk = client.call(
            "compute",
            {
                "method": "npv",
                "values": {
                    "cashflows": [float(v) for v in study.amounts],
                    "rate": float(study.rate),
                },
            },
        )
        _require(
            not hidden
            and not model
            and len(visible) == 1
            and visible[0]["token"] == study.revision
            and sdk["value"] == calculation["estimate"],
            "scoped SDK",
        )
        summary = {
            "objective": objective.question,
            "discovery": metadata,
            "review": review,
            "calculation": calculation,
            "recovery": recovery,
            "denials": {
                "import": denied_import,
                "extraction": denied_extraction,
                "export": denied_export,
                "stale_export": stale_export,
                "redistribution": denied_sharing,
            },
            "sdk": {
                "before_export": len(hidden),
                "hits": [h["subject"] for h in visible],
                "model_hits": len(model),
                "npv": sdk["value"],
            },
        }
        return {"summary": summary, "result_digest": fingerprint(summary), "export": package}


if __name__ == "__main__":
    import sys

    if sys.argv[1:]:
        raise SystemExit("The walkthrough takes no arguments.")
    print(json.dumps(run(), indent=2, allow_nan=False))
