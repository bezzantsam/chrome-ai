"""Acceptance fixtures. Required tests do not skip when ignored archives are absent."""

from __future__ import annotations

import socket

import pytest


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "optional_real_archive: compare the committed fixture with the gitignored original archive",
    )


@pytest.fixture(autouse=True)
def refuse_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _refuse(self, *args, **kwargs):
        raise OSError("network_refused_for_vintage_acceptance")

    monkeypatch.setattr(socket.socket, "connect", _refuse)
