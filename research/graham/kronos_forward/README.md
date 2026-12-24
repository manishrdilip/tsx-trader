# Kronos forward TSX comparison

This experiment asks whether a frozen Kronos forecast improves a simple momentum ranking after modeled costs. It runs in a separate local research folder and has no brokerage integration. Both C$5,000 arms use the same eight TSX names, two positions, whole shares, next-session opening price proxies, and C$1 plus 0.50% per fill. The control ranks trailing returns. The challenger adds the frozen model forecast to that ranking. This measures the value of one prescribed use of Kronos on the selected cohort.

The protocol was committed before inference. The original upstream source revision, model revision, tokenizer revision, and SHA-256 file hashes are pinned. The runner verifies the archived price-object checksums before reusing them. A forward signal includes only completed sessions and is committed before 09:00 Toronto time on the entry session. The original input bars, receipt time, forecast, and outcomes are held in the local append-only database. Late forecasts are recorded as missed. A missing outcome or unresolved corporate action prevents compounding across the affected block. A dividend due at a documented date is a modeled receivable until that date. These are daily bar price proxies, with no claim about tradable opening quotes or fills.

The historical smoke check is operational evidence only. The forward comparison requires at least 50 resolved pairs and 12 calendar months, at least 95% coverage, and a positive confidence bound from the preregistered paired test before assessing the 0.10% daily target. The drawdown is assessed against the 20% preference. No future weights, horizons, or thresholds are selected using observed outcomes.

## Running locally

Use Python 3.12, PyTorch 2.7.1 with CUDA 12.6 on supported Windows hardware, and the pinned dependencies in `requirements.txt`. Clone the upstream Git revision into `D:\UniversalQuantLab\kronos-research-v1\upstream`. Save the pinned Hugging Face configs and safetensors under `Kronos-small` and `Kronos-Tokenizer-base` alongside that directory. The runner accesses the existing local data-vault and market provider helper. The Kronos task checks the study every 30 minutes while the Windows user is signed in and the computer is awake. This bounded eight-stock task runs below normal priority and requires at least 2.5 GiB and 15% of system RAM to be free before launch.

```powershell
$lab = 'D:\UniversalQuantLab'
$run = "$lab\graham-independent-audit\research\graham\kronos_forward\run.py"
& "$lab\venv-kronos\Scripts\python.exe" $run --lab $lab --smoke
& "$lab\venv-kronos\Scripts\python.exe" $run --lab $lab
```

Read `D:\UniversalQuantLab\kronos-research-v1\STATUS.json` for counts and eventual returns. `LATEST_RUN.log` records the latest scheduled invocation. Private bars, paths, and trade-level data stay in the lab.
