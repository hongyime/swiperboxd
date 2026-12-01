from pathlib import Path

import pytest
from bs4 import BeautifulSoup

import src.api.app as app_module
from src.api.cron import _decrypt_user_session
from src.api.providers.letterboxd import (
    _extract_film_slugs,
    _parse_member_count,
    extract_slugs_from_rss,
)
from src.api.proxy_manager import ProxyManager
from src.api.security import encrypt_session_cookie
from src.api.store import _movie_needs_backfill, normalize_movie_record

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("1.2M", 1_200_000),
        ("45K", 45_000),
        ("1,234", 1_234),
        ("\xa01,234", 1_234),
        ("1.9", 1),
        ("", 0),
        ("not-a-number", 0),
        ("1.2B", 0),
        ("-5", -5),
    ],
)
def test_parse_member_count(text, expected):
    assert _parse_member_count(text) == expected


def test_extract_slugs_from_rss_keeps_order_and_dedupes():
    xml = (FIXTURES / "letterboxd_rss.xml").read_text()
    assert extract_slugs_from_rss(xml) == ["dune-part-two", "past_lives", "amelie"]


def test_extract_slugs_from_rss_empty_on_no_film_links():
    assert extract_slugs_from_rss("<rss><item><link>/list/foo/</link></item></rss>") == []


@pytest.mark.parametrize(
    "fixture,expected",
    [
        ("letterboxd_watchlist.html", ["film-react", "film-poster"]),
        ("letterboxd_diary.html", ["film-diary"]),
    ],
)
def test_extract_film_slugs_from_saved_fixtures(fixture, expected):
    html = (FIXTURES / fixture).read_text()
    assert _extract_film_slugs(BeautifulSoup(html, "html.parser")) == expected


def test_extract_film_slugs_generic_fallback_only_when_no_structured_match():
    html = '<a href="/film/fallback-film/">Fallback</a>'
    assert _extract_film_slugs(BeautifulSoup(html, "html.parser")) == ["fallback-film"]


def test_extract_film_slugs_generic_fallback_ignored_when_structured_match_exists():
    html = (
        '<div class="react-component" data-item-slug="structured"></div>'
        '<a href="/film/fallback-film/">Fallback</a>'
    )
    assert _extract_film_slugs(BeautifulSoup(html, "html.parser")) == ["structured"]


def test_extract_film_slugs_dedupes_across_strategies():
    html = (
        '<div data-item-slug="same"></div>'
        '<div data-film-slug="same"></div>'
        '<td class="td-film-details"><a href="/film/same/"></a></td>'
    )
    assert _extract_film_slugs(BeautifulSoup(html, "html.parser")) == ["same"]


def test_normalize_movie_record_tolerates_bad_types_and_is_idempotent():
    raw = {
        "slug": "film-a",
        "rating": "4.5",
        "popularity": "12",
        "genres": "not-a-list",
        "cast": None,
        "synopsis": None,
        "unknown": "preserved",
    }
    first = normalize_movie_record(raw)
    assert first["rating"] == 4.5
    assert first["popularity"] == 12
    assert first["genres"] == []
    assert first["cast"] == []
    assert first["synopsis"] == ""
    assert first["unknown"] == "preserved"
    assert normalize_movie_record(first) == first


@pytest.mark.parametrize("rating", [None, "bad", ""])
def test_normalize_movie_record_defaults_bad_rating(rating):
    assert normalize_movie_record({"slug": "x", "rating": rating})["rating"] == 0.0


def test_movie_needs_backfill_modes():
    core_complete = {
        "slug": "film-a",
        "title": "Film A",
        "poster_url": "https://example.test/a.jpg",
        "lb_film_id": "123",
        "genres": ["Drama"],
        "cast": ["Actor"],
        "synopsis": "A synopsis",
        "director": "Director",
        "year": 2024,
        "rating": 4.5,
    }
    assert _movie_needs_backfill(core_complete, "core") is False
    assert _movie_needs_backfill(core_complete, "full") is False
    assert _movie_needs_backfill({"slug": "film-a"}, "core") is True
    for key in ("synopsis", "director", "year", "genres", "cast", "rating"):
        incomplete = dict(core_complete)
        incomplete[key] = None if key in ("synopsis", "director", "year", "rating") else []
        assert _movie_needs_backfill(incomplete, "full") is True


@pytest.mark.parametrize(
    "profile,movie,expected",
    [
        ("gold-standard", {"rating": 4.5, "popularity": 999}, True),
        ("gold-standard", {"rating": 4.4, "popularity": 1}, False),
        ("hidden-gems", {"rating": 4.0, "popularity": 50}, True),
        ("hidden-gems", {"rating": 4.0, "popularity": 51}, False),
        ("fresh-picks", {"rating": "bad", "popularity": 1}, False),
    ],
)
def test_matches_profile(profile, movie, expected):
    assert app_module._matches_profile(profile, movie) is expected


def test_decrypt_user_session_reads_json_and_legacy_blob(monkeypatch):
    master_key = "test-master-key-32-bytes-padding!"
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", master_key)
    assert _decrypt_user_session(encrypt_session_cookie('{"c":"cookie"}', master_key)) == "cookie"
    assert _decrypt_user_session(encrypt_session_cookie("legacy-cookie", master_key)) == "legacy-cookie"
    assert _decrypt_user_session("garbage") is None


class _Response:
    def __init__(self, status_code, text="", headers=None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}


def test_extract_username_from_cookie_prefers_data_owner():
    html = '<body class="signed-in" data-owner="alice"></body>'
    assert app_module._extract_username_from_cookie("cookie", fetch=lambda *_a, **_k: _Response(200, html)) == "alice"


def test_extract_username_from_cookie_rejects_sign_in_redirect():
    response = _Response(302, headers={"location": "https://letterboxd.com/sign-in/"})
    assert app_module._extract_username_from_cookie("cookie", fetch=lambda *_a, **_k: response) is None


class _FakeWebShare:
    def get_proxy_url(self):
        return "http://proxy.test"

    def record_failure(self):
        pass


class _FakeScrapeDo:
    has_active = True

    def next_token(self):
        return "token"

    def build_url(self, token, target_url):
        return f"http://scrape.test/?token={token}&url={target_url}"


def _manager():
    manager = ProxyManager()
    manager._webshare = _FakeWebShare()
    manager._scrape_do = _FakeScrapeDo()
    return manager


def test_iter_tiers_orders_all_four_tiers_and_ends_with_direct():
    tiers = _manager().iter_tiers("https://letterboxd.com/films/", session_cookie="cookie")
    assert [name for name, _ in tiers] == ["cookie", "webshare", "scrape_do", "direct"]
    assert tiers[0][1]["cookies"]["letterboxd.user.CURRENT"] == "cookie"
    assert "scrape_do_url" in tiers[2][1]
    assert tiers[3][1] == {}


def test_iter_tiers_omits_cookie_tier_without_cookie():
    tiers = _manager().iter_tiers("https://letterboxd.com/films/")
    assert [name for name, _ in tiers] == ["webshare", "scrape_do", "direct"]


def test_iter_tiers_always_returns_direct_when_every_tier_is_circuit_open():
    manager = _manager()
    for tier in ("cookie", "webshare", "scrape_do"):
        for _ in range(manager._SKIP_THRESHOLD):
            manager.record_failure_for(tier)
    assert [name for name, _ in manager.iter_tiers("https://letterboxd.com/", "cookie")] == ["direct"]
