# Import and inspect a document

Use a dedicated directory you control on a trusted local disk. A project stores the original bytes as well as extracted text. Its SQLite database is plaintext. Do not open an untrusted workspace. Review the *whole source* for storage and processing rights first. An article license may exclude material inside the article.

## First local extraction

Run with Python 3.12+ and the installed package. This example creates its own text, grants only local storage and extraction, and deletes its temporary project on exit.

```python
from tempfile import TemporaryDirectory
from quant_solution.project import Project
from quant_solution.acquisition.permissions import Action, Decision
from quant_solution.documents.library import Library, scope
from quant_solution.documents.detection import detect

with TemporaryDirectory() as directory:
    library = Library(Project(directory, create=True))
    for action in (Action.STORE, Action.EXTRACT):
        library.permissions.decide(scope("lesson"), action, Decision.ALLOW,
                                   reason="Original example", evidence="Self-authored")
    doc = library.ingest("lesson", b"One period\nPV = 105 / 1.05", "text",
                         reference="lesson-one")
    result = library.extract(doc.id)
    for observation in library.observations(result.id):
        for item in detect(observation.region):
            print(observation.id, item.locator, item.start, item.end, item.raw)
```

For an authorized file, use `library.import_file("lesson", path, kind="jats")` instead of `ingest`. Keep the same source name for subsequent revisions. The optional reference is a local association like a citation identifier. No links are fetched. Use explicit, independent permissions for indexing, exporting or other uses. Never turn a permission error into an automatic grant.

| Format | Engine and installation | Scope |
| --- | --- | --- |
| Text, Markdown | Core line reader | UTF-8, line locators, no script or markup execution |
| JATS, XML, HTML | Core strict subset | Structured locators, component review, normalized MathML and inert TeX |
| DOI, CSL JSON, RIS, BibTeX | [Citation import and export](citations.md) | Install `.[bibliography]` for RIS and BibTeX |
| PDF | `.[pdf]` or `.[layout]` | Native text, optional word geometry and grid tables |
| PNG, JPEG, one PDF page | `.[ocr]` plus local English data | Explicit Tesseract recognition only |

### Integrity and recovery

The library hashes incoming bytes with SHA-256 and validates signatures or text constraints before inserting them. Successful storage does not imply successful parsing. Repeating an identical import after interruption reuses the committed artifact and revision. A new reference, type, content or storage grant creates a revision. `history(source)` lists versions under the active storage grant. After storage renewal, reimport to bind the current grant. A changed extraction grant needs a new run.

The default logical quota is 128 MiB. Set `Library(project, quota=...)` on first use. The quota covers source bytes and serialized extraction payloads. SQLite overhead, journals, decisions, temporary files and other modules need extra space. Each file is limited to 16 MiB, with a 2,000,000 byte text limit and smaller adapter limits. Direct local regular files are required. Link and drive checks do not protect against another process racing changes in an untrusted directory or network mounts disguised as local paths.

`inspections(source)` records rejection categories and content fingerprints for inspected failures, without echoing rejected bytes. Correct the input or permissions, then retry. A stored source that fails parsing stays available for owner review. Retrieval checks current revision, source hash, ordered payload fingerprints and grants. It refuses corrupt results and hides components with stale rights. Revocation restricts reads through the application. It does not erase past bytes, past exports or backups. The database owner can bypass application checks.

### Structured content

The XML reader uses Expat and rejects DTDs, entity declarations and external resolution. HTML accepts a small explicitly closed subset. Common active elements, resource-loading attributes, styles and scripts are refused. Processing instructions retain a target and locator with the payload omitted. There are limits of 48 levels, 20,000 nodes and 32 attributes per element. The parser records uncertainty for unfamiliar containers, ambiguous groups and alternative forms. Do not render extracted text as markup.

A source decision must cover temporary parsing of the **entire document**, including child components. Component checks happen after parsing, before storing or returning extracted regions. Review `result.pending`. Each returned name is scoped to a specific document revision with `component_scope(doc.id, name)`. Separate storage and extraction rulings are needed for each enclosing scope and the child itself. Re-extract after review. A withheld table does not authorize a formula within it. Quarantine markers remain warnings even after a grant. If whole-file inspection is disallowed, get a suitably redacted input first. Generic documents, plain text and PDFs cannot reliably identify third-party components.

### Layout and OCR

Use `library.extract(doc.id, engine="pdfplumber", page=1, box=(40, 60, 280, 110))` for a new observation of part of a page. Boxes use left, top, right, bottom from the upper left in PDF points or raster pixels. A crop is a processing selection, never a privacy boundary. Page numbers start at one. Automatic PDF routing prefers layout and falls back to pypdf when the layout backend is absent. That fallback has no coordinates and refuses cropped pages or box requests. A parser rejection does not trigger a weaker parser. Reading order, ligatures, spacing and rectangular grid detection need review. Irregular grids fall back to text lines. No OCR runs automatically.

For OCR choose `engine="tesserocr"` and `tessdata=Path("local-model-directory")`, with `page=1` for PDF input. Supply a trusted `eng.traineddata` separately. See [the dependency register](../THIRD_PARTY.yml) for the test revision and digest. The engine uses a bounded local snapshot and records its hash. Optional `segmentation="line"` or `"block"` changes the page segmentation assumption. PDF rendering uses 216 DPI. Inputs over 64 PDF pages or 8 million rendered pixels are outside this workflow. OCR confidence is an engine estimate, never verification.

Each observation exposes the document and artifact digest, run and region IDs, engine and version, configuration, location, raw engine text, NFC text with outer whitespace stripped, confidence when available and warnings. Formula detection returns source spans, without replacing uncertain characters. Check the exact source before accepting an interpretation.

Parsing uses an isolated Python process, a fresh working directory, a reduced environment, a default 20 second timeout and a 384 MiB process memory limit. Python audit hooks block common network and process operations. The worker is **not a security sandbox**. Native code can bypass these hooks. Use a separate restricted environment for potentially hostile documents. Low-level parser functions skip the library's permission and worker checks.

## Reproduce the formula study

Install the quality group and layout extra. Add OCR and the local model only for the last three calls.

```python
from pathlib import Path
from quant_solution.research.formula_fidelity import benchmark, scanned

print(benchmark())
models = Path("local-model-directory")
print(benchmark(models, crops=True))
print(benchmark(models, crops=True, line_mode=True))
print(scanned(models))
```

One local CPU run on a generated two-column PDF gave the following results. The 14 target formulas and two prose controls form a development fixture. The detector was refined on these examples. This does not measure unseen journal accuracy. Full-page matches are assigned once by location. Supplied crops bypass localization. Exact line matching excludes a line terminator. Relaxed matching removes whitespace only. Times include fresh workers and vary by machine.

| Task | Located | Exact lines | Relaxed matches | Wall seconds |
| --- | ---: | ---: | ---: | ---: |
| pypdf 7.4.2 text only | No geometry | 14/14 | Not scored | 0.483 |
| pdfplumber 0.11.11 page | 14/14 | 14/14 | 14/14 | 0.589 |
| Tesseract 5.5.4 page | 13/14 | 3/14 | 6/14 | 0.960 |
| pdfplumber, 14 given crops | Supplied | 14/14 | 14/14 | 8.859 |
| Tesseract, 14 automatic crops | Supplied | 0/14 | 6/14 | 7.953 |
| Tesseract, 14 single-line crops | Supplied | 0/14 | 6/14 | 8.547 |

Both coordinate engines gave zero false alarms on the page. OCR missed the subscript case and confused a negative sign, Greek letter, exponent and root. Single-line segmentation reduced empty crops from two to zero, with no gain in correct transcriptions. A separate four-line raster yielded 3/4 relaxed matches both before and after blur and downsampling. In both, `1.025^3` was read as `1.02543`. A second PDF page checks a small cash-flow table separately.
