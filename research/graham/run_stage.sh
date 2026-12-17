#!/usr/bin/env bash
set -e
for s in $(echo "$1" | tr ',' ' '); do
  echo "== $s"
  case "$s" in
    entitlement) python entitlement.py ;;
    tests) python -m pytest -q tests ;;
    run_all:*) MARKETS="${s#run_all:}" python -u run_all.py ;;
    *) python -u "$s.py" ;;
  esac
done
