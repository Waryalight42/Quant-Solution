# Testing mathematical answer checks offline

**Keep the [bounded scalar checker](mathematics.md) for reviewed notebook
claims.** Math-Verify found useful answers and read two small TeX matrices.
Its grader accepted missing domain restrictions, percentage scale errors and
unequal decimals. These trials leave the production parser, dependencies and
acceptance rules unchanged.

## Three separate questions

1. **Extraction.** Can Math-Verify select an answer from a synthetic response?
   The trial uses only its LaTeX extractor, first match, with string fallback
   disabled. It compares the selected scalar's evaluated text to a hand-written
   rational value, using Python fractions. No extracted answer becomes a
   reference for the next test.
2. **Equivalence.** Each engine receives the same 36 literal pairs from the
   [fixture](../src/quant_solution/research/math_trials.py). The reference
   is the right side. The core also receives any declared domain. The other
   paths have no corresponding domain argument. Math-Verify receives one
   dollar-delimited formula at a time. The other two external readers parse
   bare expressions. All three external paths use **the same** Math-Verify
   grader, reference first, strict mode, default precision. These are
   comparisons of parser and grader combinations.
3. **Proof.** No proof is attempted. A parsed pair can represent the wrong
   operation. A grader's negative result can reflect unsupported notation.
   Numerical agreement is recorded separately. No trial result can create
   a notebook review or attest a source transcription.

## What happened

The 36 judgments were fixed before running the parsers. Sixteen pairs are
equal, nine differ, and eleven should be withheld for ambiguity, a missing
declaration, an invalid operation or malformed input. For example, the
positive-root exercise depends on the sign of x. Cancelling `x-17` conceals
a pole. Growing 80 by 5% in each of two periods gives 88.2.
The test suite independently checks selected references with fractions.

| Reader and runtime | Pairs parsed / 36 | Matched equal / 16 | Matched different / 9 | Matched withheld / 11 | Negative on different / 9 | Sample only | Abstained |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Core, no optional worker | 31 | 11 | 0 | 0 | 8 | 3 | 14 |
| Math-Verify, ANTLR 4.11.0 | 26 | 9 | 0 | 4 | 7 | 0 | 11 |
| Direct latex2sympy2-extended, 4.11.0 | 26 | 9 | 0 | 4 | 7 | 0 | 11 |
| Strict SymPy LaTeX, 4.11.0 | 23 | 7 | 0 | 5–6 | 6 | 0 | 13 |
| Math-Verify, ANTLR 4.13.2 | 32 | 11 | 0 | 4 | 8 | 0 | 5 |
| Direct latex2sympy2-extended, 4.13.2 | 32 | 11 | 0 | 4 | 8 | 0 | 5 |

“Parsed” counts pairs with two representations, including undefined values.
“Matched” counts core `consistent` or an external `match`. “Abstained”
includes rejected syntax, review, unresolved cases and comparison errors.
Negative results on equal and withheld items appear separately in the JSON.

- **Extraction.** Math-Verify recovered 5/5 single answers with ANTLR
  4.13.2 and 4/5 with 4.11.0. Each offered a candidate on one of three
  controls. It selected 11 from a response offering both 5 and 11.
  It returned nothing for an unfinished response or an empty denominator.
- **Runtime mismatch.** On 4.11.0 the direct parser raised `AttributeError`
  at `atom.FUNC_GAMMA()` for both ordinary and escaped percentages. The
  generated `AtomContext` in the pinned wheel lacks that method for 4.11.0.
  The 4.13.2 variant has it and parsed both forms. Dependency checks passed
  in both environments.
- **Domains.** Four withheld cancellations matched in every external path.
  They include `x/x` on all reals, `x/x` without a declaration, the pole
  at 17 and the removable singularity at 2. The core withheld all four.
  It reported sample agreement for three valid restricted identities.
- **Repetition.** Across six fresh strict SymPy workers, the shared grader
  matched `0/0` to zero four times and returned no match twice. Both printed
  expressions stayed the same. All six matched `7/0` to itself. The other
  35 statuses were stable. Three fresh runs of each other external
  combination reproduced their respective held-out results.
- **Notation.** Math-Verify and the direct parser matched equivalent
  `pmatrix` and `bmatrix` forms and distinguished swapped rows. They
  interpreted the core's `bps(35)` as a product of symbols. On 4.13.2
  they also read `pv` and `fv` as products. Support for a parsed operator
  needs an independent semantic check.

### Additional scale and rounding controls

These four diagnostic pairs were added after inspecting the grading rules.
They remain outside the 36 held-out cases. All three possible external
parser paths matched both `1.2345671` against `1.2345672` and `0.00000001`
against `0.00000002` with the default six-place rounding. The two 4.13.2
paths matched `9%` against **both 9 and 0.09**. The core accepted 0.09 and
rejected all three false equalities. The 4.11.0 paths rejected percent
syntax before comparison. Strict mode alone does not enforce exact values.

**Decision.** Keep Math-Verify and latex2sympy2-extended in this fixed
research trial. The most useful next experiment is to show the original
matrix beside an independently validated grid of cells, with human review
of signs, shape and source span. Exclude the grader from automatic financial
or mathematical acceptance. The strict SymPy LaTeX path adds a conflicting
runtime requirement and unstable undefined-value handling. The project's
existing optional symbolic worker constructs objects from bounded operations
and does not call this LaTeX parser.

## Reproduce the controls

Run from the repository root with a local Python 3.12+ interpreter.
The example uses PowerShell, a pre-existing `.venv` for its interpreter and
`uv`. The setup fetches only the pinned public wheels from PyPI, roughly
7.4 MB of distinct wheel payloads across the two profiles. File sizes
exclude metadata and installed disk space. No trial dependency is added
to the project's environment or lockfile.

```powershell
$base = Join-Path (Get-Location) '.local\math-trials'
$env:TEMP = $env:TMP = $env:TMPDIR = Join-Path $base 'temp'
$env:UV_CACHE_DIR = Join-Path $base 'cache'
$env:UV_PYTHON_DOWNLOADS = 'never'
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
$env:OPENBLAS_NUM_THREADS = $env:MKL_NUM_THREADS = $env:OMP_NUM_THREADS = '1'
New-Item -ItemType Directory -Force -Path $env:TEMP | Out-Null

foreach ($antlr in '4.11.0', '4.13.2') {
    $name = if ($antlr -eq '4.11.0') { 'env' } else { 'env413' }
    $folder = Join-Path $base $name
    $python = Join-Path $folder 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python)) {
        uv --no-config venv --python .venv\Scripts\python.exe $folder
        if ($LASTEXITCODE) { throw 'Environment creation failed' }
    }
    uv --no-config pip install --python $python --only-binary :all: --no-deps `
        --index-url https://pypi.org/simple math-verify==0.9.0 `
        latex2sympy2-extended==1.11.0 "antlr4-python3-runtime==$antlr" `
        sympy==1.14.0 mpmath==1.3.0
    if ($LASTEXITCODE) { throw 'Wheel installation failed' }
    uv --no-config --offline pip check --python $python
    if ($LASTEXITCODE) { throw 'Dependency check failed' }
    & $python -B -m quant_solution.research.math_trials
    & $python -B -m unittest discover -s tests -p test_math_trials.py
}
```

After setup, only the two Python commands per profile are needed.
For the standard library path with `PYTHONPATH` set as above, run
`.venv\Scripts\python.exe -B -S -m quant_solution.research.math_trials`.
Absent or unpinned optional packages are reported explicitly.
To inspect run-to-run differences, repeat the first profile's trial
in fresh processes and compare `engines.sympy-strict.pairs.indeterminate`.

Each child uses the project's offline audit hook and a 384 MiB process
memory cap. The parent gives the whole child 20 seconds. Internal
Math-Verify timers are disabled to avoid nested Windows processes.
Children receive no standard input, no credential environment and
a temporary working directory. The module accepts no expression or file
argument. Its responses are limited to 128 KiB. This boundary assumes
trusted local code and fixed synthetic examples. Do not adapt the worker
to parse arbitrary documents or model outputs without separate review.

The observed runs used Windows and CPython 3.13.1. In one run per profile,
the core took about 21 ms and the external workers took 1.65–1.76 seconds
each, including imports and diagnostics but excluding process startup.
Only Math-Verify ran the eight prose controls. A separate 1 ms parent
deadline terminated an actual core worker with no reported comparisons.
Other operating systems, user collections and formal proof were untested.

## Distribution and maintenance notes

- [Math-Verify 0.9.0](https://pypi.org/project/math-verify/0.9.0/) and
  [latex2sympy2-extended 1.11.0](https://pypi.org/project/latex2sympy2-extended/1.11.0/)
  were released on 10 January 2026. Math-Verify pins this exact converter.
  Its wheel carries [Apache 2.0](https://github.com/huggingface/Math-Verify/blob/main/LICENCE)
  plus MIT notices in the parser, grader and utilities. The converter's
  wheel carries the upstream MIT notice. Track the
  [extension repository](https://github.com/huggingface/latex2sympy2_extended)
  separately from the original project named in wheel metadata.
- The ANTLR Python runtime uses the BSD three-clause license. Review
  [4.11.0](https://github.com/antlr/antlr4/blob/4.11.0/LICENSE.txt) and
  [4.13.2](https://github.com/antlr/antlr4/blob/4.13.2/LICENSE.txt)
  separately. [SymPy's 1.14.0 LaTeX reader](https://github.com/sympy/sympy/blob/1.14.0/sympy/parsing/latex/_parse_latex_antlr.py)
  requires the 4.11 series. Pin the runtime and replay the controls
  after an upgrade.
- [SymPy 1.14.0](https://pypi.org/project/sympy/1.14.0/) and
  [mpmath 1.3.0](https://pypi.org/project/mpmath/1.3.0/) carry BSD
  notices. Preserve component notices, including SymPy's parser terms,
  in any distribution. No dependency sources, third-party evaluations,
  inference extras, model weights or provider calls are part of this trial.
  Library licenses do not confer rights to process or redistribute a source.
