"""Capability detection for the optional accelerated backend (2.8).

Nothing here ever `pip install`s anything. It only checks whether Polars,
NumPy, Numba and vectorbt are already importable in the running interpreter
(true in the algotds conda environment, false in a bare stdlib environment),
and exposes that as a simple flag every accelerated module can branch on.
Every caller must have a working stdlib fallback for when this is False —
see backend/feature_store.py for the pattern.
"""
from __future__ import annotations

from functools import lru_cache


@lru_cache(maxsize=1)
def has_polars() -> bool:
    try:
        import polars  # noqa: F401
    except ImportError:
        return False
    return True


@lru_cache(maxsize=1)
def has_numpy() -> bool:
    try:
        import numpy  # noqa: F401
    except ImportError:
        return False
    return True


@lru_cache(maxsize=1)
def has_numba() -> bool:
    try:
        import numba  # noqa: F401
    except ImportError:
        return False
    return True


@lru_cache(maxsize=1)
def has_vectorbt() -> bool:
    try:
        import vectorbt  # noqa: F401
    except ImportError:
        return False
    return True


def capability_report() -> dict:
    return {
        "polars": has_polars(), "numpy": has_numpy(), "numba": has_numba(), "vectorbt": has_vectorbt(),
        "note": "detected only, never installed by this app; vectorbt is for research/setup_event_study.py only, never the live hot loop",
    }
