import importlib.util
import pytest


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "requires_scipy: test needs scipy (skipped when scipy is not installed)",
    )


def pytest_collection_modifyitems(config, items):
    if importlib.util.find_spec("scipy") is not None:
        return
    skip = pytest.mark.skip(reason="requires scipy (not installed)")
    for item in items:
        if "requires_scipy" in item.keywords:
            item.add_marker(skip)
