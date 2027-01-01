"""AddressBook lookups (no real DNS)."""

import socket

import pytest

from circadiand import addresses
from circadiand.addresses import AddressBook
from circadiand.config import Config

from .conftest import FakeMethod, make_host

V4 = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.10", 0))
V6 = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::10", 0, 0, 0))


def _config(address):
    host = make_host("nas", [FakeMethod("wol", "nas", up=True)])
    host.address = address
    return Config(hosts={"nas": host}, power={})


@pytest.mark.parametrize("address", ["192.0.2.1", "2001:db8::1", None])
def test_literal_or_missing_address_needs_no_lookup(monkeypatch, address):
    monkeypatch.setattr(addresses.socket, "getaddrinfo", lambda *a, **k: pytest.fail("looked up"))
    book = AddressBook(_config(address))
    book.refresh()
    assert book.get(address) == address


def test_name_resolves_preferring_ipv4(monkeypatch):
    monkeypatch.setattr(addresses.socket, "getaddrinfo", lambda *a, **k: [V6, V4])
    book = AddressBook(_config("nas.example"))
    assert book.get("nas.example") is None
    book.refresh()
    assert book.get("nas.example") == "192.0.2.10"


def test_failed_lookup_keeps_last_answer(monkeypatch):
    monkeypatch.setattr(addresses.socket, "getaddrinfo", lambda *a, **k: [V4])
    book = AddressBook(_config("nas.example"))
    book.refresh()

    def fail(*args, **kwargs):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(addresses.socket, "getaddrinfo", fail)
    book.refresh()
    assert book.get("nas.example") == "192.0.2.10"
