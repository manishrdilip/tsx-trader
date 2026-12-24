# Reproduce the profit-exit decision

The research protocol used main revision 4b81af23f09078ff370bd2908fb5b36085680673 as the production configuration reference. It never invokes the production planner, broker, workflow, quote check, or notification flow. The two dates and capital assumptions are fixed in PROTOCOL.json. The Canadian panel is loaded locally only after checking its SHA-256 against the audit manifest. The aggregate files contain no licensed raw bars or account snapshots.

The main matrix has 48 runs. The additional 12 runs change only eligibility for a next-open fill. They apply the pinned production limit multipliers and cancel a missed opening order instead of filling it later at an old price. There is no daily-bar claim about execution later in the session.

In Step 2, the primary later-slice comparison implements a signal on the completed close with the first valid later open and modeled costs. The two halves of a sale are assessed as one position for profitability. Sale proceeds do not finance an order during the same session; the model waits one session. The half sale is marked done when booked. Nothing is sold if a half would round down to zero. Profit-exit full sales wait for five later completed sessions before they can qualify again. Existing safety exits have priority.

From the research checkout with the existing audit environment:

    $lab = 'D:/UniversalQuantLab'
    $code = 'research/graham/profit_exit_research'
    $archive = "$lab/results/graham-independent-audit-v3"
    $main = "$lab/results/profit-exit-review-v1"
    $limits = "$lab/results/profit-exit-opening-limits-v1"
    $python = "$lab/venv-graham-audit/Scripts/python.exe"
    & $python "$code/run.py" --archive $archive --out $main
    & $python "$code/run.py" --archive $archive --out $limits --opening-limits
    & $python "$code/verify.py" $main
    & $python "$code/report.py" "$main/AGGREGATE.json" "$main/REPORT.md" --limits "$limits/AGGREGATE.json" --verification "$main/VERIFICATION.json"

Local offline tests passed for the research engine, including split, gap, partial sale and settlement fixtures. The unchanged production suites also passed locally: 25 Canadian planner tests, 38 India tests, and nine broker safety tests. Those tests used simulated data and did not connect to a broker.
