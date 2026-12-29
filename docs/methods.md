# Explore, solve and build numerical methods

These local exercises demonstrate calculations, model checks and the consequences
of transcription errors. The examples are invented. The thresholds describe
classroom exercises and carry no investment recommendation.

The core needs Python 3.12 or later and the installed project. It does not
download prices, read a portfolio, call a model or use a network service.

## Discount an invented project

The initial outlay is 100 units. The project pays 60 units one period later
and another 60 at the end of the second period. The discount rate is 10% per
period. With an effective decimal rate, the calculation is
`-100 + 60 / 1.1 + 60 / 1.1²`, approximately 4.1322314 units.

```python
from quant_solution.applications.methods import Criteria, build, explore, solve

choices = explore("discounted cash flow", variables=("cashflows",))
assert choices[0].method == "npv"
assert choices[0].missing == ("rate",)

values = {"cashflows": [-100, 60, 60], "rate": 0.10}
answer = solve("DCF", values)
assert answer.status == "solved"
assert abs(answer.value - 4.1322314) < 1e-6
print(answer.candidates[0].assumptions)
print([(c.implementation, c.value) for c in answer.calculations])

guide = build("npv")
assert all(c.passed for c in guide.checks)
print(guide.method.expression, guide.method.debugging)
for recipe in guide.implementations:
    print(recipe.algorithm, recipe.pseudocode, recipe.complexity, recipe.call)
```

### Select a method

`explore` searches a local catalogue by method key, name, alias, literal
expression, objective, input name and descriptive terms. It never evaluates a
formula string. This is lexical matching, so check the objective and the
model assumptions before using a result.

```python
from quant_solution.applications.methods import Criteria, explore

criteria = Criteria(
    output="variance",
    constraints=("long only",),
    assumptions=("sample denominator",),
)
matches = explore(variables=("x", "y"), criteria=criteria)
assert matches[0].method == "portfolio_variance"
assert matches[0].missing == ("weight",)
print(matches[0].reasons)
```

A requested output must match the output name or unit. Every requested
assumption and constraint must match a descriptor. Matching uses case-folded
terms, ignores common filler words, and requires all remaining words in a
requested descriptor to occur together in one catalogue descriptor. This
filters descriptions and cannot establish whether actual data satisfy them.

| Selection signal | Points |
| --- | ---: |
| Exact case-insensitive method key, title or alias | 2,000 |
| Otherwise, exact expression with whitespace removed | 1,000 |
| Each distinct title or alias term in the query | 5 |
| Each additional term in the description or expression | 2 |
| Each supplied input name matched | 3 |

`Criteria(preferred=("duration", "convexity"))` breaks equal scores in
the given order. Remaining ties return `ambiguous`. A top match with missing
or unused inputs reports them without silently switching objectives or
dropping values. An unrelated query returns `no-match`.

### Interpret the calculation

`solve` checks every registered implementation against the proposed inputs.
It compares the smallest and largest outputs with `math.isclose` and runs
the declared validation cases. The default absolute and relative tolerances
are both `1e-8`. Use `Criteria(atol=..., rtol=...)` to declare a different
standard. Each tolerance must be between 0 and 1.

Built-in methods also require relative agreement within `1e-8` with no
absolute allowance on the requested calculation. A sign change or a lost
nonzero result can matter at tiny scales. Larger caller tolerances cannot
override this safety check. Declared example checks and user-defined methods
retain the selected tolerances.

| Status | Meaning |
| --- | --- |
| `solved` | At least two implementations agreed and declared examples passed. The comparison cannot establish that the model fits the question. |
| `unverified` | A value is available, but there is only one implementation or no declared validation case. |
| `disagreement` or `failed-validation` | The calculations disagreed or an example failed. The answer is withheld. Inspect the calculations and `build` report. |
| `outside-domain` | A method rejected the values or produced an unusable result. |
| `missing-inputs`, `unused-inputs`, `no-match`, `ambiguous` or `no-implementation` | No numerical answer is supplied. Inspect candidates and input names. |

`compute(method, values, implementation="direct")` runs one named calculation.
Use `implementation="reference"` for the second implementation. Invalid
text, unsupported shapes, unsafe magnitudes and non-finite numbers raise
`ValueError` at the input boundary. Supply finite Python integers or floats
of magnitude at most `1e12`. No Boolean values are accepted. Vectors are
lists or tuples with 1 to 256 entries. Outputs beyond `1e100` are refused.
Numerical cancellation is possible near zero. Keep full precision for checks
and round separately for display. A single implementation can lose information.
Use `solve` for the combined checks.

### Precision and refusal

Version 2 of the built-in calculations uses the **actual binary64 inputs**.
For example, the float `0.1` differs slightly from exactly one tenth. With
cash flows `[-100, 0, 121]` and this float rate, the tiny negative residual
is about −1.01 × 10⁻¹⁵. An exact decimal cash-flow decision requires a separate
decimal reference and an explicit materiality policy.

For the schedule `[1, -2, 1]`, the exact discounted value is
`(rate / (1 + rate)) ** 2`. At a rate of `1e-100` both earlier implementations
returned zero. The mixed-sign calculation now combines the binary inputs using
integer weights with a common denominator. The other calculation discounts
backwards with 480 significant decimal digits, or sums at 1,100 digits when
the rate is zero. Integer widths grow with the schedule length, which remains
capped at 256. A regression test compares 160 fixed-seed schedules against
independent rational sums.

```python
from quant_solution.applications.methods import solve

small = solve("npv", {"cashflows": [1, -2, 1], "rate": 1e-100})
assert small.status == "solved" and small.value == 1e-200
unresolved = solve("variance", {"returns": [1e-200, 2e-200]})
assert unresolved.status == "outside-domain" and unresolved.value is None
print([c.error for c in unresolved.calculations])
```

For this variance the mathematical result is about 5 × 10⁻⁴⁰¹, below the
binary64 range. Reference conversions check tiny outputs against the
unrounded quantity and refuse relative rounding errors above `1e-8`.
An exactly representable tiny quotient can still pass. Two agreeing
calculations do not rule out shared assumptions or upstream input errors.

## Method contracts

Use one currency and scale throughout an amount calculation. All rates use
decimal fractions. Input series must already have matching timestamps, a
consistent period and an appropriate sampling frequency. The package does
no data cleaning or annualization.

| Method key | Required inputs | Calculation and independent check |
| --- | --- | --- |
| `npv` | `cashflows`, `rate` | Period-by-period discounted sum starting at time zero. A backward decimal recurrence checks the result. |
| `bond_price` | `face`, `coupon`, `yield_rate`, `periods` | Present value of coupon payments plus redemption at par. A backward valuation checks the price. |
| `duration` | Same bond inputs | Modified duration in periods, equal to minus the first price derivative divided by price. |
| `convexity` | Same bond inputs | Second price derivative divided by price, in periods squared. The derivative checks differentiate the backward recurrence. |
| `mean`, `variance` | `returns` | Arithmetic mean and sample variance. An online rational update checks centered arithmetic. |
| `covariance` | `x`, `y` | Sample covariance of aligned observations. |
| `portfolio_variance` | `x`, `y`, `weight` | Sample variance of `weight * x + (1 - weight) * y`, checked by expanding the covariance matrix. |
| `min_variance_weight` | `x`, `y` | Weight in `x` minimizing two-asset sample variance. The unconstrained solution is clipped to [0, 1]. An effectively constant return spread has no stable unique solution. |
| `regression_slope`, `regression_intercept` | `x`, `y` | Ordinary least squares of `y` on `x` with an intercept. Independent rational joint moments check the fit. A constant predictor is rejected. |
| `value_at_risk` | `returns`, `confidence` | Left empirical quantile of losses, where loss is minus return. The result may be negative when all observations are gains. |
| `expected_shortfall` | Same loss inputs | Average of the worst tail mass, including a fractional boundary observation. A quantile-plus-mean-excess calculation checks it. |
| `call_price` | `spot`, `strike`, `rate`, `time`, `volatility` | European call without dividends. A normal-tail calculation is checked by integrating the discounted payoff with 4,096 Simpson panels. |
| `current_ratio` | `assets`, `liabilities` | Current balances from one reporting date. Divide nonnegative assets by positive liabilities, then compare with a decimal division. |

Additional boundaries apply to specific models.

- **Cash flows and bonds** use a fixed effective rate per period above −1
  and at most 10. The absolute log growth over the horizon cannot exceed
  200. Bond coupons are fractions of face per period between 0 and 10,
  face is positive, and 1 to 256 whole periods remain. Valuation is on a
  coupon date. There is no accrual, tax or default model.
- **Sample statistics** use n − 1 for variance and covariance. Supply at
  least two observations for either and for paired calculations. Weights are
  fractions from 0 to 1. A sample optimum is sensitive to the chosen window.
- **Empirical risk** uses confidence in [1e-12, 1 − 1e-12]. The printed decimal
  confidence determines the cutoff. With five equally weighted observations
  at 70% confidence, the worst 1.5 observations enter expected shortfall.
- **Options** use positive spot and strike of at least 1e-9, continuous annual
  rate of magnitude at most 2, time in years from 0 to 30, and annualized
  volatility from 0 to 3. Volatility times the square root of time cannot
  exceed 8. For equal spot and strike at zero rate, the direct formula uses
  the error function to retain tiny positive premiums. The integral uses
  `expm1` to preserve small payoff differences. It truncates normal tails.
  A positive-volatility price before expiry must be strictly positive.
  A truncated interval or an estimate below the normal binary64 range
  raises a resolution error. An expired or deterministic payoff may be zero.

### Add a method locally

Register only trusted Python functions. They run in the application's process
with its privileges. A function receives read-only numeric arguments and
returns one finite number. The registry copies case values, rejects duplicate
identifiers and limits each method to eight implementations and 32 examples.
A user-created registry is independent of the built-in defaults.

```python
from quant_solution.applications.methods import (
    Case, Implementation, Method, Parameter, Registry, build, compute, solve,
)

registry = Registry()
registry.register(Method(
    key="square_area", name="Square area", aliases=("tile area",),
    objective="Find the area of a square", expression="side^2",
    parameters=(Parameter("side", "length"),),
    output="area", unit="square units", assumptions=("Uniform length units",),
    constraints=("Square",), limitations=("No allowance for waste",),
    debugging="Confirm that the input is a side length.",
))

def area(values):
    side = values["side"]
    if side < 0:
        raise ValueError("Length must be nonnegative")
    return side * side

registry.register_implementation("square_area", Implementation(
    "direct", area, "Multiply", "Multiply side by itself", "O(1) time and space",
))
registry.register_case("square_area", Case(
    "grid", {"side": 4}, 16, "Count cells in four rows of four",
))

assert compute("square_area", {"side": 3}, registry=registry) == 9
assert build("square_area", registry=registry).checks[0].passed
assert solve("tile area", {"side": 3}, registry=registry).status == "unverified"
```

For a new collection that includes the built-ins, use `default_registry()`.
Register an independently derived second implementation and additional
edge cases before relying on comparisons. The API cannot tell whether two
registered functions share the same mistake. Keep the authorized inputs, code revision,
`Solution.input_digest`, `Build.digest`, implementation versions, declared
criteria and Python version with an experiment. The digests identify inputs
and displayed method reports. They do not fingerprint arbitrary Python code.


## QuantImpact error experiments

Start with an invented current ratio reported as 0.0015. The source labels
the asset balance in thousands. The reviewer has enough unit evidence
to propose a ratio of 1.5. Removing that label makes the original result
arithmetically consistent with the observed numbers.

```python
from dataclasses import replace
from quant_solution.applications.experiments import Observation, evaluate, prioritize

row = Observation(
    id="ledger-a", method="current_ratio",
    values={"assets": 0.15, "liabilities": 100},
    units={"assets": "thousands"}, reported=0.0015,
    threshold=1.0, materiality=0.01, exposure=100,
)
assert prioritize([row])[0].proposal == 1.5
assert prioritize([replace(row, units={})])[0].proposal is None
measured = evaluate([row], {"ledger-a": 1.5}, budget=1)
assert measured["prioritized"]["corrected"] == 1
```

The review API admits only the built-in methods. Supply a list or tuple of
1 to 128 observations with distinct stable identifiers, a method, observed
inputs, optional unit labels, a reported result or `None`, an exercise
threshold, positive materiality of at least 1e-12 and positive exposure.
Exposure defaults to one. Reported and independently adjudicated outputs
must be finite and have magnitude at most 1e20. An unsupported unit, missing
assumption or failed independent calculation requires review. The code
never guesses a missing rate or modifies a source.

### What the ranking can see

`prioritize` uses the transcribed fields and declared context. It accepts
`percent` and `basis points` for decimal and fractional parameters, and
`thousands` and `millions` for amounts. Unlabelled values use the method's
native units. Two agreeing implementations can propose a replacement for
a missing or inconsistent result. An erroneous input can still give an
internally consistent result. Every proposal needs separate review.

The score is a fixed heuristic for ordering reviews. For a row that cannot be
recomputed the score is 4. For a recomputable row, add the following terms.

| Observable signal | Points |
| --- | ---: |
| Explicit unit conversion | 1 |
| Absent result | 4 |
| Otherwise, discrepancy crossing the threshold, reaching materiality or outside the comparison tolerance | 2 + min(6, log(1 + absolute discrepancy / materiality)) |
| Recomputed value crosses the threshold | 2 |
| Stress range crosses the threshold | 1 |
| Sensitivity contribution | sensitivity / (sensitivity + materiality) |

Scores sort from high to low, then by identifier. Arithmetic comparison uses
absolute and relative tolerance 1e-8. A threshold reversal or a discrepancy
at least as large as the declared materiality triggers review even inside this
tolerance. Declared unit changes use an exact fraction of the input's shortest
round-tripping decimal spelling before conversion back to binary64. This
keeps 57 percent on the same quantile boundary as 0.57. A nonzero value that
would round to zero during conversion is withheld. Recomputed and reported values are
on the same side when both meet or exceed the threshold or both fall below it.

Each stress trial moves one input by ±1%, or one whole period for an integer.
A vector moves as a single column. Unchanged and inadmissible shocks are
skipped. `sensitivity` is the largest absolute output change and
`critical_input` identifies the corresponding input. `amplification` is the
maximum absolute change divided by the larger of absolute baseline output
and materiality, then divided by the fractional shock. A row without usable
shocks has no sensitivity estimate. These deterministic local responses do
not quantify joint uncertainty.

### Score a frozen queue

`evaluate` first freezes the review queue and proposals. Only then does it
read a separate mapping of independently adjudicated output values.
References must exactly cover the observed IDs. The output is labelled
`caller-supplied`. Keep real observations and adjudications separate from
generated exercises. No real extraction error rate has been measured here.

- Absolute discrepancy is the magnitude of reported minus reference.
  Relative discrepancy divides by the absolute reference. A zero denominator
  yields `None`. Signed propagation multiplies the discrepancy by exposure.
  The study never sums amounts across different units.
- A material error meets or exceeds the declared absolute tolerance for that
  row. A decision reversal crosses the exercise threshold. Missing results
  are reported separately and have no discrepancy, rank or reversal.
- Rank change is reported rank minus reference rank within the same method,
  with largest values first. Strict pair-order reversals count as inversions.
  Near ties use 1e-10 relative and 1e-12 absolute tolerance.
- One review costs one budget unit. Prefix precision counts material errors
  per review and recall counts the fraction of all material errors reviewed.
  A corrected proposal moves a material or missing result inside materiality.
  `missing_restored` separates restored omissions. `worsened` counts proposals
  that increase an available absolute discrepancy by more than 1e-12.
- The shuffled comparison uses the same proposals and a seeded permutation
  of sorted IDs. Expected random material findings equal budget × material
  count / total count. The lift divides prioritized findings by this
  expectation. Zero denominators yield `None`. The budget curve also reports
  the expected number of corrections under uniform random selection.

### Reproduce the synthetic study

```python
import json
from quant_solution.applications.experiments import benchmark, simulate_call, synthetic

rows, reference_values, error_labels = synthetic(seed=1729)
report = benchmark(seed=1729, budget=6)
print(report["prioritized"], report["shuffled"])
print(report["budget_curve"], report["without_unit_evidence"])
print(report["by_injection"])
assert len(rows) == len(reference_values) == len(error_labels) == report["count"]
assert json.dumps(report, allow_nan=False)

simulation = simulate_call(
    {"spot": 100, "strike": 100, "time": 1, "rate": 0.03, "volatility": 0.2},
    seed=1729, pairs=2048,
)
print(simulation["estimate"], simulation["standard_error"])
```

The generator makes four independent cases per method, including one clean
control. It checks the original inputs before introducing sign, decimal,
missing exponent, unit, percentage, period, missing assumption, variable
swap, table and formula errors. Some cases combine multiple errors, so labels
overlap. Numeric inputs, declared thresholds and exposure are invented.
Reference answers use the second calculation on the original inputs.
`synthetic` returns observations, references and injection tags separately.
Only the observations reach the ranker. `benchmark` attaches error labels
after evaluation. It also repeats the ranking after removing explicit unit
annotations while keeping the reports and references fixed.

The default synthetic run with seed 1729 produced 45 perturbed and 15 clean
cases. Of 51 numeric reports, 35 had material errors and 17 reversed the
threshold outcome. Nine had no reported output. Twenty-two positions changed
and 17 of 72 comparable pairs reversed order.

| Review budget | Prioritized corrections | Shuffled corrections | Expected random corrections | Proposals that worsened the error in priority order |
| ---: | ---: | ---: | ---: | ---: |
| 6 | 6 | 2 | 1.6 | 0 |
| 15 | 14 | 3 | 4 | 1 |
| 30 | 16 | 8 | 8 | 1 |
| 60 | 16 | 16 | 16 | 1 |

The first six proposals all used explicit unit evidence. They reached only
6 of 35 material errors. Removing unit evidence led to five correct proposals
and one worse outcome in the first six reviews. Across the full queue,
13 proposals fixed material numeric errors and three restored missing
outputs. In one case a wrong decimal and a missing exponent occurred
together. Recomputing the formula at the misread rate increased the NPV
discrepancy from about 37.75 to 64.43 units. The fixed distribution and
review heuristic are designed for teaching. Measure new inputs separately
before drawing conclusions about other workflows.

The Monte Carlo example samples a standard normal and its negative for each
independent pair. It measures uncertainty from the pair averages. With
2,048 pairs the estimate was approximately 9.4222, the standard error was
0.1578 and the independent payoff integral gave 9.4134. The reported 95%
interval uses a normal approximation. It need not cover the target on every
run. Seeds range from 0 to 2³² − 1 and the pair count from 2 to 20,000.
Retain the seed, Python and package versions, fixture and label digests,
and declared budget. Floating-point tails can vary across platforms.

### Local verification

Run the focused tests from an installed checkout with no network access.

```sh
python -m unittest discover -s tests -p test_methods.py
python -m unittest discover -s tests -p test_experiments.py
```

The methods suite checks exact rational discounting, independent bond price
differences, a constrained portfolio grid, the standard-library statistics
module and an optional NumPy covariance calculation. The experiment suite
checks that changing hidden references cannot alter the ranking or proposed
values, that controls remain visible, and that harmful proposals remain in
the report.
