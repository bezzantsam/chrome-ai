"""Acceptance tests do not open a network socket."""

from __future__ import annotations

import socket

import pytest


@pytest.fixture(autouse=True)
def refuse_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _refuse(self, *args, **kwargs):
        raise OSError("network_refused_for_source_binding_acceptance")

    monkeypatch.setattr(socket.socket, "connect", _refuse)
