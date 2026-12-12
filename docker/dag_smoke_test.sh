#!/usr/bin/env bash
# Runs the DAG three times against one simulated archive and checks which path each run took.
# The archive is synthetic (provider file formats, invented values): this proves the
# orchestration and the fallback branch, not forecast skill.
set -euo pipefail

pvpit() { "$PVPIT_BIN" "$@"; }
served_by() { pvpit step forecast-status --delivery-date "$1" | tail -n 1; }

airflow db migrate >/dev/null
export PVPIT_RETRY_DELAY_SECONDS=1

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

# A task dies (training, both attempts). The forecast must still be written, by persistence,
# and the run must end red.
echo "::group::training fails (logical date 2026-06-21, delivery day 2026-06-22)"
set +e
PVPIT_INJECT_FAILURE=train airflow dags test pv_pit_backtest_dag 2026-06-21
failed_run_exit=$?
set -e
echo "::endgroup::"
rescued=$(served_by 2026-06-22)
echo "train failed -> $rescued (airflow exit code $failed_run_exit)"

python - "$normal" "$late" "$rescued" "$failed_run_exit" <<'PY'
import json, sys
normal, late, rescued = (json.loads(arg)["served_by"] for arg in sys.argv[1:4])
assert sum(rescued.values()) == 48 and "model" not in rescued, f"a failed run must still serve 48 slots: {rescued}"
assert rescued.get("persistence", 0) > 0, f"a failed run should be rescued by persistence: {rescued}"
assert sys.argv[4] != "0", "a run rescued after a task failure must not end green"
assert normal == {"model": 48}, f"normal day should be served by the model for all 48 slots: {normal}"
assert sum(late.values()) == 48 and "model" not in late, f"late day must not use the model: {late}"
assert late.get("persistence", 0) > 0, f"late day should fall back to persistence: {late}"
print("DAG smoke test passed: model on the normal day, persistence when inputs missed the gate, "
      "persistence and a red run when training failed")
PY
