"""Phase 0 smoke test: the package and all subpackages import."""

import importlib

import pytest

import accessagent

SUBPACKAGES = ["agents", "crawler", "llm", "report", "api"]


def test_version_is_set() -> None:
    assert isinstance(accessagent.__version__, str)
    assert accessagent.__version__


@pytest.mark.parametrize("name", SUBPACKAGES)
def test_subpackage_imports(name: str) -> None:
    module = importlib.import_module(f"accessagent.{name}")
    assert module.__doc__, f"accessagent.{name} should have a module docstring"
