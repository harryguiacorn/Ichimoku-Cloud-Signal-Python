"""Hourly bars that Yahoo leaves out for GitHub's servers, added from a file.

Yahoo answers GitHub's servers without most hourly bars of 10-15 July 2026,
but sends them to other computers. A patch file made on such a computer

    python -m cloud_signal.patches --markets DJ30 HSI \\
        --start 2026-07-08 --end 2026-07-18 --out patches/1h.parquet

is kept in the private R2 bucket (``patches/1h.parquet``). The workflows
download it to ``CLOUD_SIGNAL_PATCH_DIR``, and the scans merge its bars.

A patch should start and end on days that are complete: the bars both sides
have show whether a split has changed the prices since the patch was made.
"""

from __future__ import annotations

import argparse
import functools
import logging
import os
import sys
from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)

DIRECTORY_VARIABLE = "CLOUD_SIGNAL_PATCH_DIR"
PRICES = ["Open", "High", "Low", "Close"]
COLUMNS = ["Symbol", "Datetime", *PRICES, "Volume"]
MIN_COMMON_BARS = 5


@functools.lru_cache(maxsize=4)
def _read(path: Path, modified: int) -> dict[str, pd.DataFrame]:
    table = pd.read_parquet(path)
    return {
        str(symbol): bars.set_index("Datetime")[[*PRICES, "Volume"]].sort_index()
        for symbol, bars in table.groupby("Symbol", observed=True)
    }


def _load(interval: str) -> dict[str, pd.DataFrame]:
    directory = os.getenv(DIRECTORY_VARIABLE, "").strip()
    path = Path(directory) / f"{interval}.parquet"
    if not directory or not path.is_file():
        return {}
    try:
        return _read(path, path.stat().st_mtime_ns)
    except Exception:  # noqa: BLE001 - a bad patch must not stop the scans
        logger.exception("Could not read the patch file %s", path)
        return {}


def apply_patch(symbol: str, interval: str, data: pd.DataFrame) -> pd.DataFrame:
    """``data`` with the symbol's patch bars; the same object if none apply."""
    patch = _load(interval).get(symbol)
    if patch is None or data is None or data.empty:
        return data
    # Never extend the history: only fill in between its first and last bar.
    patch = patch.loc[(patch.index > data.index.min()) & (patch.index < data.index.max())]
    common = patch.index.intersection(data.index)
    if len(common) < MIN_COMMON_BARS:
        return data
    ratios = data.loc[common, "Close"] / patch.loc[common, "Close"]
    ratio = float(ratios.median())
    if abs(ratio - 1) > 1e-3:  # a split since the patch was made
        patch = patch.assign(
            **{name: patch[name] * ratio for name in PRICES},
            Volume=patch["Volume"] / ratio,
        )
    patched = pd.concat([data, patch.reindex(columns=data.columns)])
    patched = patched.loc[~patched.index.duplicated(keep="last")].sort_index()
    patched.index.name = data.index.name
    return patched


def create(markets, start: str, end: str, out: Path) -> int:
    """Download the bars from ``start`` up to ``end`` and add them to ``out``."""
    from cloud_signal import pipeline
    from cloud_signal.mvc.core.DataPandasMVC import Model
    from cloud_signal.providers import read_symbols

    symbols: dict[str, None] = {}
    for name in markets:
        spec = pipeline.get_market(name)
        if spec.provider != "yahoo":
            raise ValueError(f"{name}: patches are for Yahoo markets only")
        symbols.update(dict.fromkeys(read_symbols(spec.asset_list)))
    frames = Model(interval="1h").download_window(list(symbols), start, end, "1h")
    parts = [
        frame.rename_axis("Datetime").reset_index().assign(Symbol=symbol)[COLUMNS]
        for symbol, frame in frames.items()
    ]
    if out.is_file():
        parts.insert(0, pd.read_parquet(out).astype({"Symbol": str}))
    if not parts:
        return 0
    table = pd.concat(parts, ignore_index=True)
    table["Volume"] = table["Volume"].astype("float64")
    table = table.drop_duplicates(["Symbol", "Datetime"], keep="last")
    table = table.sort_values(["Symbol", "Datetime"], ignore_index=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    table.to_parquet(out, index=False, compression="zstd")
    missing = sorted(symbols.keys() - frames.keys())
    print(f"{out}: {len(table)} bars of {table['Symbol'].nunique()} symbols")
    if missing:
        print(f"Nothing for {len(missing)}: {', '.join(missing)}. Run it again to retry.")
    return len(frames)


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--markets", nargs="+", required=True, help="e.g. DJ30 HSI")
    parser.add_argument("--start", required=True, help="First day, e.g. 2026-07-08")
    parser.add_argument("--end", required=True, help="Day after the last one")
    parser.add_argument("--out", type=Path, required=True, help="Patch file; added to if it exists")
    args = parser.parse_args(argv)
    return 0 if create(args.markets, args.start, args.end, args.out) else 1


if __name__ == "__main__":
    sys.exit(cli())
