import importlib.util
import pytest


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "requires_scipy: test needs scipy (skipped when scipy is not installed)",
    )
    config.addinivalue_line(
        "markers",
        "requires_tree_sitter: test needs tree-sitter (skipped when it is not installed)",
    )


def pytest_collection_modifyitems(config, items):
    scipy_missing = importlib.util.find_spec("scipy") is None
    tree_sitter_missing = (
        importlib.util.find_spec("tree_sitter") is None
        or importlib.util.find_spec("tree_sitter_language_pack") is None
    )
    if not scipy_missing and not tree_sitter_missing:
        return
    scipy_skip = pytest.mark.skip(reason="requires scipy (not installed)")
    tree_sitter_skip = pytest.mark.skip(reason="requires tree-sitter (not installed)")
    for item in items:
        if scipy_missing and "requires_scipy" in item.keywords:
            item.add_marker(scipy_skip)
        if tree_sitter_missing and "requires_tree_sitter" in item.keywords:
            item.add_marker(tree_sitter_skip)
