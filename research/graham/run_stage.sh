#!/usr/bin/env bash
set -e
case "$1" in
  entitlement) python entitlement.py ;;
  *) for s in $(echo "$1" | tr ',' ' '); do echo "== $s"; python -u "$s.py"; done ;;
esac
