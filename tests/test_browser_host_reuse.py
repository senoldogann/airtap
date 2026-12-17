"""Regression tests for exact host matching and path-aware browser tab reuse."""

from __future__ import annotations

from airtap.os.browser import find_reusable_tab, host_matches, parse_tab_listing, tab_matches_for_reuse


def test_host_matches_requires_exact_host_without_subdomains() -> None:
    assert host_matches("https://mail.google.com/mail/u/0/", "https://www.google.com") is False
    assert host_matches("https://docs.google.com/document/d/1", "google.com") is False
    assert host_matches("https://gemini.google.com/app", "https://www.google.com") is False
    assert host_matches("https://www.google.com/search?q=x", "google.com") is True
    assert host_matches("https://google.com/search?q=x", "https://www.google.com") is True
    assert host_matches("https://mail.google.com/mail/u/0/", "https://mail.google.com") is True


def test_tab_matches_for_reuse_checks_path_and_query_unless_homepage() -> None:
    assert tab_matches_for_reuse("https://github.com/other/repo", "https://github.com/senoldogann/airtap") is False
    assert tab_matches_for_reuse("https://github.com/senoldogann/airtap", "https://github.com/senoldogann/airtap") is True
    assert tab_matches_for_reuse("https://github.com/senoldogann/airtap/", "https://github.com/senoldogann/airtap") is True
    assert tab_matches_for_reuse("https://www.youtube.com/watch?v=123", "https://www.youtube.com") is True
    assert tab_matches_for_reuse("https://www.youtube.com/watch?v=123", "https://www.youtube.com/") is True
    assert tab_matches_for_reuse("https://www.youtube.com/watch?v=123", "https://www.youtube.com/watch?v=456") is False
    assert tab_matches_for_reuse("https://www.youtube.com/watch?v=123", "https://www.youtube.com/?v=123") is False
    assert tab_matches_for_reuse("https://www.youtube.com/watch?v=123", "https://www.youtube.com/#section") is False
    assert tab_matches_for_reuse("https://mail.google.com/mail/u/0/", "https://www.google.com") is False


def test_find_reusable_tab_respects_exact_host_and_target_path() -> None:
    raw = (
        "1\t1\thttps://mail.google.com/mail/u/0/\n"
        "1\t2\thttps://github.com/other/repo\n"
        "1\t3\thttps://github.com/senoldogann/airtap\n"
        "1\t4\thttps://www.youtube.com/watch?v=123\n"
    )
    tabs = parse_tab_listing(raw)

    assert find_reusable_tab(tabs, "https://www.google.com") is None
    assert find_reusable_tab(tabs, "https://github.com/senoldogann/airtap") == (1, 3, "https://github.com/senoldogann/airtap")
    assert find_reusable_tab(tabs, "https://github.com/senoldogann/other") is None
    assert find_reusable_tab(tabs, "https://github.com") == (1, 2, "https://github.com/other/repo")
    assert find_reusable_tab(tabs, "https://www.youtube.com") == (1, 4, "https://www.youtube.com/watch?v=123")
