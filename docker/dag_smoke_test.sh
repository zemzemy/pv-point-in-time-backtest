#!/usr/bin/env bash
# Runs the DAG twice against one simulated archive and checks which branch each run took.
# The archive is synthetic (provider file formats, invented values): this proves the
# orchestration and the fallback branch, not forecast skill.
set -euo pipefail

pvpit() { "$PVPIT_BIN" "$@"; }
served_by() { pvpit step forecast-status --delivery-date "$1" | tail -n 1; }

airflow db migrate >/dev/null

# Every forecast run a real gate on the morning of 23 June would have used is withheld,
# as if the provider had been down since the evening of the 21st.
pvpit synth --first 2026-05-01 --last 2026-06-23 \
  --skip-run 2026-06-21T21:00 --skip-run 2026-06-22T00:00 \
  --skip-run 2026-06-22T12:00 --skip-run 2026-06-22T18:00 --skip-run 2026-06-22T21:00

echo "::group::normal day (logical date 2026-06-20, delivery day 2026-06-21)"
airflow dags test pv_pit_backtest_dag 2026-06-20
echo "::endgroup::"
normal=$(served_by 2026-06-21)
echo "normal day   -> $normal"

echo "::group::forecast inputs missed the gate (logical date 2026-06-23, delivery day 2026-06-24)"
airflow dags test pv_pit_backtest_dag 2026-06-23
echo "::endgroup::"
late=$(served_by 2026-06-24)
echo "late inputs  -> $late"

python - "$normal" "$late" <<'PY'
import json, sys
normal, late = (json.loads(arg)["served_by"] for arg in sys.argv[1:3])
assert normal == {"model": 48}, f"normal day should be served by the model for all 48 slots: {normal}"
assert sum(late.values()) == 48 and "model" not in late, f"late day must not use the model: {late}"
assert late.get("persistence", 0) > 0, f"late day should fall back to persistence: {late}"
print("DAG smoke test passed: model on the normal day, persistence fallback when inputs missed the gate")
PY
