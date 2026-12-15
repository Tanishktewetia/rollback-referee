"""Smoke test: every workspace package is installed and importable."""

import importlib

import pytest

PACKAGES = [
    "rr_common",
    "rr_domain",
    "rr_db",
    "rr_telemetry",
    "rr_api",
    "rr_worker",
    "rr_executor",
    "rr_eval",
    "checkout_svc",
    "payments_stub",
]


@pytest.mark.parametrize("name", PACKAGES)
def test_package_imports(name: str) -> None:
    importlib.import_module(name)
