# Reviewing a mathematical reading

Start with two proposed readings of an expression. Preserve the original document
location, its exact text and any OCR warnings alongside the comparison. Enter
multiplication explicitly. A reviewer must decide whether a missing operator,
decimal point or exponent is a transcription error.

```python
from dataclasses import asdict
import json
from quant_solution.verification.math import compare, parse

source = parse(r"\frac{x}{0.5}")
print(source.normalized)  # (x/0.5)
check = compare(source.raw, "2*x", assumptions={"x": "real"}, units={"x": "USD"})
print(check.status, len(check.samples))  # numerical 11

root = compare("sqrt(x^2)", "x", assumptions={"x": "real"})
print(root.counterexample)  # x = -1 gives 1 on the left and -1 on the right
record = json.dumps(asdict(root), allow_nan=False)
```

The record contains the readings, declared assumptions, optional units, domain
requirements, deterministic inputs, results and any symbolic engine evidence.
Keep the record local if the readings are private. These functions do no network
I/O and maintain no persistent collection. The reviewer controls any export.

## Interpreting results

| Status | Evidence |
| --- | --- |
| `parsed` | The grammar accepted the reading. The tree, normalization and transformations are available for inspection. |
| `consistent` | Both sides reconstruct to the same scalar expression, or exact rational constants agree. |
| `numerical` | The deterministic inputs agreed. A different input could refute the identity. |
| `symbolic` | The optional engine obtained equal canonical forms or reduced the difference to zero. Domain and sample checks passed first. |
| `contradiction` | At least one evaluated input disagrees, or declared dimensions conflict. Inspect the witness and its rational or decimal basis. A unit conflict has no numeric witness. |
| `unresolved` | A required declaration is missing or invalid, a sampled input is undefined, or a bound prevents exact analysis. |
| `review` | Inspect the reasons for ambiguous syntax, unestablished conditions, numerical instability, resource limits or an inconclusive or unavailable requested engine. |

`parse` raises `FormulaError` on unsupported input. `compare` records a review
result for that case. The normalized form is for inspection. Internal operations
such as `growth` and `slope` make conventions visible and need not be valid input.
A passing check cannot establish OCR fidelity, textbook correctness, suitability
of the assumptions or accuracy of measured input data.

## Accepted notation

| Topic | Explicit subset |
| --- | --- |
| Arithmetic | Decimal literals, scientific notation, literal percentages, parentheses, unary signs, `+ - * /`, bounded integer powers `^` or `**`. Exponentiation binds before unary minus. `-2^2` means `-(2^2)`. |
| Reconstructed notation | Unicode minus, ×, ÷, ·, superscript integers, π and √ with a group. Limited TeX includes `\frac{a}{b}`, `\sqrt{x}`, `x^{2}`, `\cdot` and `\times`. The reader never invokes TeX. |
| Real functions | `abs`, principal `sqrt`, natural `log` or `ln`, `exp`, and `pi`. Zero to a nonpositive power is undefined here. |
| Calculus | `diff(x^3-2*x,x)` and `integral(x^2,x,0,1)` accept one-variable polynomials of degree at most 16 with rational coefficients and division by nonzero literals. Use positive integer powers in the polynomial. Integration binds its own dimensionless variable and requires literal bounds. |
| Probability | `prob(p)` checks the interval [0,1]. `binom(n,k,p)` returns the mass at k successes in n independent trials with common success probability p. |
| Statistics | `mean`, population variance `var`, population standard deviation `sd`, and sample variance `svar` use equal weights and at most 12 observations. Sample variance requires at least two. |
| Finance | `bps(25)` is 0.0025. `fv(c,r,n)` multiplies cash by `(1+r)^n`. `pv(c,r,n)` divides by that factor. The constant per-period rate must exceed −1. Use `5%` or `0.05` for a five percent rate. |
| Linear systems | `det2(a,b,c,d)` uses row-major order. `solve2x(a,b,c,d,e,f)` and `solve2y(...)` solve `a*x+b*y=e` and `c*x+d*y=f` by Cramer's rule. A singular system is unresolved. |

Period and trial counts are literal integers from 0 to 16. Names are
case-sensitive ASCII identifiers starting with a letter, or single Greek
letters. Use ordinary spaces. Unsupported notation includes implicit
multiplication, chained powers, equations as one input string, general LaTeX,
complex arithmetic and arbitrary function calls.

## Domains and dimensions

Declare every free variable exactly once. The supported domain names are
`real`, `integer`, `nonzero`, `positive`, `negative`, `nonnegative` and
`probability`. All are real. For example, `x/x` versus `1` is unresolved on
`real` because the input zero is undefined. On `nonzero` the samples agree.
A conservative sign check also looks for poles outside the sample set.
The unestablished condition `(x-13) != 0` sends `(x-13)/(x-13)` versus `1`
on `real` for review before cancellation.

Omitting `units` treats all inputs as dimensionless. When supplying it, cover
every free variable, using `1` for a dimensionless quantity. Labels such as
`USD`, `year` and `USD/year` are formal, case-sensitive dimensions. Products,
quotients and signed one-digit nonzero powers are supported. Literals are
dimensionless. A square root requires even unit exponents. The checker performs
no currency, scale or calendar conversions. Two matching dimensions alone
cannot establish that two rates use the same period.

## Evidence and limits

The core uses exact fractions through rational operations and perfect square
roots. For other operations it repeats the calculation at 34 and 68 decimal
digits and applies relative tolerance `1e-24` with no absolute floor. Severe
decimal cancellation at a relative scale of `1e-18` or smaller triggers review.
These safeguards do not supply certified error intervals or a condition number.
Inputs are treated as given, without a model for measurement uncertainty.

Each side has a 512-character, 128-token budget, parser depth 20, and at most
384 expanded nodes of depth at most 48. Up to eight free names and 30 input
points are supported across both sides. Mantissas allow 24 digits and decimal
exponents from −30 to 30. Integer powers have magnitude at most 16, with nested
power product at most 32. Rational numerators and denominators are bounded at
1,024 bits. The exponential argument has magnitude at most 100. These limits
also apply when a function expands into several operations.

The deterministic probability probes are 0, 1, 1/2 and 1/3. The polynomial
`x*(x-1)*(2*x-1)*(3*x-1)` vanishes at all four while differing from zero at
1/4. The core reports numerical agreement with zero. Requesting the optional
symbolic check sends this example for review.

## Optional cross-check

Install the locked `math` extra with `uv sync --locked --extra math` if desired.
Installation may download packages. Comparisons stay offline.

```python
from quant_solution.verification.math import compare

result = compare("(x+1)^2", "x^2+2*x+1", assumptions={"x": "real"}, symbolic=True)
print(result.status, result.symbolic)
```

The worker reparses bounded notation and constructs SymPy objects directly
from validated operations, integer pairs and declared symbols. It independently
uses raw moments for variance, matrix inversion for the small linear solve,
and polynomial differentiation or integration for calculus. The worker has
a six-second deadline and 384 MiB process memory limit. Resource limits do
not provide a security sandbox. An unavailable worker leaves core evidence
in the result. Symbolic matching is a cross-check and supplies no formal proof
certificate.

The optional distribution uses [SymPy 1.14.0](https://github.com/sympy/sympy/tree/1.14.0)
with [mpmath 1.3.0](https://github.com/mpmath/mpmath/tree/1.3.0) as a locked
transitive dependency. Both distributions include BSD three-clause notices.
No dependency source, OCR corpus or third-party mathematical dataset is
bundled in this module. All test examples are synthetic.

## Reproducing the checks

Run `python -B -m unittest discover -s tests -p test_math.py` in the chosen
environment. Two tests skip when SymPy is absent. Independent checks use
pairwise distances for variance, repeated cash rollforward, known solution
vectors, probability normalization and polynomial power rules.

The following microbenchmark uses ten fixed comparisons in one process.
Five repetitions of 100 batches gave a median of about 3.2 ms per batch in one
Windows Python 3.13.1 development run. This excludes process startup, extraction
and the optional symbolic worker. It measures this small workload only.

```python
from statistics import median
from timeit import repeat
from quant_solution.verification.math import compare
cases = [
    ("x/0.5", "2*x", {"x": "real"}),
    ("sqrt(x^2)", "x", {"x": "real"}),
    ("diff(x^4-3*x,x)", "4*x^3-3", {"x": "real"}),
    ("integral(3*x^2,x,0,2)", "8", {}),
    ("exp(log(x))", "x", {"x": "positive"}),
    ("pv(105,5%,1)", "100", {}),
    ("var(1,2,3)", "2/3", {}),
    ("binom(4,2,.5)", "3/8", {}),
    ("solve2x(1,2,2,4,1,2)", "1", {}),
    ("exp(1e-30)-1", "0", {}),
]

def batch():
    return [compare(a,b,assumptions=d).status for a,b,d in cases]

print(batch())
print("median milliseconds per batch", 10*median(repeat(batch, number=100, repeat=5)))
```
