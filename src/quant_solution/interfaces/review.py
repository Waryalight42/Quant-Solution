"""Local review of existing evidence. Importing this module never creates a window."""

from __future__ import annotations

import json
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

from ..acquisition.permissions import Action, Permissions, timestamp
from ..documents.library import Observation, component_scope, scope
from ..knowledge.notebook import Conflict, Notebook
from ..knowledge.records import Anchor, Entry, Review, Revision
from ..project import Project, text

_FILTERS = ("Needs review", "Blocked", "Accepted", "All visible")
_ACTIONS = {
    "Accept": Review.ACCEPT,
    "Request evidence": Review.REQUEST,
    "Disagree": Review.DISAGREE,
    "Defer": Review.DEFER,
    "Reject": Review.REJECT,
    "Reopen": Review.REOPEN,
    "Revoke": Review.REVOKE,
}


class Incomplete(ValueError):
    """An actionable form error without evidence or filesystem details."""


@dataclass(frozen=True)
class Item:
    subject: str
    token: str
    status: str
    blocked: bool


@dataclass(frozen=True)
class Panel:
    entry: Entry
    observations: tuple[Observation, ...]
    permissions: tuple[str, ...]

    @property
    def choices(self) -> tuple[str, ...]:
        state = self.entry.revision.action
        permitted = {Review.REOPEN, Review.REVOKE}
        if state not in (Review.REJECT, Review.REVOKE):
            permitted.update((Review.REQUEST, Review.DISAGREE, Review.REJECT))
            if state not in (Review.REQUEST, Review.DISAGREE):
                permitted.add(Review.DEFER)
                if not self.entry.blockers and state != Review.ACCEPT:
                    permitted.add(Review.ACCEPT)
        return tuple(name for name, action in _ACTIONS.items() if action in permitted)


class Session:
    """A snapshot for a single window. The ledger remains authoritative on every write."""

    def __init__(self, directory: str | Path):
        if not directory:
            raise ValueError("Select a trusted project folder")
        self.book = Notebook(Project(directory))
        self.selected: Panel | None = None
        self.items: tuple[Item, ...] = ()
        self._version: tuple[int | None, ...] = ()

    def _state(self) -> tuple[int | None, ...]:
        # A quick change signal. Include imports and deadlines even without a new decision.
        with self.book.project.db() as db:
            return tuple(
                db.execute(
                    """SELECT (SELECT max(seq) FROM knowledge_events),
                          (SELECT max(rowid) FROM documents),
                          (SELECT max(revision) FROM permission),
                          (SELECT min(expires_ms) FROM permission WHERE expires_ms>?)""",
                    (timestamp(),),
                ).fetchone()
            )

    def check(self) -> None:
        if self._state() != self._version:
            self.selected = None
            self.items = ()
            raise Conflict("Workspace changed. Refresh and select the claim again.")

    def queue(self, query: str = "", mode: str = _FILTERS[0]) -> tuple[Item, ...]:
        self.selected = None
        self.items = ()
        if mode not in _FILTERS:
            raise ValueError("Unknown filter")
        self._version = self._state()
        rows = []
        for subject, entry in sorted(self.book.entries().items()):
            if query.strip().casefold() not in subject:
                continue
            if mode == "Blocked" and not entry.blockers:
                continue
            if mode == "Accepted" and not entry.accepted:
                continue
            if mode == "Needs review" and entry.status in ("accepted", "rejected", "revoked"):
                continue
            rows.append(Item(subject, entry.token, entry.status, bool(entry.blockers)))
        self.check()
        self.items = tuple(rows)
        return self.items

    def inspect(self, item: Item) -> Panel:
        self.selected = None
        self.check()
        if item not in self.items:
            raise Conflict("Select a visible claim")
        entry, rows = self.book.inspect(item.subject)
        if entry.token != item.token:
            raise Conflict("Claim changed")
        grants = []
        with self.book.project.db() as db:
            for row in rows:
                names = [scope(row.document.source)]
                if row.region.component:
                    parts = row.region.component.split(".")
                    names.extend(
                        component_scope(row.document.id, ".".join(parts[:i]))
                        for i in range(1, len(parts) + 1)
                    )
                receipts = []
                for name in names:
                    store, extract = Permissions.require(db, name, Action.STORE, Action.EXTRACT)
                    receipts.append(f"Store #{store} · Extract #{extract}")
                grants.append(" / ".join(receipts))
        self.check()
        self.selected = Panel(entry, tuple(rows), tuple(grants))
        return self.selected

    def submit(
        self,
        choice: str,
        actor: str,
        reason: str,
        *,
        acknowledge: tuple[str, ...] = (),
        transcription: str = "",
    ) -> Revision:
        self.check()
        panel = self.selected
        if panel is None or choice not in panel.choices:
            raise Incomplete("Choose an available decision.")
        try:
            text(actor, 128)
            text(reason, 1024)
        except ValueError:
            raise Incomplete(
                "Enter a reviewer and reason without leading or trailing spaces."
            ) from None
        if actor == "scripted-synthetic-reviewer":
            raise Incomplete("Choose a personal reviewer label.")
        claim = panel.entry.claim
        if choice == "Accept":
            if acknowledge != claim.declarations:
                raise Incomplete("Review and tick each assumption individually.")
            if transcription != (claim.formula.reading if claim.formula else ""):
                raise Incomplete("Type the complete proposed reading to attest it.")
        elif acknowledge or transcription:
            raise Incomplete("Only acceptance records an attestation.")
        self.selected = None
        return self.book.review(
            claim.key,
            panel.entry.token,
            _ACTIONS[choice],
            actor=actor,
            reason=reason,
            acknowledge=acknowledge,
            transcription=transcription,
        )


def _claim(entry: Entry) -> str:
    claim, rev = entry.claim, entry.revision
    lines = [
        claim.statement,
        "",
        f"{claim.kind} · revision {rev.number} · {entry.status}",
        f"Last action by {rev.actor}",
        rev.reason,
    ]
    if entry.blockers:
        lines += ["", "BLOCKED", *entry.blockers]
    if claim.missing:
        lines += ["", "Missing definitions", *claim.missing]
    if claim.formula:
        lines += [
            "",
            "Proposed reading",
            claim.formula.reading,
            "",
            "Reference",
            claim.formula.reference,
            "",
            "Formula check",
            rev.check["status"],
        ]
        if rev.check.get("counterexample"):
            lines.append(json.dumps(rev.check["counterexample"], ensure_ascii=False))
    if claim.declarations:
        lines += ["", "Assumptions", *claim.declarations]
    if claim.links:
        lines += [
            "",
            "Relationships",
            *(f"{link.relation} · {link.target}" for link in claim.links),
        ]
    return "\n".join(lines)


def _evidence(anchor: Anchor, row: Observation, grants: str) -> str:
    region = row.region
    role = "Counterevidence" if anchor.against else "Supporting span"
    lines = [
        f"{role} · {row.document.source} · revision {row.document.revision}",
        f"{region.locator} · {row.engine} {row.version}",
        f"Characters [{anchor.start}, {anchor.end or len(region.raw)})",
    ]
    if region.page is not None:
        lines.append(f"Page {region.page}")
    if region.box is not None:
        lines.append(f"Bounds {region.box} {region.units}")
    if region.component:
        lines.append("Component " + region.component)
    if region.warnings:
        lines.append("Warnings · " + ", ".join(region.warnings))
    lines.extend(("Allowed · " + grants, "Observation " + row.id, ""))
    return "\n".join(lines) + "\n"


def _display(raw: str) -> str:
    """Render control codes visibly. Never pass terminal or bidirectional controls to Tk."""
    return "".join(c if c.isprintable() or c == "\n" else ascii(c)[1:-1] for c in raw)


class Window:
    """The event loop and native directory picker run only on explicit launch."""

    def __init__(self, root):
        import tkinter as tk
        from tkinter import filedialog, ttk
        from tkinter.scrolledtext import ScrolledText

        self.root = root
        self.errors = (
            ValueError,
            TypeError,
            LookupError,
            OSError,
            RuntimeError,
            OverflowError,
            sqlite3.Error,
            tk.TclError,
        )
        self.root.report_callback_exception = self._unexpected
        self.session: Session | None = None
        self.checks: list[tuple[str, tk.BooleanVar]] = []
        self.seen: set[int] = set()
        self.picker = filedialog.askdirectory
        self.rows: dict[str, Item] = {}
        root.title("Quant Solution · Evidence review")
        root.geometry("1130x750")
        root.minsize(850, 600)
        theme = ttk.Style(root)
        theme.configure("Treeview", rowheight=28)
        theme.configure("Title.TLabel", foreground="#143952", font="TkHeadingFont")
        theme.configure("Note.TLabel", foreground="#14584f", font="TkHeadingFont")

        header = ttk.Frame(root, padding=(16, 12))
        header.pack(fill="x")
        ttk.Label(header, text="EVIDENCE REVIEW", style="Title.TLabel").pack(side="left")
        self.project = tk.StringVar(root, "No project open")
        ttk.Label(header, textvariable=self.project).pack(side="left", padx=16)
        ttk.Button(header, text="Open trusted folder…", command=self.open).pack(side="right")
        ttk.Button(header, text="Refresh  F5", command=self.refresh).pack(side="right", padx=6)
        root.bind("<F5>", lambda _: self.refresh())

        self.message = tk.StringVar(root, "Choose a trusted folder containing project.sqlite.")
        ttk.Label(
            root,
            textvariable=self.message,
            anchor="w",
            style="Note.TLabel",
            padding=(16, 9),
            wraplength=800,
        ).pack(side="bottom", fill="x")
        body = ttk.Panedwindow(root, orient="horizontal")
        body.pack(fill="both", expand=True, padx=12)
        side = ttk.Frame(body, padding=4, width=260)
        right = ttk.Frame(body, padding=4)
        body.add(side, weight=1)
        body.add(right, weight=4)

        ttk.Label(side, text="Review queue", style="Title.TLabel").pack(anchor="w")
        self.filter = ttk.Combobox(side, values=_FILTERS, state="readonly", width=22)
        self.filter.current(0)
        self.filter.pack(fill="x", pady=(8, 2))
        self.filter.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        ttk.Label(side, text="Claim key contains").pack(anchor="w", pady=(5, 2))
        search = ttk.Frame(side)
        search.pack(fill="x", pady=(0, 8))
        self.query = ttk.Entry(search, width=16, exportselection=False)
        self.query.pack(side="left", fill="x", expand=True)
        self.query.bind("<Return>", lambda _: self.refresh())
        ttk.Button(search, text="Filter", command=self.refresh, width=6).pack(side="right")
        self.count = tk.StringVar(root)
        ttk.Label(side, textvariable=self.count).pack(anchor="w", pady=(0, 5))
        queue = ttk.Frame(side)
        queue.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(
            queue, columns=("key", "state"), show="headings", selectmode="browse", height=8
        )
        for col, title, width in (("key", "Claim", 119), ("state", "State", 105)):
            self.tree.heading(col, text=title, anchor="w")
            self.tree.column(col, width=width, minwidth=55)
        scroll = ttk.Scrollbar(queue, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda _: self.select())

        self.heading = tk.StringVar(root, "Select a claim")
        ttk.Label(right, textvariable=self.heading, style="Title.TLabel").pack(anchor="w")
        split = ttk.Panedwindow(right, orient="horizontal")
        split.pack(fill="both", expand=True, pady=6)

        def reader(title):
            frame = ttk.LabelFrame(split, text=title, padding=5)
            split.add(frame, weight=1)
            area = ScrolledText(
                frame,
                height=9,
                width=32,
                font="TkTextFont",
                background="#ffffff",
                foreground="#172c3c",
                wrap="word",
                relief="flat",
                padx=8,
                pady=6,
                spacing3=3,
                takefocus=True,
                exportselection=False,
                state="disabled",
            )
            area.pack(fill="both", expand=True)
            area.bind("<<Copy>>", lambda _: "break")

            def next_control(_):
                widget = area.tk_focusNext()
                if widget:
                    widget.focus_set()
                return "break"

            area.bind("<Tab>", next_control)
            return area

        self.claim = reader("Claim and checks")
        self.source = reader("Evidence · selected span highlighted")
        self.source.tag_configure("span", background="#ffe7aa", foreground="#2a2420")
        nav = ttk.Frame(right)
        nav.pack(fill="x")
        ttk.Label(nav, text="Observation").pack(side="left")
        self.anchor = ttk.Combobox(nav, state="disabled", width=22)
        self.anchor.pack(side="left", padx=8)
        self.anchor.bind("<<ComboboxSelected>>", lambda _: self.show_source())
        ttk.Label(nav, text="Local review only · no export").pack(side="right")

        form = ttk.LabelFrame(right, text="Record a decision", padding=8)
        form.pack(fill="x", pady=(9, 0))
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)
        self.choice = ttk.Combobox(form, state="disabled", width=16)
        self.choice.bind("<<ComboboxSelected>>", lambda _: self.form())
        self.actor = ttk.Entry(form, width=18, exportselection=False)
        self.reason = ttk.Entry(form, exportselection=False)
        self.reading = ttk.Entry(form, exportselection=False)
        for label, field, row, column, span in (
            ("Decision", self.choice, 0, 0, 1),
            ("Reviewer", self.actor, 0, 2, 1),
            ("Reason", self.reason, 1, 0, 3),
            ("Retype reading", self.reading, 2, 0, 3),
        ):
            ttk.Label(form, text=label).grid(row=row, column=column, sticky="w", padx=4)
            field.grid(row=row, column=column + 1, columnspan=span, sticky="ew", pady=3)
        self.conditions = ScrolledText(
            form,
            width=25,
            height=4,
            background="#ffffff",
            relief="flat",
            takefocus=False,
            state="disabled",
            font="TkDefaultFont",
            exportselection=False,
        )
        self.conditions.grid(row=3, column=0, columnspan=4, sticky="ew", pady=4)
        self.save = ttk.Button(form, text="Record decision", command=self.submit)
        self.save.grid(row=4, column=3, sticky="e")
        ttk.Label(form, text="Acceptance requires each assumption and all spans.").grid(
            row=4, column=0, columnspan=3, sticky="w"
        )
        self.clear()
        self.timer = self.root.after(2000, self.check)
        self.root.bind("<Destroy>", self._destroy, add="+")

    def _destroy(self, event):
        if event.widget is self.root:
            self.root.after_cancel(self.timer)

    @staticmethod
    def _fill(widget, value=""):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("end", value)
        widget.configure(state="disabled")

    def clear(self, *, queue=True):
        if self.session:
            self.session.selected = None
        if queue:
            self.tree.delete(*self.tree.get_children())
            self.rows.clear()
            self.count.set("")
        self.heading.set("Select a claim")
        self.seen.clear()
        for field in self.choice, self.anchor:
            field.set("")
            field.configure(state="disabled", values=())
        self.reason.delete(0, "end")
        self._fill(self.claim)
        self._fill(self.source)
        self.form()

    def _unexpected(self, *_):
        # Tk's default exception reporter can print evidence or local paths.
        self.root.destroy()
        print("Review window closed after an unexpected error.", file=sys.stderr)

    def stale(self):
        self.clear()
        self.session = None
        self.project.set("View closed")
        self.actor.delete(0, "end")
        self.query.delete(0, "end")
        self.message.set("Workspace changed or access unavailable. Reopen the trusted project.")

    def check(self):
        if self.session:
            try:
                self.session.check()
            except self.errors:
                self.stale()
        self.timer = self.root.after(2000, self.check)

    def open(self):
        directory = self.picker(
            title="Choose a trusted local project", mustexist=True, parent=self.root
        )
        if not directory:
            return
        self.clear()
        self.actor.delete(0, "end")
        self.query.delete(0, "end")
        self.filter.current(0)
        try:
            self.session = Session(directory)
            self.project.set(Path(directory).name[:36])
        except self.errors:
            self.stale()
            return
        self.refresh()

    def refresh(self):
        self.clear()
        if not self.session:
            self.message.set("Open a trusted project folder first.")
            return
        self.message.set("Checking current permissions and revisions…")
        self.root.update_idletasks()
        try:
            for item in self.session.queue(self.query.get(), self.filter.get()):
                state = "blocked" if item.blocked else item.status.replace("_", " ")
                row = self.tree.insert("", "end", values=(item.subject, state))
                self.rows[row] = item
        except self.errors:
            self.stale()
            return
        self.count.set(f"{len(self.rows)} visible in filter")
        self.message.set(
            "Select a claim to compare its evidence."
            if self.rows
            else "No visible matches. Check the filter and current source permissions."
        )

    def select(self):
        selected = self.tree.selection()
        self.clear(queue=False)
        if not selected or not self.session:
            return
        try:
            panel = self.session.inspect(self.rows[selected[0]])
            self.heading.set(panel.entry.claim.key)
            self._fill(self.claim, _claim(panel.entry))
            self.choice.configure(values=panel.choices, state="readonly")
            links = [
                f"{i} · {'against' if a.against else 'support'}"
                for i, a in enumerate(panel.entry.claim.anchors, 1)
            ]
            self.anchor.configure(values=links, state="readonly")
            self.anchor.current(0)
            self.show_source()
        except self.errors:
            self.stale()

    def show_source(self):
        if not self.session or not self.session.selected:
            return
        try:
            self.session.check()
            panel = self.session.selected
            i = self.anchor.current()
            row = panel.observations[i]
            anchor = panel.entry.claim.anchors[i]
            raw = row.region.raw
            self._fill(self.source, _evidence(anchor, row, panel.permissions[i]))
            self.source.configure(state="normal")
            self.source.insert("end", _display(raw[: anchor.start]))
            self.source.mark_set("focus_span", "end-1c")
            self.source.mark_gravity("focus_span", "left")
            self.source.insert("end", _display(anchor.excerpt(raw)), "span")
            self.source.insert("end", _display(raw[anchor.end :]) if anchor.end else "", ())
            self.source.see("focus_span")
            self.source.configure(state="disabled")
            self.seen.add(i)
            self.message.set(
                f"Opened {len(self.seen)} of {len(panel.observations)} observations. "
                "Control characters appear as escape sequences."
            )
        except self.errors:
            self.stale()

    def form(self):
        import tkinter as tk

        for widget in self.conditions.winfo_children():
            widget.destroy()
        self.checks.clear()
        self._fill(self.conditions)
        self.reading.configure(state="normal")
        self.reading.delete(0, "end")
        self.reading.configure(state="disabled")
        self.save.configure(state="normal" if self.choice.get() else "disabled")
        if not self.session or not self.session.selected or self.choice.get() != "Accept":
            return
        claim = self.session.selected.entry.claim
        if claim.formula:
            self.reading.configure(state="normal")
        self.conditions.configure(state="normal")
        for i, condition in enumerate(claim.declarations, 1):
            value = tk.BooleanVar(self.root, False)
            button = tk.Checkbutton(
                self.conditions,
                text=condition,
                variable=value,
                takefocus=True,
                wraplength=max(300, self.conditions.winfo_width() - 60),
                anchor="w",
                justify="left",
                background="#ffffff",
                foreground="#172c3c",
                selectcolor="#ffffff",
            )

            def scroll_to(_, line=i):
                self.conditions.see(f"{line}.0")

            button.bind("<FocusIn>", scroll_to)
            self.conditions.window_create("end", window=button)
            self.conditions.insert("end", "\n")
            self.checks.append((condition, value))
        self.conditions.configure(state="disabled")

    def submit(self):
        if not self.session or not self.session.selected:
            return
        choice = self.choice.get()
        try:
            if choice == "Accept" and len(self.seen) != len(self.session.selected.observations):
                raise Incomplete("Open each observation before accepting.")
            self.session.submit(
                choice,
                self.actor.get(),
                self.reason.get(),
                acknowledge=tuple(c for c, v in self.checks if v.get()),
                transcription=self.reading.get(),
            )
        except Incomplete as error:
            self.message.set(str(error))
            return
        except self.errors:
            self.stale()
            return
        self.refresh()
        if self.session:
            self.message.set(f"Recorded decision · {choice}")


def _root():
    import tkinter as tk

    class Desktop(tk.Tk):
        def readprofile(self, *args, **kwargs):
            # Do not load per-user Tk profile scripts.
            pass

    return Desktop()


def main() -> int:
    try:
        import tkinter as tk
    except ImportError:
        print("Install Python with Tk support to review in a window.", file=sys.stderr)
        return 2
    try:
        root = _root()
    except tk.TclError:
        print("No graphical display available. Use the command line instead.", file=sys.stderr)
        return 2
    Window(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
