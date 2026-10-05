"""Persistent columnar FeatureSnapshot backend (Polars).

This is the CORRECTED accelerated design for 2.9, contrasting with the 2.8 prefilter
benchmark's list-of-dicts-per-call antipattern (measured, and confirmed slower, in
tools/bench_prefilter.py). Here, one Polars DataFrame is built ONCE per Snapshot
(`PolarsSnapshot.__init__`), and every query method reuses `self._frame` -- never
rebuilt per call. Only import this module when Polars is already importable (see
backend/accel/__init__.py::has_polars); never import it from a core stdlib module.
Standalone mode must keep functioning with this module absent entirely.
"""
from __future__ import annotations

from typing import Any

import polars as pl

from ..feature_snapshot import FEATURE_REGISTRY, Snapshot


class PolarsSnapshot:
    """One persistent DataFrame per Snapshot. Every method below reuses it; none
    reconstructs it. Missing values stay Polars null -- never filled to 0/""/False,
    matching the "missing is not zero" contract the stdlib snapshot also honors."""

    def __init__(self, snapshot: Snapshot):
        self.snapshot = snapshot
        columns: dict[str, list[Any]] = {"symbol": [row.symbol for row in snapshot.rows]}
        for feature_id in FEATURE_REGISTRY:
            columns[feature_id] = [row.get(feature_id) for row in snapshot.rows]
        self._frame = pl.DataFrame(columns, strict=False)

    @property
    def frame(self) -> pl.DataFrame:
        return self._frame

    def sort(self, by: str | list[str], descending: bool | list[bool] = True) -> pl.DataFrame:
        keys = by if isinstance(by, list) else [by]
        desc = descending if isinstance(descending, list) else [descending] * len(keys)
        # symbol ascending is always the final deterministic tie-break
        return self._frame.sort(keys + ["symbol"], descending=desc + [False], nulls_last=True)

    def groupby(self, field: str, value_field: str) -> dict[str, dict[str, Any]]:
        grouped = (
            self._frame.filter(pl.col(field).is_not_null() & pl.col(value_field).is_not_null())
            .group_by(field)
            .agg([pl.len().alias("count"), pl.col(value_field).mean().alias("mean"),
                  (pl.col(value_field) > 0).cast(pl.Float64).mean().alias("breadth")])
        )
        return {
            row[field]: {"count": row["count"], "mean": round(row["mean"], 6), "breadth": round(row["breadth"], 4)}
            for row in grouped.iter_rows(named=True)
        }

    def filter_gt_then_sort(self, filter_field: str, threshold: float, sort_field: str) -> pl.DataFrame:
        """`self.frame.filter(pl.col(filter_field) > threshold).sort(sort_field, ...)` --
        exists so callers outside backend/accel/ (e.g. tools/bench_feature_snapshot.py)
        never need to `import polars` themselves just to build one `pl.Expr`."""
        return self._frame.filter(pl.col(filter_field) > threshold).sort(sort_field, descending=True, nulls_last=True)

    def project(self, frame: pl.DataFrame, fields: list[str] | None, limit: int | None = None) -> list[dict[str, Any]]:
        limited = frame.head(limit) if limit is not None else frame
        if fields is not None:
            columns = ["symbol"] + [f for f in fields if f != "symbol"]
            limited = limited.select(columns)
        return limited.to_dicts()
