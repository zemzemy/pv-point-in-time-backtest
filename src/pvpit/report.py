"""Turn the per-slot metrics (computed in SQL) into the tables a reader looks at."""

from __future__ import annotations

import numpy as np
import pandas as pd

MODELS: tuple[str, ...] = ("lightgbm", "persistence", "climatology")
# An hour of day counts as sun-up when its mean output over the test window is above 0.1% of
# capacity. "Above zero" is not enough: the operator's preliminary file reported a flat 17 MW
# through the night of 10-11 November 2026, which would have counted every night hour as daylight.
SUN_UP_MIN_SHARE = 0.001


def _weighted(frame: pd.DataFrame, value: str, weight: str, squared: bool = False) -> float:
    weights = frame[weight].astype("float64")
    values = frame[value].astype("float64")
    keep = weights > 0
    if not keep.any():
        return float("nan")
    if squared:
        return float(np.sqrt(np.average(values[keep] ** 2, weights=weights[keep])))
    return float(np.average(values[keep], weights=weights[keep]))


def sun_up_hours(metrics: pd.DataFrame) -> list[int]:
    part = metrics[metrics["mean_label_share"] > SUN_UP_MIN_SHARE]
    return sorted({int(hour) for hour in part["hour_jst"].tolist()})


def overall(metrics: pd.DataFrame, sun_up_only: bool, models: tuple[str, ...] = MODELS) -> pd.DataFrame:
    """Slot-weighted roll-up of the per-slot rows. Still a per-slot error, averaged over slots;
    it is never an error on daily energy."""
    rows = []
    for name in models:
        part = metrics[metrics["model_name"] == name]
        if sun_up_only:
            part = part[part["mean_label_share"] > SUN_UP_MIN_SHARE]
        rows.append(
            {
                "model": name,
                "scored_slots": int(part["scored_slots"].sum()),
                "masked_curtailed_slots": int(part["masked_curtailed_slots"].sum()),
                "nMAE_metered": _weighted(part, "nmae_metered", "scored_slots"),
                "nRMSE_metered": _weighted(part, "nrmse_metered", "scored_slots", squared=True),
                "nBias_metered": _weighted(part, "nbias_metered", "scored_slots"),
                "all_slots": int(part["all_slots"].sum()),
                "nMAE_potential": _weighted(part, "nmae_potential", "all_slots"),
                "nRMSE_potential": _weighted(part, "nrmse_potential", "all_slots", squared=True),
                "nBias_potential": _weighted(part, "nbias_potential", "all_slots"),
            }
        )
    return pd.DataFrame(rows)


def by_hour(metrics: pd.DataFrame, view: str) -> pd.DataFrame:
    """One row per (decision lead hour, hour of day); columns per model. `view` is metered or potential."""
    sun_up = metrics[metrics["mean_label_share"] > SUN_UP_MIN_SHARE]
    wide = sun_up.pivot_table(index=["lead_hour", "hour_jst"], columns="model_name", values=f"nmae_{view}")
    wide = wide.reindex(columns=list(MODELS))
    wide.columns = [f"nMAE_{name}" for name in wide.columns]
    model_rows = sun_up[sun_up["model_name"] == "lightgbm"].set_index(["lead_hour", "hour_jst"])
    wide["nRMSE_lightgbm"] = model_rows[f"nrmse_{view}"]
    wide["nBias_lightgbm"] = model_rows[f"nbias_{view}"]
    wide["slots"] = model_rows["scored_slots" if view == "metered" else "all_slots"].astype("int64")
    if view == "metered":
        wide["masked"] = model_rows["masked_curtailed_slots"].astype("int64")
    wide["skill_vs_persistence"] = 1.0 - wide["nMAE_lightgbm"] / wide["nMAE_persistence"]
    return wide.reset_index()


def price_table(priced: pd.DataFrame) -> str:
    """Error valued at the area day-ahead price, one row per model."""
    out = priced.copy()
    out["error_value_million_jpy"] = (out.pop("error_value_jpy").astype("float64") / 1e6).round(1)
    out["mean_price_jpy_per_kwh"] = out["mean_price_jpy_per_kwh"].astype("float64").round(2)
    for column in ("nmae_price_weighted", "nmae_unweighted"):
        out[column] = (out[column].astype("float64") * 100).round(2).astype(str) + "%"
    return str(out.to_markdown(index=False))


def percent(frame: pd.DataFrame) -> pd.DataFrame:
    out = frame.copy()
    for column in out.columns:
        if column.startswith(("nMAE", "nRMSE", "nBias", "skill")):
            out[column] = (out[column].astype("float64") * 100).map(lambda v: "" if pd.isna(v) else f"{v:.2f}%")
    return out


def markdown(frame: pd.DataFrame) -> str:
    return str(percent(frame).to_markdown(index=False))
