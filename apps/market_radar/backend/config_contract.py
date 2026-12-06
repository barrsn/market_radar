"""Validation for the hand-editable configuration under `configs/`.

`schemas/` already covers the wire contracts (scan request/result, bars, handoff), but
nothing validated the files the app actually boots from. A typo in `configs/app.json`
surfaced as a KeyError deep inside a provider or scan, at the worst possible moment; an
out-of-range value (say `max_workers: 0`, or a `stale_bars_tolerance` for a timeframe
that does not exist) surfaced as silently wrong behaviour rather than an error at all.

This module states, once, what a valid config is: which keys must exist, their types,
and the range each value must fall in. It is deliberately plain-stdlib and data-driven
rather than a schema library -- the point is that `tools/validate_configs.py`, the test
suite and `AppContext` can all apply exactly the same rules.

Bounds here are operational limits, not preferences: an upper bound exists where
exceeding it would hammer a provider, exhaust the machine, or break a documented
provider cap (see `PROVIDER_CAPABILITIES` in backend/server.py).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from .market_calendar import TIMEFRAME_SECONDS


class ConfigError(ValueError):
    """Raised with every problem found, not just the first -- a config with three
    mistakes should take one fix cycle, not three."""


# (key path, type, minimum, maximum). None means unbounded on that side.
APP_NUMERIC_BOUNDS: tuple[tuple[tuple[str, ...], type, float | None, float | None], ...] = (
    (("app", "port"), int, 1024, 65535),
    (("provider", "cache_ttl_seconds"), int, 0, 86400),
    (("provider", "timeout_seconds"), (int, float), 1, 120),
    (("provider", "retries"), int, 0, 10),
    (("provider", "rate_limit_per_minute"), int, 1, 6000),
    (("provider", "batch_rate_limit_per_minute"), int, 1, 6000),
    (("provider", "batch_workers"), int, 1, 64),
    # Yahoo accepts ~1,000 symbols per quote request in practice; above that the request
    # is rejected outright rather than truncated.
    (("provider", "batch_size"), int, 1, 1000),
    (("universe", "timeout_seconds"), (int, float), 1, 120),
    (("universe", "cache_ttl_seconds"), int, 0, 604800),
    (("scanner", "max_workers"), int, 1, 64),
    (("scanner", "max_direct_symbols"), int, 1, 100000),
    (("scanner", "max_local_symbols"), int, 1, 100000),
    (("scanner", "scan_deadline_seconds"), (int, float), 5, 3600),
    (("scanner", "symbol_timeout_seconds"), (int, float), 1, 600),
    (("scanner", "max_in_memory_scans"), int, 1, 1000),
    (("scanner", "local_scan_deadline_seconds"), (int, float), 5, 3600),
    # Scan history rows kept; each full result is ~85 KB, so this bounds the database.
    (("scanner", "max_stored_scans"), int, 10, 1_000_000),
)

APP_REQUIRED_STRINGS: tuple[tuple[str, ...], ...] = (
    ("app", "name"), ("app", "host"), ("app", "default_setup"), ("app", "default_universe"),
)

# Research-only guarantees. These are not preferences that a config may flip: the whole
# application (AGENTS.md, the release contract, the UI banner) asserts them.
APP_REQUIRED_FALSE: tuple[tuple[str, ...], ...] = (("app", "order_execution"),)
APP_REQUIRED_TRUE: tuple[tuple[str, ...], ...] = (("app", "research_only"),)

UNIVERSE_SOURCES = {"inline", "file", "nasdaq_trader_us"}


# provider.close_history_enabled (default true): the whole-market daily-close tier that
# backs RS features; ~640 batched Yahoo requests once per completed session.
APP_OPTIONAL_BOOLEANS: tuple[tuple[str, ...], ...] = (("provider", "close_history_enabled"),)


def _walk(config: dict[str, Any], path: tuple[str, ...]) -> Any:
    node: Any = config
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def _label(path: Iterable[str]) -> str:
    return ".".join(path)


def validate_app_config(config: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    for section in ("app", "provider", "universe", "scanner"):
        if not isinstance(config.get(section), dict):
            errors.append(f"app.json: missing or non-object section {section!r}")
    if errors:
        return errors  # nothing below can be checked meaningfully

    for path, types, low, high in APP_NUMERIC_BOUNDS:
        value = _walk(config, path)
        if value is None:
            errors.append(f"app.json: missing {_label(path)}")
            continue
        if isinstance(value, bool) or not isinstance(value, types):
            errors.append(f"app.json: {_label(path)} must be {getattr(types, '__name__', 'a number')}, got {value!r}")
            continue
        if low is not None and value < low:
            errors.append(f"app.json: {_label(path)} must be >= {low}, got {value}")
        if high is not None and value > high:
            errors.append(f"app.json: {_label(path)} must be <= {high}, got {value}")

    # Optional booleans: absent means the documented default, present must be a real bool.
    for path in APP_OPTIONAL_BOOLEANS:
        value = _walk(config, path)
        if value is not None and not isinstance(value, bool):
            errors.append(f"app.json: {_label(path)} must be true or false, got {value!r}")

    for path in APP_REQUIRED_STRINGS:
        value = _walk(config, path)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"app.json: {_label(path)} must be a non-empty string")

    for path in APP_REQUIRED_FALSE:
        if _walk(config, path) is not False:
            errors.append(f"app.json: {_label(path)} must be false -- this build is research-only and cannot execute orders")
    for path in APP_REQUIRED_TRUE:
        if _walk(config, path) is not True:
            errors.append(f"app.json: {_label(path)} must be true -- this build is research-only")

    quote_types = _walk(config, ("scanner", "allowed_quote_types"))
    if not isinstance(quote_types, list) or not quote_types or not all(isinstance(item, str) and item.isupper() for item in quote_types):
        errors.append("app.json: scanner.allowed_quote_types must be a non-empty list of upper-case strings")

    tolerance = _walk(config, ("scanner", "stale_bars_tolerance"))
    if not isinstance(tolerance, dict) or not tolerance:
        errors.append("app.json: scanner.stale_bars_tolerance must be a non-empty object")
    else:
        for timeframe, bars in tolerance.items():
            if timeframe not in TIMEFRAME_SECONDS:
                errors.append(f"app.json: scanner.stale_bars_tolerance has unknown timeframe {timeframe!r}; known: {sorted(TIMEFRAME_SECONDS)}")
            if isinstance(bars, bool) or not isinstance(bars, int) or bars < 0 or bars > 100:
                errors.append(f"app.json: scanner.stale_bars_tolerance[{timeframe!r}] must be an int in 0..100, got {bars!r}")

    # A batch sweep that outruns its own rate limit just queues up behind it.
    batch_workers = _walk(config, ("provider", "batch_workers"))
    batch_rate = _walk(config, ("provider", "batch_rate_limit_per_minute"))
    if isinstance(batch_workers, int) and isinstance(batch_rate, int) and batch_workers > batch_rate:
        errors.append(f"app.json: provider.batch_workers ({batch_workers}) exceeds provider.batch_rate_limit_per_minute ({batch_rate})")
    return errors


def validate_universe_config(config: dict[str, Any], app_root: Path | None = None) -> list[str]:
    errors: list[str] = []
    universes = config.get("universes")
    if not isinstance(universes, list) or not universes:
        return ["universes.json: 'universes' must be a non-empty list"]

    seen: set[str] = set()
    for index, universe in enumerate(universes):
        where = f"universes.json[{index}]"
        if not isinstance(universe, dict):
            errors.append(f"{where}: must be an object")
            continue
        universe_id = universe.get("universe_id")
        if not isinstance(universe_id, str) or not universe_id:
            errors.append(f"{where}: universe_id must be a non-empty string")
        elif universe_id in seen:
            errors.append(f"{where}: duplicate universe_id {universe_id!r}")
        else:
            seen.add(universe_id)
            where = f"universes.json[{universe_id}]"

        for field in ("display_name", "description"):
            if not isinstance(universe.get(field), str) or not universe[field].strip():
                errors.append(f"{where}: {field} must be a non-empty string")
        if not isinstance(universe.get("point_in_time"), bool):
            errors.append(f"{where}: point_in_time must be a boolean -- whether a universe is survivorship-free is never implied")

        source = universe.get("source")
        if source not in UNIVERSE_SOURCES:
            errors.append(f"{where}: source must be one of {sorted(UNIVERSE_SOURCES)}, got {source!r}")
            continue
        if source == "inline":
            symbols = universe.get("symbols")
            if not isinstance(symbols, list) or not symbols:
                errors.append(f"{where}: an inline universe needs a non-empty 'symbols' list")
            elif len(set(symbols)) != len(symbols):
                errors.append(f"{where}: 'symbols' contains duplicates")
            elif not all(isinstance(s, str) and s == s.upper() and s.strip() for s in symbols):
                errors.append(f"{where}: every symbol must be a non-empty upper-case string")
        if source in {"file", "nasdaq_trader_us"}:
            key = "file" if source == "file" else "fallback_file"
            relative = universe.get(key)
            if not isinstance(relative, str) or not relative:
                errors.append(f"{where}: source {source!r} needs a {key!r} path")
            elif app_root is not None and not (app_root / relative).is_file():
                errors.append(f"{where}: {key} {relative!r} does not exist")
    return errors


def validate_column_presets(config: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    columns = config.get("columns")
    if not isinstance(columns, list) or not columns:
        return ["column_presets.json: 'columns' must be a non-empty list"]
    known: set[str] = set()
    for index, column in enumerate(columns):
        if not isinstance(column, dict) or not isinstance(column.get("id"), str) or not column["id"]:
            errors.append(f"column_presets.json: columns[{index}] needs a non-empty string id")
            continue
        if column["id"] in known:
            errors.append(f"column_presets.json: duplicate column id {column['id']!r}")
        known.add(column["id"])
        if not isinstance(column.get("label"), str) or not column["label"].strip():
            errors.append(f"column_presets.json: column {column['id']!r} needs a non-empty label")

    presets = config.get("presets")
    if not isinstance(presets, list) or not presets:
        errors.append("column_presets.json: 'presets' must be a non-empty list")
        return errors
    seen: set[str] = set()
    for index, preset in enumerate(presets):
        where = f"column_presets.json: presets[{index}]"
        if not isinstance(preset, dict):
            errors.append(f"{where} must be an object")
            continue
        preset_id = preset.get("id")
        if not isinstance(preset_id, str) or not preset_id:
            errors.append(f"{where} needs a non-empty string id")
        elif preset_id in seen:
            errors.append(f"{where} duplicate preset id {preset_id!r}")
        else:
            seen.add(preset_id)
            where = f"column_presets.json: preset {preset_id!r}"
        for field in ("display_name", "description"):
            if not isinstance(preset.get(field), str) or not preset[field].strip():
                errors.append(f"{where} needs a non-empty {field}")
        preset_columns = preset.get("columns")
        if not isinstance(preset_columns, list) or not preset_columns:
            errors.append(f"{where} needs a non-empty columns list")
            continue
        unknown = [c for c in preset_columns if c not in known]
        if unknown:
            errors.append(f"{where} references unknown column(s) {unknown}; known: {sorted(known)}")
        if len(set(preset_columns)) != len(preset_columns):
            errors.append(f"{where} lists a column more than once")
    return errors


def validate_configs(app_root: Path) -> list[str]:
    """Every problem across every config file, in one list."""
    names = ("app.json", "universes.json", "column_presets.json")
    errors = [f"configs/{name} is missing" for name in names if not (app_root / "configs" / name).is_file()]
    if errors:
        return errors
    loaded: dict[str, Any] = {}
    for name in names:
        try:
            loaded[name] = json.loads((app_root / "configs" / name).read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"configs/{name} is not valid JSON: {exc}")
    if errors:
        return errors

    app_config = loaded["app.json"]
    universe_config = loaded["universes.json"]
    errors.extend(validate_app_config(app_config))
    errors.extend(validate_universe_config(universe_config, app_root))
    errors.extend(validate_column_presets(loaded["column_presets.json"]))

    default_universe = _walk(app_config, ("app", "default_universe"))
    known = {u.get("universe_id") for u in universe_config.get("universes", []) if isinstance(u, dict)}
    if default_universe and default_universe not in known:
        errors.append(f"app.json: app.default_universe {default_universe!r} is not defined in universes.json (known: {sorted(known)})")

    from .setups import SETUPS  # imported here so a config check never depends on import order

    default_setup = _walk(app_config, ("app", "default_setup"))
    if default_setup and default_setup not in SETUPS:
        errors.append(f"app.json: app.default_setup {default_setup!r} is not a known setup")
    return errors
