"""
Unit tests for the SSRF guard that protects every server-side fetch and clone
(docs/design-rag.md section 8.1). Staff type the URLs, the server fetches them,
so a URL that points at an internal service must be refused.
"""
from __future__ import annotations

import ipaddress
import socket

import pytest

from app.services.rag.ingestion.errors import UnsafeURLError
from app.services.rag.ingestion.safe_url import (
    is_blocked_address,
    parse_http_url,
    resolve_host,
    validate_repo_url,
)


def ip(text: str):
    return ipaddress.ip_address(text)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "::1",
        "10.0.0.5",
        "192.168.1.1",
        "172.16.0.1",
        "169.254.169.254",  # cloud metadata service
        "0.0.0.0",
        "100.64.0.1",  # carrier-grade NAT
        "224.0.0.1",
        "::ffff:127.0.0.1",  # IPv4-mapped loopback
        "fe80::1",
    ],
)
def test_internal_addresses_are_blocked(address):
    assert is_blocked_address(ip(address)) is True


@pytest.mark.parametrize("address", ["8.8.8.8", "93.184.216.34", "2606:4700:4700::1111"])
def test_public_addresses_are_allowed(address):
    assert is_blocked_address(ip(address)) is False


def test_trusted_hosts_may_be_private_but_never_loopback_or_metadata():
    assert is_blocked_address(ip("10.0.0.5"), allow_private=True) is False
    assert is_blocked_address(ip("192.168.1.1"), allow_private=True) is False
    assert is_blocked_address(ip("127.0.0.1"), allow_private=True) is True
    assert is_blocked_address(ip("169.254.169.254"), allow_private=True) is True


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/file",
        "file:///etc/passwd",
        "gopher://example.com",
        "http://",
        "https://user:pass@example.com/",
        "https://example.com:notaport/",
        "not a url",
    ],
)
def test_malformed_or_dangerous_urls_are_rejected(url):
    with pytest.raises(UnsafeURLError):
        parse_http_url(url)


def test_a_normal_url_parses():
    parts = parse_http_url("https://example.com/syllabus?x=1")
    assert parts.hostname == "example.com"


def test_repo_urls_must_be_https_on_an_allowed_host():
    allowed = ["git.doit.wisc.edu"]
    validate_repo_url("https://git.doit.wisc.edu/group/project", allowed)
    validate_repo_url("https://GIT.DOIT.WISC.EDU/group/project", allowed)
    with pytest.raises(UnsafeURLError):
        validate_repo_url("http://git.doit.wisc.edu/group/project", allowed)
    with pytest.raises(UnsafeURLError):
        validate_repo_url("https://evil.example.com/group/project", allowed)
    with pytest.raises(UnsafeURLError):
        validate_repo_url("https://git.doit.wisc.edu.evil.com/group/project", allowed)


def fake_lookup(*addresses: str):
    async def lookup(host, port, type=None):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in addresses]

    return lookup


async def test_a_public_hostname_resolves():
    result = await resolve_host("example.com", 443, getaddrinfo=fake_lookup("93.184.216.34"))
    assert result == ["93.184.216.34"]


async def test_one_internal_address_among_public_ones_rejects_the_host():
    lookup = fake_lookup("93.184.216.34", "10.0.0.7")
    with pytest.raises(UnsafeURLError):
        await resolve_host("mixed.example.com", 443, getaddrinfo=lookup)


async def test_a_hostname_resolving_to_loopback_is_rejected():
    with pytest.raises(UnsafeURLError):
        await resolve_host("localtest.example.com", 80, getaddrinfo=fake_lookup("127.0.0.1"))


async def test_ip_literals_are_checked_without_a_lookup():
    async def boom(*args, **kwargs):
        raise AssertionError("no DNS lookup expected for an IP literal")

    assert await resolve_host("8.8.8.8", 80, getaddrinfo=boom) == ["8.8.8.8"]
    with pytest.raises(UnsafeURLError):
        await resolve_host("169.254.169.254", 80, getaddrinfo=boom)
    with pytest.raises(UnsafeURLError):
        await resolve_host("[::1]", 80, getaddrinfo=boom)


async def test_allow_private_lets_a_trusted_internal_git_host_through():
    lookup = fake_lookup("10.1.2.3")
    with pytest.raises(UnsafeURLError):
        await resolve_host("git.internal.example", 443, getaddrinfo=lookup)
    assert await resolve_host(
        "git.internal.example", 443, allow_private=True, getaddrinfo=lookup
    ) == ["10.1.2.3"]


async def test_an_unresolvable_host_is_rejected():
    async def failing(host, port, type=None):
        raise socket.gaierror("no such host")

    with pytest.raises(UnsafeURLError):
        await resolve_host("nope.invalid", 443, getaddrinfo=failing)
