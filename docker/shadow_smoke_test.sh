#!/usr/bin/env bash
# Champion vs challenger on a simulated archive, logged to the MLflow server of this stack.
# Checks the plumbing (same slices, runs logged, registry aliases set), not forecast skill.
set -euo pipefail

pvpit() { "$PVPIT_BIN" "$@"; }

pvpit synth --first 2026-05-01 --last 2026-06-23
pvpit build >/dev/null
pvpit shadow --test-days 14 --fold-days 7

/opt/pvpit/venv/bin/python - <<'PY'
import mlflow

client = mlflow.MlflowClient()
name = "pv_tohoku_day_ahead"
champion = client.get_model_version_by_alias(name, "champion")
challenger = client.get_model_version_by_alias(name, "challenger")
runs = mlflow.search_runs(experiment_names=["pv_pit_shadow"], output_format="list")
fingerprints = {run.data.tags["slice_fingerprint"] for run in runs}
assert len(runs) == 2 and len(fingerprints) == 1, (len(runs), fingerprints)
print(f"MLflow registry: champion -> v{champion.version}, challenger -> v{challenger.version}, "
      f"decision {runs[0].data.tags['decision']}, both runs on slice {fingerprints.pop()}")
PY
