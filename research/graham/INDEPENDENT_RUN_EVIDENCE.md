# Completed independent audit

The local audit finished on December 17, 2026 using the existing checksummed
archive through November 30, 2026. See [machine-readable execution evidence](INDEPENDENT_RUN_EVIDENCE.json).

| Market | Training replays | Validation replays | Final replays | Stress replays | Issuer sensitivity replays |
| --- | ---: | ---: | ---: | ---: | ---: |
| Canada | 97 | 97 | 5 | 9 | 5 |
| United States | 97 | 97 | 8 | 18 | 0 |

All 104 automated offline regressions passed. The completed-output verifier
checked 433 replays, 1,299 artifact hashes and 141,282 recorded fills. It found
zero structural verification or checkpoint execution failures. Its separate
alerts record positions with outstanding valuation evidence and extreme drawdowns.

No candidate cleared the promotion gates. The issuer sensitivity applied four
documented acquisitions and the Shawcor/Mattr ticker continuity to the fixed
Canadian shortlist and controls. Both finalists trailed the reconciled Canadian
reference. The exact live-account return series, original filing vintages and
complete historical issuer settlements remain unavailable. G09 requires a dated
special-situation event universe. The U.S. portfolio comparison uses a labeled
analog on a deterministic sample.

The decision traces, whole-share trade logs, fee ledger, daily equity curves
and full money summaries are in the private lab results directory. The linked
JSON binds those artifacts by checksum. Follow [the replay instructions](INDEPENDENT_AUDIT.md)
with the same archive to reproduce them. See [data publication guidance](https://eodhd.com/help/personal-use).
