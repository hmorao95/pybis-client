"""This module tests :mod:`pybis` itself: the version and the public names."""

from __future__ import annotations  # For postponed evaluation of annotations

from pathlib import Path  # For the repository root
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pybis  # For the version and the public names

if TYPE_CHECKING:
    pass


# --------------------------------------------------------------------------- #
# Packaging
# --------------------------------------------------------------------------- #
def test_version_matches_citation() -> None:
    """This function checks that the version in pyproject.toml, CITATION.cff and the README agree."""
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    citation = (root / "CITATION.cff").read_text("utf-8")
    readme = (root / "README.md").read_text("utf-8")
    version = pyproject.split('version = "', 1)[1].split('"', 1)[0]
    assert f'version: "{version}"' in citation
    assert f"(v{version})" in readme


def test_package_version() -> None:
    """This function checks that ``pybis.__version__`` is the version in pyproject.toml."""
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    assert pybis.__version__ == pyproject.split('version = "', 1)[1].split('"', 1)[0]


def test_public_names() -> None:
    """This function checks that every exported name is importable from the package."""
    assert sorted(pybis.__all__) == [
        "Availability",
        "BASE_URL",
        "BIS",
        "BISError",
        "BIS_LIMIT",
        "BULK_FORMATS",
        "BULK_URL",
        "BlockedError",
        "KeySpec",
        "RateLimitError",
        "build_key",
        "main",
        "parse_period",
    ]
    for name in pybis.__all__:
        assert hasattr(pybis, name)
