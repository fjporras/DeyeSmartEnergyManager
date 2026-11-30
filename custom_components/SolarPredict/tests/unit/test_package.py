"""Smoke tests for the solarpredict package itself."""

import re

import solarpredict


def test_package_imports() -> None:
    """The package imports and exposes version information."""
    assert solarpredict.__version__


def test_version_format_is_semver() -> None:
    """Version follows MAJOR.MINOR.PATCH."""
    assert re.fullmatch(r"\d+\.\d+\.\d+", solarpredict.__version__)
