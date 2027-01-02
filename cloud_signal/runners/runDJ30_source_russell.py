"""Build the Dow Jones 30 scan from the latest Russell 1000 results.

    python -m cloud_signal.runners.runDJ30_source_russell
"""

import logging

from cloud_signal.runners._bootstrap import (
    ensure_repo_root,
    setup_runner_logging,
    timed_runner_main,
)
from cloud_signal.sector_pages import dj30_from_russell

logger = logging.getLogger(__name__)


@timed_runner_main
def main():
    dj30_from_russell()


if __name__ == "__main__":
    ensure_repo_root()
    setup_runner_logging(__name__)
    main()
