import argparse
import logging
import os
import sys
from collections.abc import Iterable
from datetime import UTC, datetime

from cloud_signal.mvc.controllers.EmailDigestController import (
    create_email_digest_controller,
)
from cloud_signal.pipeline import IncompleteScanError
from cloud_signal.runners._bootstrap import (
    ensure_repo_root,
    setup_runner_logging,
)
from cloud_signal.runners.market_registry import get_market_configs
from cloud_signal.runners.run_market import run_market

logger = logging.getLogger(__name__)


def main(
    markets: Iterable[str] | None = None,
    send_digest: bool | None = None,
) -> None:
    """Run enabled market runners, optionally limited to selected names."""
    configured_markets = get_market_configs()
    if markets is not None:
        requested = {name.casefold() for name in markets}
        known = {
            market["name"].casefold(): market["name"]
            for market in configured_markets
        }
        unknown = requested - known.keys()
        if unknown:
            raise ValueError(
                f"Unknown market(s): {', '.join(sorted(unknown))}"
            )
        configured_markets = [
            market
            for market in configured_markets
            if market["name"].casefold() in requested
        ]

    # Markets share symbols (the Russell 1000 contains the S&P 500, Dow and
    # most of the Nasdaq 100): bars fetched earlier in this run are reused.
    os.environ.setdefault(
        "CLOUD_SIGNAL_RUN_STARTED_AT", datetime.now(UTC).isoformat()
    )
    failures = []
    for market in configured_markets:
        # Disabled markets run only when named explicitly.
        if markets is None and not market.get("enabled", True):
            continue
        logger.info("Starting runner for %s", market["name"])
        try:
            run_market(market["name"])
        except IncompleteScanError as error:
            logger.error("%s", error)
            failures.append(market["name"])
        except Exception:
            # One broken market must not stop the markets after it.
            logger.exception("Market %s failed", market["name"])
            failures.append(market["name"])

    logger.info("Selected market runners completed.")
    if send_digest is None:
        send_digest = markets is None
    if send_digest:
        _send_digest()
    if failures:
        raise IncompleteScanError(
            f"Failed or incomplete scans: {', '.join(failures)}"
        )


def _send_digest() -> None:
    controller = create_email_digest_controller()
    result = controller.send_digest()
    logger.info(
        "Email digest completed: %s matches, %s Kit broadcasts scheduled, %s already scheduled",
        result["matches"],
        result["scheduled"],
        result["skipped"],
    )


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run enabled market scans from the registry."
    )
    parser.add_argument(
        "--markets",
        nargs="+",
        help="Optional market names; by default, run all enabled markets.",
    )
    parser.add_argument(
        "--send-digest",
        action="store_true",
        default=None,
        help="Send the email digest after the selected scans.",
    )
    args = parser.parse_args(argv)
    ensure_repo_root()
    setup_runner_logging("main")
    try:
        main(args.markets, send_digest=args.send_digest)
    except IncompleteScanError as error:
        # Outputs of the other markets are written; fail so the gap shows.
        print(f"::error::{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(cli())
