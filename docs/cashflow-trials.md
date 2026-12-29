# Dated cash-flow comparisons

The [trial](../src/quant_solution/research/cashflow_trials.py) compares
17 original synthetic USD schedules. It uses actual elapsed days, a fixed
365-day denominator and an annual effective rate expressed as a decimal.
All runs are local. No market data, accounts, network calls or project
dependencies are needed for the standard-library checks.

**Keep amounts in cents and review root multiplicity before invoking a
solver.** Polars preserved all 17 validated schedules. Both dated libraries
passed 10 eligible rate checks and lost a small discount adjustment in one
stress case. Keep these libraries optional. A scalar solver result alone
cannot establish that a cash-flow schedule has a unique rate.

## Inspect a schedule

`Schedule` accepts a tuple of 2–16 strictly increasing ISO calendar dates,
each with a signed amount string and the literal currency `USD`. Supply two
decimal places, at most twelve digits before the point, no leading zeros,
no plus sign and no negative zero. The maximum span is 1,095 days. Duplicate
dates require a prior decision about aggregation. The trial rejects them to
prevent a date-keyed mapping from overwriting a payment.

```python
from decimal import Decimal
from quant_solution.research.cashflow_trials import Schedule, present_value, review_roots

flows = Schedule((
    ("2027-03-01", "-100.00", "USD"),
    ("2028-03-01", "110.00", "USD"),
))
print(flows.offsets)                      # (0, 366)
print(present_value(flows, Decimal("0.05")))  # about 4.747902 USD
print(review_roots(flows))                # unique, near 0.09971358593414124
```

`present_value` discounts to the first row's date even if its amount is
zero. The computation uses a 72-digit decimal context. Input cents are
exact, while general fractional powers are numerical approximations.
`periodic_cashflows` projects into the application's binary64 USD vector
only for elapsed offsets divisible by 365. It inserts skipped periods as
zeros and returns `None` for irregular dates. The leap anniversary above
would have been mispriced as a 10% annual return under a one-period shortcut.

## Which roots can be reported

[ACT/365F XNPV](https://anexen.github.io/pyxirr/functions.html) discounts
each amount by `(1 + r) ** (-elapsed_days / 365)`. For the root check, factor
out any common initial discount. Let `g` be the greatest common divisor of
365 and the remaining nonzero payment offsets. Using
`x = (1 + r) ** (-g / 365)` gives a polynomial in positive `x` with integer
cent coefficients and integer exponents. [Descartes' sign
rule](https://mathworld.wolfram.com/DescartesSignRule.html) bounds its
positive root count, including multiplicities.

The reference uses up to 88 rational bisections with exact integer signs.
It inverts each bracket using the integer power `365 / g` and rounds the
annual rate interval outward to 20 decimal places. The rate window is
−0.95 through 10. The search in `x` covers the corresponding positive range.
Only a single sign change and a complete in-window enclosure qualify a
schedule for the external scalar solvers. Other outcomes retain their
diagnostics and omit the scalar rate.

| Synthetic control | Reference finding |
| --- | --- |
| Annual −100, +230, −132 | Two distinct roots at 10% and 20% |
| Days 0, 182, 366, 548 with −100, +110, +90, −99 | Two roots near −9.9741% and +21.0634%. The polynomial factors as `(-100 + 110 x^182)(1 − 0.9 x^366)` |
| Annual −100, +220, −121 | Repeated 10% root at the exact quadratic vertex, with no sign crossing |
| Annual −100, +100, −100 | Negative discriminant, no real root |
| One sign only | No positive discount-factor root |
| All amounts zero | Every admissible rate gives zero, hence indeterminate |
| Three sign changes | Unresolved by this bounded routine |

For two sign changes outside the quadratic case, the search tries to
separate two crossings at zero annual return. If that split fails, the
answer is unresolved. The same applies to higher sign counts, overlapping
enclosures or an interval extending beyond the supported rate window.
This method can leave valid roots unresolved. It does not select a
preferred return or infer absence from a failed search.

## Measured results

| Operation | Passed | Withheld | Interpretation |
| --- | ---: | ---: | --- |
| Polars date, Decimal(18,2) and currency round trip | 17/17 | 0 | Exact amount text, cents, dates and order survived |
| Core direct and reference NPV, each | 9/10 | 7 | Both matched all 10 rational targets for the binary64 inputs they actually received |
| PyXIRR and xirr XNPV from USD, each | 15/17 | 0 | Missed the one-cent residual and tiny-rate controls |
| PyXIRR and xirr XNPV from cents, each | 16/17 | 0 | Missed the tiny-rate control |
| PyXIRR and xirr XIRR, each in both units | 10/10 | 7 | All four runs met the rate and residual criteria |
| SciPy bracketed rate on a compensated cents objective | 10/10 | 7 | Largest absolute USD residual was about 4.1 × 10⁻¹³ |

The NPV comparison accepts the larger of 1e−8 USD and 1e−12 relative error.
A candidate rate must be within 1e−8 of the interval and leave at most
0.005 USD absolute residual under the separate decimal valuation. Across
the two dated libraries the largest distance was about 5.1 × 10⁻¹³ and
the largest absolute residual was below 0.000011 USD. These are regression
controls for this fixture. They do not establish accuracy on arbitrary
portfolios or operating limits for other systems.

- **Precision at import.** Polars strict decimal casting changed `1.234`
  and `-1.239` to `1.23` and `-1.24`. Validate the original strings first.
- **Precision at conversion.** At zero rate, −999999999999.99 and
  +999999999999.98 total exactly −0.01 USD. The binary64 USD inputs
  instead sum to −0.010009765625. Both dated libraries recovered −0.01
  when given cents. All trial cents are below 2⁵³ in magnitude.
- **Precision during discounting.** At `1e-16`, opposite annual payments
  of 990 billion USD have an NPV near −0.000099 USD. Both dated libraries
  returned zero in both units. The [core](methods.md) retained the
  adjustment. The independent SciPy path uses `log1p`, `expm1` and
  `fsum` with [Brent's bracketed solver](https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.brentq.html).

## Reproduce

Run from the project root. The default commands need only Python and the
source tree. The optional test skips when the exact six pins are absent.

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
python -B -S -m quant_solution.research.cashflow_trials
python -B -S -m unittest discover -s tests -p test_cashflow_trials.py
```

For a separate, fresh optional environment, only the installation step
needs access to the package index. These commands target Windows x64
CPython 3.13 with an existing local interpreter and `uv`.

```powershell
$dir = Join-Path (Get-Location) '.local\cashflow-trials'
$env:TEMP = $env:TMP = $env:TMPDIR = Join-Path $dir 'temp'
New-Item -ItemType Directory -Force $env:TEMP | Out-Null
$env:UV_CACHE_DIR = Join-Path $dir 'cache'
$env:UV_PYTHON_DOWNLOADS = 'never'
$env:PYTHONPATH = (Resolve-Path src).Path
uv --no-config venv --python 3.13 "$dir\env"
$py = Join-Path $dir 'env\Scripts\python.exe'
$pins = 'polars==2.2.0','polars-runtime-32==2.2.0','pyxirr==0.10.8','xirr==0.1.9','numpy==2.6.0','scipy==1.18.1'
uv --no-config pip install --only-binary :all: --python $py --index-url https://pypi.org/simple @pins
uv --no-config --offline pip check --python $py
& $py -B -m quant_solution.research.cashflow_trials --compare
& $py -B -m unittest discover -s tests -p test_cashflow_trials.py
```

The measured CPython 3.13.1 run reused the installed NumPy and SciPy from
the [numerical trial](numerical-trials.md) via a read-only import path.
Four additional Windows wheels totaled 52,798,559 compressed bytes. In this
split setup `uv pip check` reported SciPy absent from the local environment.
The isolated interpreter verified its version and executed both consumers.
The clean six-pin recipe above installs the dependencies together and will
require additional storage.

The optional run launches a single isolated Python worker with numerical
thread limits of one, a 30-second timeout and a 640 MiB process cap. A
Python audit hook blocks ordinary socket and process-launch calls. Native
extensions still require trusted wheels. An observed worker took 1.32 s
including imports. A separate capped run of the same comparisons peaked at
92.64 MiB Windows working set. Costs vary by platform and cache state.
The JSON gives the input fingerprint, reference enclosures, per-case
errors and withheld reasons. A worker status of `ok` means execution
succeeded. Inspect `summary` for mathematical disagreements.

## Dependency review

- [Polars 2.2.0](https://pypi.org/project/polars/2.2.0/) and its
  [32-bit-index runtime](https://pypi.org/project/polars-runtime-32/2.2.0/)
  use MIT licensing. The native runtime accounts for most of the new
  download. Consider it for batch interchange after schema validation.
- [PyXIRR 0.10.8](https://pypi.org/project/pyxirr/0.10.8/) uses the
  Unlicense. Its native wheel needed no extra packages here. Pass
  `DayCount.ACT_365F` explicitly and guard against multiple roots before
  calling the solver.
- [xirr 0.1.9](https://pypi.org/project/xirr/0.1.9/) uses MIT licensing
  and requires SciPy. The [project](https://github.com/tarioch/xirr)
  provides a second date-keyed implementation. Reject duplicate dates
  before building that mapping. Agreement with SciPy has a shared
  dependency.
- [SciPy 1.18.1](https://pypi.org/project/scipy/1.18.1/) and
  [NumPy 2.6.0](https://pypi.org/project/numpy/2.6.0/) have BSD-licensed
  cores and additional bundled notices. Preserve each distribution's
  license files and native-library notices if redistributing wheels.

The trial imports locally installed packages and distributes no wheels,
vendor source or external data. Review version, license, numeric behavior
and resource limits again before changing any pin.
