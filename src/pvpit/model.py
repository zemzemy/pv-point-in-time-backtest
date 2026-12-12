"""The forecasting model and the two baselines.

LightGBM because day-ahead PV is a tabular problem with strong interactions (irradiance x sun
angle x season) that boosted trees learn from a few months of data, and because it handles the
missing lag features at the start of the archive without imputation. It also has a quantile
objective, which is the next step once bids need a risk margin.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import lightgbm as lgb
import numpy as np
import pandas as pd

from pvpit.features import FEATURE_COLUMNS
from pvpit.seeds import LATEST_CAPACITY_MW

MODEL_NAME = "lightgbm"
BOOSTING_ROUNDS = 400
PARAMS: dict[str, object] = {
    "objective": "regression",
    "learning_rate": 0.04,
    "num_leaves": 31,
    "min_child_samples": 40,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "feature_fraction": 0.8,
    "lambda_l2": 1.0,
    # Bit-for-bit repeatable training: replay parity is a claim about the whole pipeline.
    "seed": 7,
    "deterministic": True,
    "force_row_wise": True,
    "num_threads": 1,
    "verbose": -1,
}


@dataclass(frozen=True)
class ModelSpec:
    """A named variant of the model. Everything that is not overridden is shared, so two specs
    differ only in what their names say."""

    name: str
    overrides: dict[str, object] = field(default_factory=dict)

    @property
    def params(self) -> dict[str, object]:
        return {**PARAMS, **self.overrides}


CHAMPION = ModelSpec(MODEL_NAME)
# Trains on absolute error, the quantity the headline metric measures, instead of squared error.
CHALLENGER = ModelSpec("lightgbm_l1", {"objective": "regression_l1"})


def _matrix(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.loc[:, list(FEATURE_COLUMNS)].astype("float64")


def train(training: pd.DataFrame, spec: ModelSpec = CHAMPION, capacity_mw: float = LATEST_CAPACITY_MW) -> lgb.Booster:
    usable = training[training["nwp_complete"].astype(bool)]
    # Target as a share of installed capacity, so a retrain after capacity grows stays comparable.
    dataset = lgb.Dataset(_matrix(usable), label=usable["label_mw"].astype("float64") / capacity_mw)
    return lgb.train(spec.params, dataset, num_boost_round=BOOSTING_ROUNDS)


def predict(model: lgb.Booster, features: pd.DataFrame, capacity_mw: float = LATEST_CAPACITY_MW) -> pd.Series:
    raw = np.asarray(model.predict(_matrix(features)), dtype="float64") * capacity_mw
    clipped = np.clip(raw, 0.0, capacity_mw)
    # The sun below the horizon for the whole slot is physics, not something to learn.
    clipped[features["cos_zenith"].to_numpy() <= 0.0] = 0.0
    return pd.Series(clipped, index=features.index)


def fallback_chain(features: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """Persistence, then climatology, then zero. Returns (value, which rung produced it)."""
    persistence = features["persistence_mw"].astype("float64")
    climatology = features["climatology_mw"].astype("float64")
    value = persistence.fillna(climatology).fillna(0.0)
    served_by = pd.Series("persistence", index=features.index)
    served_by[persistence.isna()] = "climatology"
    served_by[persistence.isna() & climatology.isna()] = "zero"
    return value, served_by
