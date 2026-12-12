"""Write the results block of README.md from the report files that the backtests produced.

No number in that block is typed by hand: it is copied from reports/. `--check` fails if the
README and the reports disagree, which CI runs so the two cannot drift apart.

    python scripts/render_results.py          # rewrite the block
    python scripts/render_results.py --check  # verify only
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports"
START, END = "<!-- results:start -->", "<!-- results:end -->"
HEADLINE_START, HEADLINE_END = "<!-- headline:start -->", "<!-- headline:end -->"
RUNS = [
    ("day_ahead_single_split", "Day-ahead, one split (train once before the test window)"),
    ("day_ahead_walk_forward", "Day-ahead, walk-forward (retrain every 7 delivery days)"),
    ("intraday_walk_forward", "Intraday gate (1 h before each slot), walk-forward"),
]


def load(engine: str, stem: str) -> dict[str, object]:
    summary: dict[str, object] = json.loads((REPORTS / engine / f"{stem}.json").read_text(encoding="utf-8"))
    return summary


def section(engine: str, stem: str, heading: str) -> str:
    """The markdown table under one heading of a report file."""
    lines = (REPORTS / engine / f"{stem}.md").read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"## {heading}"))
    table = [line for line in lines[start + 1 :] if line.startswith("|") or not line.strip()]
    out: list[str] = []
    for line in lines[start + 1 :]:
        if line.startswith("## "):
            break
        if line.startswith("|"):
            out.append(line)
    return "\n".join(out) if out else "\n".join(table)


def pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def comparison() -> str:
    rows = [
        "| run | model | nMAE (potential) | nRMSE (potential) | bias (potential) "
        "| nMAE (metered, curtailed masked) | skill vs persistence |",
        "|:--|:--|--:|--:|--:|--:|--:|",
    ]
    for stem, title in RUNS:
        overall = {row["model"]: row for row in load("duckdb", stem)["overall_sun_up"]}  # type: ignore[union-attr]
        for name in ("lightgbm", "persistence", "climatology"):
            row = overall[name]
            skill = 1 - row["nMAE_potential"] / overall["persistence"]["nMAE_potential"]
            rows.append(
                f"| {title if name == 'lightgbm' else ''} | {name} | {pct(row['nMAE_potential'])} | "
                f"{pct(row['nRMSE_potential'])} | {pct(row['nBias_potential'])} | {pct(row['nMAE_metered'])} | "
                f"{'' if name == 'persistence' else f'{skill:.0%}'} |"
            )
    return "\n".join(rows)


def parity() -> str:
    worst = 0.0
    stems = []
    for stem, _ in RUNS[:2]:
        if not (REPORTS / "bigquery" / f"{stem}.json").exists():
            continue
        local, cloud = load("duckdb", stem), load("bigquery", stem)
        if local["slice_fingerprint"] != cloud["slice_fingerprint"]:
            raise SystemExit(f"{stem}: DuckDB and BigQuery runs were scored on different slices")

        def rows(engine: str, name: str = stem) -> list[dict[str, str]]:
            with (REPORTS / engine / f"{name}_per_slot_metrics.csv").open(encoding="utf-8") as handle:
                return sorted(
                    csv.DictReader(handle), key=lambda r: (r["model_name"], int(r["lead_hour"]), int(r["hour_jst"]))
                )

        for a, b in zip(rows("duckdb"), rows("bigquery"), strict=True):
            for column, value in a.items():
                if column != "model_name" and value and b[column]:
                    worst = max(worst, abs(float(value) - float(b[column])))
        stems.append(stem)
    if not stems:
        return "BigQuery reports not present."
    usage = load("bigquery", "day_ahead_single_split")["warehouse_usage_so_far"]
    return (
        f"The same two day-ahead runs on live BigQuery ({', '.join(stems)}) were scored on the same slices "
        f"(identical slice fingerprints) and every per-slot metric agrees with the DuckDB run to within "
        f"{worst:.1e}. A full build plus the single-split backtest took {usage['query_jobs']} query jobs and "  # type: ignore[index]
        f"scanned {usage['bytes_processed'] / 1e9:.2f} GB."  # type: ignore[index]
    )


def sensitivity() -> str:
    """Three checks on the walk-forward numbers. Refuses to render if they were scored on
    other slices than the walk-forward report above them."""
    from pvpit import sensitivity as checks

    summary = load("duckdb", "day_ahead_sensitivity")
    walk = load("duckdb", "day_ahead_walk_forward")
    scenarios = summary["latency_what_if"]["scenarios"]  # type: ignore[index]
    for fingerprint in (summary["slice_fingerprint"], scenarios[0]["slice_fingerprint"]):
        if fingerprint != walk["slice_fingerprint"]:
            raise SystemExit("day_ahead_sensitivity was scored on other slices than day_ahead_walk_forward")
    ladder = {row["model"]: row for row in summary["ladder"]}  # type: ignore[union-attr]
    challenger = summary["paired_day_bootstrap"]["comparisons"][0]  # type: ignore[index]
    published, what_if = scenarios
    return "\n\n".join(
        [
            "`pvpit sensitivity` reruns the walk-forward test on a scratch copy of the warehouse and asks three "
            f"questions of the numbers above: sun-up hours, potential view. The first two were scored on the same "
            f"slices (fingerprint `{summary['slice_fingerprint']}`); the third changes the slices on purpose and "
            f"keeps the delivery days.",
            "**How much of the skill is the weather forecast alone?** Each row is the same pipeline with a "
            "different model or fewer inputs.\n\n" + checks.ladder_table(summary),  # type: ignore[arg-type]
            f"A straight line on mean forecast irradiance scores {pct(ladder['linear_ghi_mean']['nMAE_potential'])}; "
            f"the published model {pct(ladder['lightgbm']['nMAE_potential'])}; the published model without its "
            f"{len(checks.LAG_FEATURES)} features built from past output "
            f"{pct(ladder['lightgbm_no_lags']['nMAE_potential'])}.",
            "**Is a difference between two models more than day-to-day noise?** Whole days are resampled, each "
            "day's pair of errors kept together.\n\n" + checks.bootstrap_table(summary),  # type: ignore[arg-type]
            f"Negative favours the first model. Challenger minus champion is "
            f"{challenger['mean_difference'] * 100:+.2f} points of capacity, with an interval from "
            f"{challenger['ci95_low'] * 100:+.2f} to {challenger['ci95_high'] * 100:+.2f}; the challenger was the "
            f"better model on {challenger['days_first_better']} of {challenger['days']} days.",
            "**What does the one-hour margin on forecast availability cost?** The second row restamps the scratch "
            "copy as if a run were usable at the measured latency, with no margin.\n\n" + checks.latency_table(summary),  # type: ignore[arg-type]
            f"Without the margin the 21 UTC run serves {what_if['run_hour_utc_share'].get('21', 0.0):.1%} of all slots "
            f"(as published: {published['run_hour_utc_share'].get('21', 0.0):.1%}). "
            + checks.latency_sentence(summary),  # type: ignore[arg-type]
        ]
    )


def render() -> str:
    walk = load("duckdb", "day_ahead_walk_forward")
    shadow = load("duckdb", "day_ahead_shadow")
    metrics = shadow["metrics"]
    masked = walk["overall_sun_up"][0]["masked_curtailed_slots"]  # type: ignore[index]
    scored = walk["overall_sun_up"][0]["all_slots"]  # type: ignore[index]
    capacity = float(walk["capacity_mw"])  # type: ignore[arg-type]
    hours: list[int] = walk["sun_up_hours_jst"]  # type: ignore[assignment]
    audit: dict[str, int] = walk["asof_audit"]  # type: ignore[assignment]
    parts = [
        f"Test window: delivery days **{walk['test_first']} to {walk['test_last']}** "
        f"({walk['test_days']} days, real data). Training starts {walk['train_first']}. "
        f"Errors are per 30-minute slot, as a share of {capacity:,.0f} MW installed "
        f"capacity, over the sun-up hours ({hours[0]:02d}:00 to {hours[-1] + 1:02d}:00 JST, {scored} slots). "
        f"**{masked} of those slots were curtailed** and are masked in the metered view. "
        f"On {walk['fallback_days']} delivery days the forecast inputs were incomplete at the gate and the "
        f"fallback chain served some or all slots; those slots are scored like any other. "
        f"As-of audit of this run: {audit['newer_than_decision']} of {audit['slot_rows']:,} feature rows carry an "
        f"input newer than their decision time.",
        "### Summary\n\n" + comparison(),
        "### Per slot, by lead time and hour of day (day-ahead, walk-forward, curtailed slots masked)\n\n"
        "`lead_hour` is hours from the 10:00 JST gate to the slot. `masked` is the number of curtailed slots "
        "left out of that row.\n\n" + section("duckdb", "day_ahead_walk_forward", "Per slot, curtailed slots masked"),
        "The same table against potential output (nothing masked) and for the other runs is in "
        "[reports/duckdb](reports/duckdb).",
        "### Error valued at the day-ahead price (day-ahead, walk-forward, all 48 slots)\n\n"
        + section("duckdb", "day_ahead_walk_forward", "Absolute error valued"),
        "### Champion versus challenger (shadow, same slices)\n\n"
        f"Challenger `{shadow['challenger']}` differs only by `{json.dumps(shadow['challenger_differs_by'])}`. "
        f"nMAE (potential): champion {pct(metrics[shadow['champion']]['nMAE_potential'])}, "  # type: ignore[index]
        f"challenger {pct(metrics[shadow['challenger']]['nMAE_potential'])}. "  # type: ignore[index]
        f"Decision by the written rule: **{shadow['decision']}** ({shadow['reason']}). "
        f"Both runs carry slice fingerprint `{shadow['slice_fingerprint']}` in MLflow.",
        "### Three checks on these numbers\n\n" + sensitivity(),
        "### Same SQL on BigQuery\n\n" + parity(),
    ]
    return "\n\n".join(parts)


def headline() -> str:
    """The one result line of the summary at the top of the README."""
    walk = load("duckdb", "day_ahead_walk_forward")
    overall = {row["model"]: row for row in walk["overall_sun_up"]}  # type: ignore[union-attr]
    model, climatology, persistence = (
        f"{overall[name]['nMAE_potential']:.1%}" for name in ("lightgbm", "climatology", "persistence")
    )
    return (
        f"- **Result:** on {walk['test_days']} test days of real data ({walk['test_first']} to {walk['test_last']}), "
        f"the day-ahead forecast is off by {model} of installed capacity per half-hour slot (nMAE, sun-up hours), "
        f"against {climatology} for climatology and {persistence} for persistence."
    )


def replace_block(text: str, start: str, end: str, body: str) -> str:
    head, rest = text.split(start, 1)
    _, tail = rest.split(end, 1)
    return head + start + body + end + tail


def main() -> int:
    readme = ROOT / "README.md"
    text = readme.read_text(encoding="utf-8")
    rendered = replace_block(text, HEADLINE_START, HEADLINE_END, "\n" + headline() + "\n")
    rendered = replace_block(rendered, START, END, "\n" + render() + "\n")
    if "--check" in sys.argv:
        if rendered != text:
            print("README results block is out of date: run `python scripts/render_results.py`")
            return 1
        print("README results block matches reports/")
        return 0
    readme.write_text(rendered, encoding="utf-8", newline="\n")
    print("README results block rewritten")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
