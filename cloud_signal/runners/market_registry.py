"""Read-only view of config/markets.toml as plain dictionaries.

``cloud_signal.pipeline`` is the source of truth; this module keeps the small
dictionary API used by the CLI entry points and tooling.
"""

from __future__ import annotations

from typing import Any

from cloud_signal.pipeline import MarketSpec, load_markets


def _as_dict(spec: MarketSpec) -> dict[str, Any]:
    config = dict(spec.raw)
    config["name"] = spec.name
    config["enabled"] = spec.enabled
    config["timeframes"] = [t.key for t in spec.timeframes]
    return config


def list_market_names() -> list[str]:
    return [spec.name for spec in load_markets()]


def get_market_config(name: str) -> dict[str, Any]:
    for spec in load_markets():
        if spec.name.casefold() == name.casefold():
            return _as_dict(spec)
    raise KeyError(f"Unknown market: {name}")


def get_market_configs(names: list[str] | None = None) -> list[dict[str, Any]]:
    if names is None:
        return [_as_dict(spec) for spec in load_markets()]
    return [get_market_config(name) for name in names]
