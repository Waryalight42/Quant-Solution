# Offline comparison of structured readers

**Keep the source and its structure.** In these invented documents, one
article reader turned a fraction into a four-digit integer. A TEI metadata
reader removed a leading plus sign. Both still produced readable sentences.

The [trial](../src/quant_solution/research/markup_trials.py) runs eleven
fixed UTF-8 examples covering HTML, JATS and GROBID-style TEI. It never
contacts GROBID, converts a PDF, fetches a page or ingests user documents.
The production reader and permission ledger are unchanged.

## Reproduce

The core run needs only the standard library and this checkout. The other
readers are optional. Use a separate environment for the comparison. These
PowerShell commands request wheels from PyPI during installation. The
benchmark and tests run offline.

```powershell
uv --no-config venv --python 3.13 .local/reader-comparison
$python = ".local/reader-comparison/Scripts/python.exe"
uv --no-config pip install --python $python --only-binary :all: --default-index https://pypi.org/simple trafilatura==2.4.0 lxml==6.2.1 defusedxml==0.7.1 grobid-tei==0.3.0
$env:PYTHONPATH = (Resolve-Path src).Path
& $python -m quant_solution.research.markup_trials
& $python -m unittest discover -s tests -p test_markup_trials.py -v
```

The JSON report includes each page's SHA-256, the reader versions, raw output,
matching locations, refusals, missed values and any core quarantine flags.
`SAMPLES` holds the original documents and hand-authored checks. The fixture
digest for this run was
`713e49064a8fee68ab7c0c4d1d24df8e7016ad40b925b58695c628ba5bb8f421`.
Two consecutive runs returned identical results on Windows x64, CPython 3.13.1,
Expat 2.6.4 and libxml2 2.11.9. The seventeen hash-verified wheels totaled
6,641,404 bytes. The commands pin the four readers. Transitive versions and
wheel sizes can vary across installations.

## Results

Compare rows within one format. Every applicable reader sees identical source
bytes. Refusals stay in the denominator. Unsupported formats receive no score.

| Format | Reader | Pages read | Exact values | Values with source paths | Roles retained |
| --- | --- | ---: | ---: | ---: | ---: |
| HTML | Core | 5/5 | 12/12 | 12/12 | 9/9 |
| HTML | lxml XML mode | 5/5 | 12/12 | 12/12 | 9/9 |
| HTML | lxml strict HTML mode | 1/5 | 2/12 | 2/12 | 2/9 |
| HTML | Trafilatura | 5/5 | 9/12 | 0/12 | 0/9 |
| JATS | Core | 3/3 | 8/8 | 8/8 | 6/7 |
| JATS | lxml XML mode | 3/3 | 8/8 | 8/8 | 7/7 |
| JATS | defusedxml | 3/3 | 8/8 | 8/8 | 7/7 |
| TEI | Core XML | 3/3 | 9/9 | 9/9 | 2/6 |
| TEI | lxml XML mode | 3/3 | 9/9 | 9/9 | 6/6 |
| TEI | defusedxml | 3/3 | 9/9 | 9/9 | 6/6 |
| TEI | grobid-tei | 3/3 | 6/9 | 0/9 | 0/6 |

Each exact value must occur as a complete token or literal phrase within a
single reading. A repeated match counts once. No rounding, sign repair,
whitespace repair or joining fragments earns credit. A role check also
requires an explicit association, such as a number inside a table cell or a
raw reference target. A MathML role records containment only. The comparison
does not establish algebraic correctness. Source paths are available only for
the core and tree projections. An `output:` location identifies a reader's
result. It gives no original source span.

The shared tree projection assigns roles and records namespace-qualified
element paths with one-based child positions, text, tails, IDs and target
attributes. It is deliberately small. Its paths use the trial's own syntax and cannot be evaluated as XPath. lxml and defusedxml shared that projection and agree on
the six XML examples. Both are subject to the same projection errors.
The core uses its own component-aware regions and byte or line positions.
An exact match can still be quarantined. The core quarantined all 19 TEI
readings as unknown structure. The optional readers have no permission model.

### Failure cases worth retaining

- Trafilatura removed all four navigation decoys. The core and lxml XML
  retained all four. Trafilatura flattened MathML for 23 over 67 into
  `2367`, and the superscript in `10<sup>−3</sup>` became `10−3`. Its
  textual table rendering retained amounts but exposed no source cell
  locators. Use article text as a discovery aid.
- The strict lxml HTML parser rejected four pages that contained HTML5
  elements such as `nav`. It read the simple nested table. The XML profile
  succeeded because every HTML example was also well-formed XML. Ordinary
  browser HTML is outside that result. No repair fallback ran.
- grobid-tei found the cited bibliography ID `b7` and the section heading.
  It exposed no source path for the exact target `#b7`. It changed the
  metadata title `Signed change +4.875%` to `Signed change 4.875%`.
  Its paragraph view skipped the note and table amount. It also merged
  the original and corrected balances into consecutive numbers. The report
  leaves the raw output visible and marks every example for review.

## Guidance for the core reader

1. Keep the source digest, revision, parser version, byte location and
   component grant together. TEI is a derivative. Keep its identity separate
   from any originating PDF, conversion version, page or coordinate metadata.
   A TEI element path alone cannot establish a PDF page location.
2. Preserve the original XML namespace URI, case-sensitive local name,
   `xml:id` and local `target` or JATS `rid` before any projection. Require
   a unique target of the expected type in the same revision. Keep missing,
   multiple, foreign or conflicting references unresolved. Check access to
   both ends before presenting a link.
3. Retain XML text and tails in document order. Keep MathML structure,
   TeX alternatives, superscripts, nested cells, notes, headings and
   bibliography components distinct. Show original and proposed replacement
   separately. A human decision must identify both source readings.
4. Keep unsupported TEI components quarantined. Add explicit grants and
   versioned locator tests before exposing new elements. Mark navigation
   separately for search instead of deleting source evidence. A successful
   optional parse never overrides a core refusal.

## Limits and attribution

A shared preflight applies the core's strict markup policy, checks the
expected root and namespaces and requires XML-compatible syntax. The trial
limits each page to 16 KiB, 256 elements and depth 48. It excludes declarations,
DTDs, processing instructions, external links and ambiguous reference IDs.
Each reader runs sequentially in a fresh child with a 384 MiB cap, a
20-second deadline and a 512 KiB JSON limit. Python network calls and child
process launches are blocked. The observed count of outbound connection,
send and DNS attempts was zero. This is no guarantee about arbitrary native
code. This regression suite does not measure real-world recall.

| Project | License | Code path exercised |
| --- | --- | --- |
| [lxml 6.2.1](https://pypi.org/project/lxml/6.2.1/) | BSD-3-Clause | [Strict XML and HTML parsing](https://lxml.de/parsing.html) without network access or recovery. XML DTD loading and entity resolution are disabled. |
| [defusedxml 0.7.1](https://pypi.org/project/defusedxml/0.7.1/) | Python Software Foundation | ElementTree with DTDs, entities and external references forbidden. |
| [Trafilatura 2.4.0](https://pypi.org/project/trafilatura/2.4.0/) | Apache-2.0 | [Local text extraction](https://trafilatura.readthedocs.io/en/latest/corefunctions.html) with tables and fast mode, without metadata, links, images or comments. |
| [grobid-tei 0.3.0](https://pypi.org/project/grobid-tei/0.3.0/) | MIT | In-memory TEI parsing, metadata, body paragraphs, reference counts and citations by section. The HTTP client is unused. |

The reader licenses do not grant rights to a document. Storage, extraction
and redistribution need their own authorization. No third-party source,
model or wheel is bundled. Review transitive and native library notices,
including libxml2 and libxslt, before redistributing dependencies.


<details>
<summary>Exact CPython 3.13 Windows x64 wheel hashes for replay</summary>

For the same wheel set, save the lines below as `.local/reader-pins.txt`.
Use the following command in place of the installation line above. The
hashes are specific to this platform and interpreter.

```powershell
uv --no-config pip install --python $python --require-hashes --only-binary :all: --default-index https://pypi.org/simple -r .local/reader-pins.txt
```

```text
certifi==2026.11.20 --hash=sha256:7422df25243767b9877031a2248cb14d09ddac9beee846f4cef3d5c9191d488f
charset-normalizer==3.5.3 --hash=sha256:cb18428af7399e0a6f7e3b45f110d57a1a47cf07fd4b3ce50e2366d99a38959a
courlan==1.5.0 --hash=sha256:a5b121409f864e6ddf39a026ebafabf59c64511d11b336ae30ad4034bbd42b77
dateparser==1.5.1 --hash=sha256:1d312d2dbc3cddd61fe96d336af733b54bd01d7beb5657a432c7d1c2a144a5c8
defusedxml==0.7.1 --hash=sha256:a352e7e428770286cc899e2542b6cdaedb2b4953ff269a210103ec58f6198a61
grobid-tei==0.3.0 --hash=sha256:60ef756b5d6ccc5c951f1c875ccba478f918642e85bbdd9e8e94fde890f4378e
htmldate==1.11.0 --hash=sha256:2a5a0d80cce38d3f986a64bb9ab64ba03e5953159b38fd78a841492131ead348
idna==3.22 --hash=sha256:31a31af1332d71003834bba75d6ace36b5c68932a27e803d745d3fb0e78988e4
lxml==6.2.1 --hash=sha256:312dcab1b25318de631490c7ba849bf4fcaa93715a3f79ac1ef05c4f2835a368
python-dateutil==4.0.0 --hash=sha256:a5e246f79eb80475e691bf93862cead98decd8a498cf53ba0516fcdc0f50dc1c
pytz==2026.6 --hash=sha256:7fed3fee8fd6bd4a2b7b75a8d56021d0624127bf69bd5691f115db929ac570b3
regex==2026.12.31 --hash=sha256:aa55a33990ad2f9affd99517d621fabedce3305f4b6c3494b3d91bfb975e9b06
requests==2.34.2 --hash=sha256:2a0d60c172f83ac6ab31e4554906c0f3b3588d37b5cb939b1c061f4907e278e0
trafilatura==2.4.0 --hash=sha256:49dec72fb60d8bc0bb393a8b447706b511593fe88cfb1fd10d47e35ea2e2bf77
tzdata==2026.6 --hash=sha256:0a10eec6e13ef16b627fabed9a5f2ba61a62b1c67f327305f4e7e412a70b4aec
tzlocal==5.4.5 --hash=sha256:ecab534f6d65d9deb4c4ea52c121ab6dd5958e9b878e71dcb102578269752454
urllib3==2.8.1 --hash=sha256:12e17a1ecf5a4b92c85b50e43c624b039033bf0ffadb98f77cd8e53fa57b0435
```

</details>
