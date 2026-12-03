import io
import logging
from pathlib import Path

import pandas as pd
import requests

logger = logging.getLogger(__name__)

_WIKIPEDIA_HEADERS = {
    "User-Agent": (
        "CloudSignal/0.1 "
        "(https://github.com/harryguiacorn/Ichimoku-Cloud-Signal-Python)"
    )
}


def read_wikipedia_tables(url, cache_path, match=""):
    logger.info("Reading symbols from source: %s", url)
    try:
        response = requests.get(
            url, headers=_WIKIPEDIA_HEADERS, timeout=10
        )
        response.raise_for_status()
    except requests.HTTPError as error:
        if error.response is None or error.response.status_code != 429:
            raise

        try:
            cached_symbols = pd.read_csv(cache_path)
        except FileNotFoundError:
            raise RuntimeError(
                "Wikipedia rate-limited the request and no cached symbol "
                f"list exists at {cache_path}"
            ) from error

        if not {"symbol", "name"}.issubset(cached_symbols.columns):
            raise RuntimeError(
                "Cached symbol list must contain 'symbol' and 'name' "
                f"columns: {cache_path}"
            ) from error
        if cached_symbols.empty:
            raise RuntimeError(
                f"Cached symbol list is empty: {cache_path}"
            ) from error

        logger.warning(
            "Wikipedia rate-limited the request; using cached symbols from "
            "%s (%s symbols)",
            Path(cache_path),
            len(cached_symbols),
        )
        return [cached_symbols], True

    html = io.StringIO(response.text)
    tables = (
        pd.read_html(html, match=match)
        if match
        else pd.read_html(html)
    )
    logger.info("Total tables read: %s", len(tables))
    return tables, False
