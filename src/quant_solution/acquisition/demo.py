"""Original test publications. This module does not contact providers."""

from __future__ import annotations

import json

from ..project import Project
from .jobs import Queue
from .permissions import Action, Decision, Permissions
from .queries import Request

TITLE = "Measuring the cost of clockwork harvests"
PAPER = "10.99999/harvest"
PREPRINT = PAPER + ".draft"
CORRECTION = PAPER + ".notice"


def fixtures(request: Request) -> bytes:
    if request.provider == "openalex":
        work = {
            "id": "W9911",
            "doi": PAPER,
            "type": "article",
            "title": TITLE,
            "publication_year": 2025,
        }
        if request.cursor == "*":
            page = {
                "results": [dict(work, publication_year=2024)],
                "meta": {"next_cursor": "second"},
            }
        elif request.cursor == "second":
            page = {"results": [work, work]}
        else:
            raise ValueError("No such page")
    elif request.provider == "crossref":
        page = {
            "message": {
                "items": [
                    {"DOI": PAPER, "title": [TITLE], "type": "journal-article"},
                    {
                        "DOI": PREPRINT,
                        "title": [TITLE],
                        "type": "posted-content",
                        "relation": {"is-preprint-of": [{"id": PAPER, "id-type": "doi"}]},
                    },
                    {
                        "DOI": CORRECTION,
                        "title": ["Correction: " + TITLE],
                        "type": "journal-article",
                        "update-to": [{"type": "correction", "DOI": PAPER}],
                    },
                ]
            }
        }
    else:
        raise ValueError("No fixture for provider")
    return json.dumps(page).encode()


def discover(project: Project, query: str = "clockwork harvests") -> dict:
    """Use a dedicated empty demo project. A completed replay does not issue new requests."""
    q = Queue(project)
    jobs = []
    for provider in ("openalex", "crossref"):
        subject = "replay:" + provider
        for action in (Action.DISCOVER, Action.METADATA, Action.STORE):
            if not q.permissions.check(subject, action).revision:
                q.permissions.decide(
                    subject,
                    action,
                    Decision.ALLOW,
                    evidence="Original fixtures",
                    reason="Local demo only",
                )
        jobs.append(q.submit(provider, query))
    # Persist an interrupted attempt without accepting its response.
    first = jobs[0]
    if not q.audit(first):

        class SimulatedInterruption(Exception):
            pass

        # Use a dedicated signal so an unexpected interruption leaves the reservation open.
        def halt(request):
            raise SimulatedInterruption()

        try:
            q.step(first, replay=halt)
        except SimulatedInterruption:
            q = Queue(Project(project.root))
            q.resolve(first, q.audit(first)[-1]["id"], retry=True)

    for job in jobs:
        for _ in range(4):
            if q.status(job)["state"] == "done":
                break
            q.step(job, replay=fixtures)
        if q.status(job)["state"] != "done":
            raise RuntimeError("Incomplete demo")
    scope = "publication:" + PAPER
    if not q.permissions.check(scope, Action.DOWNLOAD).revision:
        q.permissions.decide(
            scope,
            Action.DOWNLOAD,
            Decision.DENY,
            reason="No full text grant",
            evidence="Metadata only",
        )
    denied = False
    with project.db() as db:
        try:
            Permissions.require(db, scope, Action.DOWNLOAD)
        except PermissionError:
            denied = True
    cat = q.catalogue(*jobs)
    return {
        "jobs": jobs,
        "observations": len(cat.history()),
        "groups": len(cat.groups()),
        "versions": len(cat.versions()),
        "works": len(cat.works()),
        "relationships": [r.kind for r in cat.relationships()],
        "year_revisions": [o.record.year for o in cat.history(("openalex", "W9911"))],
        "download_denied": denied,
        "attempts": sum(len(q.audit(j)) for j in jobs),
        "uncertain": sum(a["outcome"] == "uncertain" for j in jobs for a in q.audit(j)),
    }
