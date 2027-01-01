import pytest

from cloud_signal.pipeline import forget_run_signals


@pytest.fixture(autouse=True)
def new_run():
    """Every test starts like a run of its own, without another one's signals."""
    forget_run_signals()
