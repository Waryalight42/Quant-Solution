# Independent numerical comparisons

The results below record an earlier comparison. The [current methods](methods.md)
also use an integer denominator and an independent high-precision recurrence
for mixed signs. The earlier first-order discount adjustment missed cancellation
at very small rates. Keep historical timings separate from the newer methods.

The [trial](../src/quant_solution/research/numerical_trials.py) exercises
all 15 [local methods](methods.md) on 50 original synthetic cases, then
checks a separate review queue and a paired simulation. The standard
library supplies the reference values. A separate optional process calls
seven installed libraries on the applicable cases. No provider account,
external dataset, user portfolio or network request is required to run it.

**Keep the existing two-calculation check.** On this fixture the direct
and reference implementations each passed 50/50 after the discounting
correction. A library can agree on ordinary inputs and lose the entire
residual when large, opposite-signed payments nearly cancel.

## Results

The comparison uses the larger of an absolute tolerance of 1e−10 in the
output unit and a relative tolerance of 1e−8. The JSON reports absolute
and relative errors and flags cases passing solely on absolute tolerance.
The application retains its own decision rules. The data below are from
one Windows x64 CPython 3.13.1 setup. Each row covers different operations,
so the counts do not rank the packages.

| Implementation | Within tolerance | What was compared |
| --- | ---: | --- |
| Application direct | 50/50 | All methods |
| Application reference | 50/50 | All methods |
| [NumPy 2.6.0](https://pypi.org/project/numpy/2.6.0/) | 24/24 | Sample moments, least squares, portfolio variance, empirical losses |
| [pandas 3.1.2](https://pypi.org/project/pandas/3.1.2/) | 8/8 | Mean, sample variance and covariance |
| [NumPy Financial 1.1.0](https://pypi.org/project/numpy-financial/1.1.0/) | 7/9 | Periodic NPV and coupon-bond PV |
| [QuantLib 1.44.1](https://pypi.org/project/QuantLib/1.44.1/) | 20/22 | Dated cash flows, modified duration, convexity, European calls |
| [SciPy 1.18.1](https://pypi.org/project/scipy/1.18.1/) | 8/9 | Bounded minimization, regression and adaptive integration |
| [statsmodels 0.15.0](https://pypi.org/project/statsmodels/0.15.0/) | 4/4 | OLS slope and intercept |
| [FinanceToolkit 2.4.6](https://pypi.org/project/financetoolkit/2.4.6/) | 15/15 | Current ratios, coupon prices, modified duration and calls |

FinanceToolkit also matched 14/14 separate checks under its own definitions.
The alternatives are excluded from the directly comparable table.

### Investigated differences

- **Discounting.** At zero yield, payments of 1e12, 0.00001 and −1e12
  leave 0.00001. At a rate of 1e−16, −1e12 today and 1e12 next period
  leave approximately −0.0001. QuantLib and NumPy Financial returned zero
  for both. The application's previous direct calculation also returned
  zero in the second case, where adding the rate to one loses it. The
  independent decimal calculation disagreed so `solve` withheld the answer.
  Computing the small adjustment using `log1p` and `expm1` and summing
  it together with the original payments preserved both residuals.
- **Variance.** The offset stress case places four values near 1e11, one
  binary64 step apart. This is a precision test outside ordinary return
  scales. Both NumPy and pandas obtained 4.65661e−10 against 3.88051e−10.
  The 20% relative discrepancy passes the absolute tolerance. Subtracting
  the first value before computing NumPy variance recovered the target.
  Set tolerances by output scale when evaluating tiny risks.
- **Portfolio weight.** [SciPy's bounded optimizer](https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.minimize_scalar.html)
  returned 0.1733827746126 versus 0.1733827720406. The difference of
  2.57e−9 exceeded the position tolerance even though both weights gave
  the same variance at working precision. A bracketed root of the first
  derivative recovered the target. Both endpoints were also evaluated.
- **Rank and dates.** A rank-one, two-column OLS design still returned
  finite parameters with a warning. Require full column rank before
  interpreting a unique fit. A zero liability produced a nonfinite
  [current ratio](https://github.com/JerBouma/FinanceToolkit/blob/v2.4.6/financetoolkit/ratios/liquidity_model.py).
  Balances dated one day apart gave two missing results through pandas
  alignment. Require a common date, scale, currency and positive liabilities.

### Definitions and references

- Each cash flow is in one abstract currency. Rates are effective per
  period. The first [NPV payment](https://github.com/numpy/numpy-financial/blob/v1.1.0/numpy_financial/_financial.py)
  occurs today. Bond coupons occur at each year end relative to the
  valuation date, with par redemption at maturity. The
  [QuantLib leg](https://github.com/lballabio/QuantLib/blob/v1.44/ql/cashflows/cashflows.hpp)
  starts on 15 January 2027, then uses unadjusted 15 January anniversaries,
  30/360 Bond Basis, annual compounding and explicit settlement. These dates
  make each step exactly one year. No accrued interest or default.
  Repricing rational cash flows at symmetric yield bumps of 1e−14
  independently approximates modified duration and convexity in years
  and years squared. [FinanceToolkit's effective convexity](https://github.com/JerBouma/FinanceToolkit/blob/v2.4.6/financetoolkit/fixedincome/bonds/bond_model.py)
  uses a one-basis-point bump. All four agreed with rational repricing at
  that bump. The largest gap to the analytical derivative was 1.44e−5.
- Sample moments divide by n−1. The reference computes exact pairwise
  differences from the supplied binary64 values. The two-asset weight
  lies in [0, 1]. Regression predicts y from x with an
  [explicit intercept](https://www.statsmodels.org/stable/generated/statsmodels.regression.linear_model.OLS.html).
- Loss equals minus return. The core uses the empirical left quantile
  and fractional tail mass. NumPy uses [the inverted empirical CDF](https://numpy.org/doc/stable/reference/generated/numpy.quantile.html)
  and mean excess. FinanceToolkit takes the
  [linear return quantile](https://github.com/JerBouma/FinanceToolkit/blob/v2.4.6/financetoolkit/risk/value_at_risk/var_model.py)
  at one minus confidence, then averages
  [all observations at or below that cutoff](https://github.com/JerBouma/FinanceToolkit/blob/v2.4.6/financetoolkit/risk/value_at_risk/cvar_model.py).
  We reverse the signs for comparison. For returns −10%, −4%, 3%, 6% and
  8% at 70% confidence, the empirical pair is 4% and 8%. The interpolated
  pair is 2.6% and 7%. All ten alternative values matched separate
  rational interpolation and inclusive-tail calculations, including ties
  and a gain-only sample.
- Calls are European with zero dividends, continuous annual rates, time
  in years and annual volatility. An 80-digit Decimal series integrates
  the normal density for small fixed arguments. Comparisons use
  [QuantLib's forward Black formula](https://github.com/lballabio/QuantLib/blob/v1.44/ql/pricingengines/blackformula.hpp),
  [FinanceToolkit's Black–Scholes model](https://github.com/JerBouma/FinanceToolkit/blob/v2.4.6/financetoolkit/options/pricing/black_scholes_model.py)
  and [SciPy quadrature](https://docs.scipy.org/doc/scipy/reference/generated/scipy.integrate.quad.html)
  over the positive-payoff interval through 14 standard deviations.
  Expiry and zero-volatility cases use deterministic values and are
  excluded from the quadrature count. No claim of certified error bounds.

### Review and simulation checks

The review exercise has seven rows. Five material discrepancies reversed
a threshold, one result was absent and one was correct. At full budget,
the algorithm proposed all five corrections and the missing result and
left the control alone. These are invented inputs and adjudications.

The initial 57 percent conversion overshot the decimal boundary and
selected 0.58 from 100 ordered losses. Applying the unit ratio to the
stated decimal before rounding gives 0.57 for both 57% and 5,700 basis
points. With positive returns of 1% through 100%, the same cutoff gives
a loss of −0.44. The near-threshold ratio 0.999999999 versus 1 now
triggers review even within the general floating tolerance.

The simulation uses seed 1907, 4,096 antithetic pairs and 8,192 draws.
The reference call value was 14.22358789. The simulation estimate was
14.37643273 with standard error 0.17483512. A NumPy terminal-price
calculation replayed the same uniform stream and reproduced both
estimates to 11 decimal places. Pair averages are the sampling units.
Replay checks arithmetic and leaves the random stream shared.

## Reproduction

From a source checkout, run the standard-library path first. The
following PowerShell example uses an existing local Python interpreter.

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
.venv\Scripts\python.exe -B -S -m quant_solution.research.numerical_trials
.venv\Scripts\python.exe -B -S -m unittest discover -s tests -p test_numerical_trials.py
```

For the optional comparisons use a dedicated CPython 3.13 environment.
The setup below downloads pinned wheels from PyPI. The two final Python
commands work offline after setup. The report identifies missing or
unpinned direct dependencies. No package is added to the main lockfile.

```powershell
$base = Join-Path (Get-Location) '.local\numerical-trials'
$env:TEMP = $env:TMP = $env:TMPDIR = Join-Path $base 'temp'
$env:UV_CACHE_DIR = Join-Path $base 'cache'
$env:UV_PYTHON_DOWNLOADS = 'never'
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
$env:OMP_NUM_THREADS = $env:MKL_NUM_THREADS = $env:OPENBLAS_NUM_THREADS = '1'
New-Item -ItemType Directory -Force -Path $env:TEMP | Out-Null
$folder = Join-Path $base 'env'
$python = Join-Path $folder 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    uv --no-config venv --python .venv\Scripts\python.exe $folder
    if ($LASTEXITCODE) { throw 'Environment creation failed' }
}
$pins = @'
beautifulsoup4==4.15.0
certifi==2026.11.20
cffi==2.1.1
charset-normalizer==3.5.3
curl-cffi==0.18.0
et-xmlfile==2.0.0
financetoolkit==2.4.6
formulaic==1.2.2
idna==3.22
interface-meta==2.0.1
lxml==6.2.1
narwhals==2.31.0
numpy-financial==1.1.0
numpy==2.6.0
openpyxl==3.1.5
packaging==26.4
pandas==3.1.2
patsy==1.0.3
peewee==4.5.5
platformdirs==4.16.0
protobuf==7.37.1
pycparser==3.12
python-calamine==0.12.0
python-dateutil==4.0.0
pytz==2026.6
pyyaml==6.0.5
quantlib==1.44.1
requests==2.34.2
scipy==1.18.1
soupsieve==4.1.6
statsmodels==0.15.0
typing-extensions==4.16.0
tzdata==2026.6
urllib3==2.8.1
websockets==17.4
wrapt==2.5.2
xlrd==2.0.2
yfinance==1.9.0
'@
$file = Join-Path $env:TEMP 'pins.txt'
$pins | Set-Content -Encoding ascii -LiteralPath $file
uv --no-config pip install --python $python --only-binary :all: --index-url https://pypi.org/simple -r $file
if ($LASTEXITCODE) { throw 'Wheel installation failed' }
uv --no-config --offline pip check --python $python
if ($LASTEXITCODE) { throw 'Dependency check failed' }
& $python -B -m quant_solution.research.numerical_trials --compare
& $python -B -m unittest discover -s tests -p test_numerical_trials.py
```

### Cost and adoption

The 38 selected distributions account for at most 103,203,663 bytes of
wheel payloads, summing the largest compatible artifact per package in
the offline uv resolution. This excludes metadata, extracted files and
cache overhead. Three fresh single-worker runs reproduced the score
summaries. Median worker time including imports was 3.81 seconds.
A separate in-process Windows working-set measurement peaked at 166 MiB.
The optional child has a 640 MiB memory cap, 30-second deadline and
single-thread numerical settings. It uses the project's offline audit
hook and a temporary home. This assumes trusted libraries and fixed data.

Use these integrations for comparison work only. NumPy Financial 1.1.0
requires Python 3.13+. FinanceToolkit requires pandas 3, which conflicts
with the project's pandas 2.3.3 matching profile. Only local model functions
were used. No data controllers were initialized and neither yfinance nor
the requests and curl-cffi clients were imported. Polars was deferred.
Its [Windows runtime wheel](https://pypi.org/project/polars-runtime-32/2.2.0/)
alone adds about 51 MB, beyond the trial's remaining download allowance.

The pinned FinanceToolkit distribution declares MIT. NumPy Financial,
pandas, statsmodels and [QuantLib](https://www.quantlib.org/license.shtml)
declare BSD three-clause terms. SciPy includes BSD terms and additional
native notices. NumPy reports BSD-3-Clause, 0BSD, MIT and CC0-1.0.
Keep the full distribution-specific notices, including BLAS, compiler
runtime and transitive dependencies, before any redistribution. The trial
does not bundle third-party code or confer rights to market data. Recheck
wheel availability, date conventions, precision and the full dependency
set before upgrading or adopting any backend.
