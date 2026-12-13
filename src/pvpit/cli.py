"""Command line entry point. `pvpit demo` is the one command that runs everything."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd

from pvpit import backtest, daily, pipeline, report, synthetic
from pvpit.config import NWP_MEASURED_LATENCY, data_dir, landing_dir, repo_root
from pvpit.engine import Engine, duckdb_path, load_dotenv, make_engine, sql_text
from pvpit.frames import to_date
from pvpit.ingest.parse import JST_OFFSET
from pvpit.seeds import LATEST_CAPACITY_MW

STEPS = ["ingest", "validate", "transform", "completeness", "gate", "train", "backtest", "forecast", "fallback"]


def _say(title: str, body: object = "") -> None:
    print(f"\n== {title}\n{body}" if body != "" else f"\n== {title}", flush=True)


def build(engine: Engine) -> pd.DataFrame:
    _say("setup (schemas, functions, reference tables)", pipeline.step_setup(engine))
    _say("ingest (landing zone -> append-only raw)", pipeline.step_load(engine))
    _say("validate (bad rows -> raw.rejects)", pipeline.step_validate(engine))
    _say("transform (validated rows -> core)", pipeline.step_transform(engine))
    grid = pipeline.step_completeness(engine)
    summary = grid.groupby("run_status")[["expected_cells", "present_cells", "rejected_cells", "missing_cells"]].sum()
    summary.insert(0, "runs", grid.groupby("run_status").size())
    _say("completeness grid (issue_time x valid_time x variable x location)", summary.astype("int64").to_string())
    return grid


def default_windows(engine: Engine, clock: str, test_days: int) -> tuple[date, date, date]:
    """(train_first, test_first, test_last): the first delivery day the model could have served,
    and the last `test_days` delivery days whose actuals are all published."""
    first_run, last_run = pipeline.archive_span(engine)
    ready = pipeline.gate_readiness(engine, first_run, last_run + timedelta(days=1), clock)
    ready_days = ready.loc[ready["model_ready"].astype(bool), "delivery_date"]
    train_first = to_date(ready_days.min())
    labelled = engine.query(sql_text("sql/queries/label_days.sql"), {"label_cutoff": datetime.now(UTC)})
    test_last = min(to_date(labelled["delivery_date"].max()), to_date(ready_days.max()))
    return train_first, test_last - timedelta(days=test_days - 1), test_last


def run_and_report(engine: Engine, clock: str, test_days: int, fold_days: int | None, label: str) -> dict[str, object]:
    train_first, test_first, test_last = default_windows(engine, clock, test_days)
    result = backtest.run_backtest(engine, clock, train_first, test_first, test_last, fold_days)
    metrics = backtest.per_slot_metrics(engine, result.run_id)
    audit = backtest.asof_audit(engine, clock, train_first, test_last)
    gate = pipeline.gate_readiness(engine, test_first, test_last, clock)
    fallback_days = int((~gate["model_ready"].astype(bool)).sum())
    header = (
        f"run_id {result.run_id} | engine {engine.name} | clock {clock}\n"
        f"train: delivery days from {train_first}, labels limited to those published at each fold's first gate\n"
        f"test : delivery days {test_first} .. {test_last} ({test_days} days, {len(result.folds)} fold(s), "
        f"training rows per fold {min(result.training_rows)}..{max(result.training_rows)})\n"
        f"capacity for normalisation: {LATEST_CAPACITY_MW:,.0f} MW | "
        f"delivery days served by the fallback chain: {fallback_days}\n"
        f"as-of audit: {audit['newer_than_decision']} of {audit['slot_rows']} feature rows carry an input newer "
        f"than their decision time"
    )
    sun_up = report.overall(metrics, sun_up_only=True)
    all_slots = report.overall(metrics, sun_up_only=False)
    hourly_metered = report.by_hour(metrics, "metered")
    hourly_potential = report.by_hour(metrics, "potential")
    priced = backtest.price_weighted(engine, result.run_id)
    has_prices = bool(priced["priced_slots"].sum() > 0)
    _say(f"{label}", header)
    _say("overall, sun-up slot-hours only", report.markdown(sun_up))
    _say("per slot: curtailed slots masked, scored against metered output", report.markdown(hourly_metered))
    _say(
        "per slot: all slots, scored against potential output (metered + curtailed)", report.markdown(hourly_potential)
    )

    if has_prices:
        _say("absolute error valued at the area day-ahead price (all slots)", report.price_table(priced))

    out_dir = repo_root() / "reports" / engine.name
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{clock}_{'walk_forward' if fold_days else 'single_split'}"
    metrics.to_csv(out_dir / f"{stem}_per_slot_metrics.csv", index=False, lineterminator="\n")
    body = "\n\n".join(
        [
            f"# Backtest: {label}",
            "```\n" + header + "\n```",
            "## Overall, sun-up slot-hours only\n\n" + report.markdown(sun_up),
            "## Overall, all 48 slots (night included, so every number is diluted)\n\n" + report.markdown(all_slots),
            "## Per slot, curtailed slots masked, scored against metered output\n\n" + report.markdown(hourly_metered),
            "## Per slot, all slots, scored against potential output (metered + curtailed)\n\n"
            + report.markdown(hourly_potential),
            "## Absolute error valued at the Tohoku area day-ahead price (all slots)\n\n"
            + (report.price_table(priced) if has_prices else "No price data loaded (`make fetch`)."),
        ]
    )
    (out_dir / f"{stem}.md").write_text(body + "\n", encoding="utf-8", newline="\n")
    summary: dict[str, object] = {
        "run_id": result.run_id,
        "engine": engine.name,
        "clock": clock,
        "train_first": str(train_first),
        "test_first": str(test_first),
        "test_last": str(test_last),
        "test_days": test_days,
        "capacity_mw": LATEST_CAPACITY_MW,
        "sun_up_hours_jst": report.sun_up_hours(metrics),
        "asof_audit": audit,
        "folds": len(result.folds),
        "training_rows": list(result.training_rows),
        "fallback_days": fallback_days,
        "slice_fingerprint": result.slice_fingerprint,
        "overall_sun_up": json.loads(sun_up.to_json(orient="records")),
        "price_weighted": json.loads(priced.to_json(orient="records")) if has_prices else [],
    }
    usage = getattr(engine, "usage", None)
    if callable(usage):
        summary["warehouse_usage_so_far"] = usage()
        _say("BigQuery usage so far in this process", json.dumps(usage()))
    (out_dir / f"{stem}.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8", newline="\n")
    return summary


def run_step(engine: Engine, name: str, delivery_date: date) -> dict[str, object]:
    # Fault injection for the orchestration test: proves the DAG still writes a forecast when a
    # step dies. Never set in normal operation.
    if os.environ.get("PVPIT_INJECT_FAILURE") == name:
        raise RuntimeError(f"injected failure in step {name}")
    if name == "ingest":
        pipeline.step_setup(engine)
        # Off by default so tests and replays of past dates never touch the network.
        fetched = daily.fetch_latest() if os.environ.get("PVPIT_FETCH") == "1" else "skipped (PVPIT_FETCH != 1)"
        return {"fetched": fetched, **pipeline.step_load(engine)}
    if name == "validate":
        return dict(pipeline.step_validate(engine))
    if name == "transform":
        return dict(pipeline.step_transform(engine))
    if name == "completeness":
        grid = pipeline.step_completeness(engine)
        return {
            "runs": {str(k): int(v) for k, v in grid["run_status"].value_counts().items()},
            "expected_cells": int(grid["expected_cells"].sum()),
            "rejected_cells": int(grid["rejected_cells"].sum()),
            "missing_cells": int(grid["missing_cells"].sum()),
        }
    if name == "gate":
        return daily.gate(engine, delivery_date)
    if name == "train":
        return daily.train(engine, delivery_date)
    if name == "backtest":
        return daily.backtest_recent(engine, delivery_date)
    if name == "forecast-status":
        return daily.forecast_status(engine, delivery_date)
    if name == "forecast":
        return daily.forecast(engine, delivery_date, use_model=True)
    if name == "fallback":
        return daily.forecast(engine, delivery_date, use_model=False)
    raise ValueError(name)


def collect(engine: Engine, full: bool) -> dict[str, object]:
    """One pass of the live archive: fetch, load, validate, transform, completeness check."""
    pipeline.step_setup(engine)
    fetched = daily.fetch_latest() if full else daily.fetch_recent()
    return {
        "mode": "full" if full else "recent",
        "fetched": fetched,
        "loaded": pipeline.step_load(engine),
        "validated": dict(pipeline.step_validate(engine)),
        "transformed": dict(pipeline.step_transform(engine)),
        "completeness": run_step(engine, "completeness", datetime.now(UTC).date()),
    }


def run_collect(engine_kind: str | None, full: bool, auto: bool) -> int:
    """`pvpit collect`, built to be run by a scheduler with nobody watching: the outcome of
    every pass, including a failure, is one JSON line in data/collect_log.jsonl."""
    now = datetime.now(UTC)
    state_path = data_dir() / "collect_last_full.txt"
    do_full = full or (auto and daily.full_fetch_due(now, state_path))
    record: dict[str, object] = {"started_at": now.isoformat(timespec="seconds")}
    try:
        record.update(collect(make_engine(engine_kind), do_full))
        code = 0
    except Exception as exc:
        record["error"] = repr(exc)
        code = 1
    record["finished_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    fetched = record.get("fetched")
    sources_ok = isinstance(fetched, dict) and not any(isinstance(v, dict) and "error" in v for v in fetched.values())
    data_dir().mkdir(parents=True, exist_ok=True)
    # Only a full pass in which every source answered counts: otherwise the next hour tries again.
    if code == 0 and do_full and sources_ok:
        state_path.write_text(str((now + JST_OFFSET).date()) + "\n", encoding="utf-8", newline="\n")
    line = json.dumps(record, default=str)
    with (data_dir() / "collect_log.jsonl").open("a", encoding="utf-8", newline="\n") as log:
        log.write(line + "\n")
    print(line)
    return code


def run_sensitivity(clock: str, test_days: int, fold_days: int, lag_minutes: int) -> int:
    """`pvpit sensitivity`: works on a throwaway copy, so the warehouse file is only read."""
    from pvpit import sensitivity

    load_dotenv()
    with tempfile.TemporaryDirectory(prefix="pvpit-sensitivity-") as scratch:
        engine = sensitivity.scratch_copy(Path(duckdb_path()), Path(scratch))
        try:
            windows = default_windows(engine, clock, test_days)
            outcome = sensitivity.run(engine, clock, *windows, fold_days, timedelta(minutes=lag_minutes))
        finally:
            engine.con.close()
    _say("sensitivity", outcome.report_markdown)
    out_dir = repo_root() / "reports" / "duckdb"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{clock}_sensitivity.md").write_text(outcome.report_markdown + "\n", encoding="utf-8", newline="\n")
    (out_dir / f"{clock}_sensitivity.json").write_text(
        json.dumps(outcome.summary, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pvpit", description=__doc__)
    parser.add_argument("--engine", choices=["duckdb", "bigquery"], default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("build", help="setup, ingest, validate, transform, completeness check")
    for name in ("backtest", "demo"):
        p = sub.add_parser(name)
        p.add_argument("--clock", default="day_ahead", choices=["day_ahead", "intraday"])
        p.add_argument("--test-days", type=int, default=56)
        p.add_argument("--fold-days", type=int, default=None, help="walk-forward: retrain every N delivery days")
    asof_cmd = sub.add_parser("asof", help="what one decision saw: the forecast run and the actuals known at the gate")
    asof_cmd.add_argument("delivery_date", type=date.fromisoformat)
    asof_cmd.add_argument("--clock", default="day_ahead", choices=["day_ahead", "intraday"])
    step = sub.add_parser("step", help="one task of the daily gate run; prints a JSON result on the last line")
    step.add_argument(
        "name",
        choices=[*STEPS, "forecast-status"],
    )
    step.add_argument("--delivery-date", type=date.fromisoformat, required=True)
    shadow_cmd = sub.add_parser("shadow", help="champion vs challenger on identical as-of slices, logged to MLflow")
    shadow_cmd.add_argument("--clock", default="day_ahead", choices=["day_ahead", "intraday"])
    shadow_cmd.add_argument("--test-days", type=int, default=56)
    shadow_cmd.add_argument("--fold-days", type=int, default=7)
    sens = sub.add_parser(
        "sensitivity", help="feature ladder, paired day bootstrap and latency what-if, on a scratch copy (DuckDB)"
    )
    sens.add_argument("--clock", default="day_ahead", choices=["day_ahead", "intraday"])
    sens.add_argument("--test-days", type=int, default=56)
    sens.add_argument("--fold-days", type=int, default=7)
    sens.add_argument(
        "--lag-minutes",
        type=int,
        default=int(NWP_MEASURED_LATENCY.total_seconds() // 60),
        help="what-if: minutes after issue time at which a forecast run counts as usable",
    )
    page_cmd = sub.add_parser("page", help="one self-contained HTML page: what a gate saw, the forecast, the result")
    page_cmd.add_argument("--out", type=Path, default=None, help="default: pvpit_page.html in the data directory")
    collect_cmd = sub.add_parser("collect", help="one pass of the live archive: fetch what is new, then load it")
    collect_cmd.add_argument("--full", action="store_true", help="also re-read every monthly file and the prices")
    collect_cmd.add_argument("--auto", action="store_true", help="full once per JST day from 09:00, light otherwise")
    synth = sub.add_parser("synth", help="write a synthetic landing zone (CI and the Airflow demo)")
    synth.add_argument("--first", type=date.fromisoformat, required=True)
    synth.add_argument("--last", type=date.fromisoformat, required=True)
    synth.add_argument("--skip-run", action="append", default=[], help="ISO issue time of a run to leave out")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    if args.command == "synth":
        skipped = frozenset(datetime.fromisoformat(value).replace(tzinfo=UTC) for value in args.skip_run)
        files = synthetic.build_archive(landing_dir(), args.first, args.last, skip_runs=skipped)
        print(json.dumps({"files": files, "landing": str(landing_dir())}))
        return 0
    if args.command == "collect":
        return run_collect(args.engine, args.full, args.auto)
    if args.command == "sensitivity":
        load_dotenv()
        if (args.engine or os.environ.get("PVPIT_ENGINE", "duckdb")) != "duckdb":
            parser.error("sensitivity rewrites availability stamps on a scratch copy, so it runs on DuckDB only")
        return run_sensitivity(args.clock, args.test_days, args.fold_days, args.lag_minutes)
    engine = make_engine(args.engine)
    if args.command == "step":
        print(json.dumps(run_step(engine, args.name, args.delivery_date), default=str))
        return 0
    if args.command == "asof":
        from pvpit import explain

        print(explain.describe(engine, args.delivery_date, args.clock))
        return 0
    if args.command == "page":
        from pvpit import page

        # Written to the data directory by default: the page embeds source values, which stay out of git.
        out_path = args.out or data_dir() / "pvpit_page.html"
        print(json.dumps(page.write(engine, repo_root() / "reports" / engine.name, out_path)))
        return 0
    if args.command == "shadow":
        from pvpit import shadow

        train_first, test_first, test_last = default_windows(engine, args.clock, args.test_days)
        outcome = shadow.run_shadow(engine, args.clock, train_first, test_first, test_last, args.fold_days)
        _say("shadow evaluation, sun-up slot-hours", outcome.table_markdown)
        _say("decision", json.dumps(outcome.summary, indent=2))
        out_dir = repo_root() / "reports" / engine.name
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / f"{args.clock}_shadow.md").write_text(outcome.report_markdown + "\n", encoding="utf-8", newline="\n")
        (out_dir / f"{args.clock}_shadow.json").write_text(
            json.dumps(outcome.summary, indent=2) + "\n", encoding="utf-8"
        )
        return 0
    if args.command == "build":
        build(engine)
    elif args.command == "backtest":
        label = "walk-forward" if args.fold_days else "single split"
        run_and_report(engine, args.clock, args.test_days, args.fold_days, f"{args.clock}, {label}")
    elif args.command == "demo":
        build(engine)
        run_and_report(engine, args.clock, args.test_days, None, f"{args.clock}, single split")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
