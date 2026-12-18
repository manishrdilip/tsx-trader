# Run the independent audit locally

This replay reads the existing EODHD vault in read-only mode. It checks each
loaded object against its archive SHA-256. The historical universe still has
coverage limits. See [the protocol](INDEPENDENT_PROTOCOL.md) and
[the handover issue matrix](INDEPENDENT_ISSUES.md).

From the research checkout, run the offline research regressions with:

    D:\UniversalQuantLab\venv-graham-audit\Scripts\python.exe -m pytest -q research/graham

The audited environment uses Python 3.12.10, NumPy 2.2.6, pandas 2.3.3 and
PyArrow 26.0.1. SciPy 1.15.3 is available to the original code. The Canadian
VMM tests use the same Python with yfinance installed for imports and inject
prices through fixtures. No data-provider account or broker is used for replay.

    powershell -NoProfile -File research/graham/run_independent.ps1 -Lab D:\UniversalQuantLab -Output D:\UniversalQuantLab\results\graham-independent-audit-v3 -Python D:\UniversalQuantLab\venv-graham-audit\Scripts\python.exe

The supervisor prepares a checked panel per market, runs Canada before the US
and writes STATUS.json. The runner checks the identity of its source and
panel before resuming. Completed replay records point to SHA-256-verified
private daily equity, trade and execution files. Fresh inputs or changed
execution code require a new output folder. The private summary names the
selected configurations, the benchmark results, the stresses and every failed
test condition. The report command can also be run directly.

Run the read-only verifier against the private output directory after replay.
It checks checkpoint hashes, opening-fill chronology, cash, whole shares and the
last equity value, and reports outstanding valuation events independently.

    D:\UniversalQuantLab\venv-graham-audit\Scripts\python.exe research/graham/verify_independent_results.py D:\UniversalQuantLab\results\graham-independent-audit-v3

The post-freeze Canadian sensitivity uses the same finalists and reference. It
credits four documented cash acquisitions on modeled sessions and carries the
Shawcor holding through its Mattr ticker change. It writes a separate private
checkpoint and retains the original evidence.

    D:\UniversalQuantLab\venv-graham-audit\Scripts\python.exe research/graham/replay_verified_canada.py D:\UniversalQuantLab\results\graham-independent-audit-v3

The point-in-time claim for fundamentals is limited to using observed
vendor filing dates. The received statement payloads do not establish their
original versions. The Canadian VMM reference is a read-only reconstruction
of selected TFSA rules. Production fill, parking and intervention evidence
would be required for an exact historical comparison.

Keep the archive, private panels, trade ledgers and equity curves in the lab
results tree. The repository is public. Record code, aggregate run status and
checksums in the review branch. EODHD distinguishes private calculations
from permission to publish derived output. See its
[personal-use guidance](https://eodhd.com/help/personal-use).
