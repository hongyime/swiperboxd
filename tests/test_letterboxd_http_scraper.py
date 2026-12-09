"""HTTP scraper behaviour driven by fake transports (no live network)."""

import httpx
import pytest

import src.api.providers.letterboxd as lb
from src.api.providers.letterboxd import HttpLetterboxdScraper, MockLetterboxdScraper


class _Response:
    def __init__(self, status_code=200, text="", headers=None, url="https://letterboxd.com/"):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}
        self.url = url


class _RecordingProxyManager:
    def __init__(self, tiers=()):
        self.tiers = list(tiers)
        self.calls = []
        self.successes = []
        self.failures = []
        self.scrape_do_responses = []

    def iter_tiers(self, url, session_cookie=None):
        self.calls.append((url, session_cookie))
        return list(self.tiers)

    def record_success_for(self, tier):
        self.successes.append(tier)

    def record_failure_for(self, tier):
        self.failures.append(tier)

    def record_scrape_do_response(self, token, status_code):
        self.scrape_do_responses.append((token, status_code))


def _scraper(proxy=None, **kwargs):
    scraper = HttpLetterboxdScraper(base_url="https://letterboxd.com", **kwargs)
    if proxy is not None:
        scraper._proxy_manager = proxy
    return scraper


def _install_client(monkeypatch, responses, calls):
    queue = list(responses)

    class Client:
        def __init__(self, **kwargs):
            calls.append(("init", kwargs))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url, params=None):
            calls.append(("get", url, params))
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    monkeypatch.setattr(lb.httpx, "Client", Client)


def test_init_reads_env_and_sanitises(monkeypatch):
    monkeypatch.delenv("TARGET_PLATFORM_BASE_URL", raising=False)
    monkeypatch.delenv("TARGET_PLATFORM_TIMEOUT_SECONDS", raising=False)
    scraper = HttpLetterboxdScraper()
    assert scraper.base_url == "https://letterboxd.com"
    assert scraper.timeout_seconds == 20.0

    monkeypatch.setenv("TARGET_PLATFORM_TIMEOUT_SECONDS", "0")
    assert HttpLetterboxdScraper().timeout_seconds == 20.0
    monkeypatch.setenv("TARGET_PLATFORM_TIMEOUT_SECONDS", "bad")
    assert HttpLetterboxdScraper().timeout_seconds == 20.0
    monkeypatch.setenv("TARGET_PLATFORM_TIMEOUT_SECONDS", "7")
    assert HttpLetterboxdScraper().timeout_seconds == 7.0
    monkeypatch.setenv("TARGET_PLATFORM_BASE_URL", "https://env.test/")
    assert HttpLetterboxdScraper().base_url == "https://env.test"

    explicit = HttpLetterboxdScraper(base_url="https://x.test/", timeout_seconds=5, session_cookie="s")
    assert explicit.base_url == "https://x.test"
    assert explicit.timeout_seconds == 5
    assert explicit.session_cookie == "s"


def test_fetch_direct_tier_passes_params(monkeypatch):
    proxy = _RecordingProxyManager([("direct", {})])
    response = _Response(text="ok")
    calls = []
    _install_client(monkeypatch, [response], calls)

    result = _scraper(proxy)._fetch("https://letterboxd.com/x", params={"page": 2})

    assert result is response
    assert proxy.successes == ["direct"]
    init_kwargs = calls[0][1]
    assert init_kwargs["follow_redirects"] is True
    assert init_kwargs["timeout"] == 20.0
    assert calls[1] == ("get", "https://letterboxd.com/x", {"page": 2})


def test_fetch_uses_default_cookie_and_cookie_tier(monkeypatch):
    proxy = _RecordingProxyManager([("cookie", {"cookies": {"letterboxd.user.CURRENT": "cookie-1"}})])
    calls = []
    _install_client(monkeypatch, [_Response()], calls)

    _scraper(proxy, session_cookie="cookie-1")._fetch("https://letterboxd.com/x")

    assert proxy.calls == [("https://letterboxd.com/x", "cookie-1")]
    assert calls[0][1]["cookies"] == {"letterboxd.user.CURRENT": "cookie-1"}


def test_fetch_explicit_cookie_overrides_default(monkeypatch):
    proxy = _RecordingProxyManager([("direct", {})])
    _install_client(monkeypatch, [_Response()], [])
    _scraper(proxy, session_cookie="default")._fetch("https://letterboxd.com/x", session_cookie="explicit")
    assert proxy.calls[-1] == ("https://letterboxd.com/x", "explicit")


def test_fetch_retries_rate_limited_tiers(monkeypatch):
    proxy = _RecordingProxyManager([
        ("cookie", {"cookies": {}}),
        ("webshare", {"proxy": "http://p"}),
        ("direct", {}),
    ])
    _install_client(monkeypatch, [_Response(429), _Response(503), _Response(200)], [])

    assert _scraper(proxy)._fetch("https://letterboxd.com/x").status_code == 200
    assert proxy.failures == ["cookie", "webshare"]
    assert proxy.successes == ["direct"]


def test_fetch_raises_when_all_tiers_fail(monkeypatch):
    proxy = _RecordingProxyManager([("direct", {})])
    _install_client(monkeypatch, [_Response(403)], [])

    with pytest.raises(RuntimeError, match="all_tiers_failed"):
        _scraper(proxy)._fetch("https://letterboxd.com/x")
    assert proxy.failures == ["direct"]


def test_fetch_scrape_do_bakes_query_params(monkeypatch):
    proxy = _RecordingProxyManager([
        ("scrape_do", {"scrape_do_url": "http://api.scrape.do/?token=tok&url=x", "scrape_do_token": "tok"}),
    ])
    calls = []
    _install_client(monkeypatch, [_Response()], calls)

    _scraper(proxy)._fetch("https://letterboxd.com/list/", params={"page": 2})

    expected = "http://api.scrape.do/?token=tok&url=https%3A%2F%2Fletterboxd.com%2Flist%2F%3Fpage%3D2"
    assert calls[0][0] == "init"
    assert "scrape_do_url" not in calls[0][1]
    assert calls[1] == ("get", expected, None)
    assert proxy.successes == ["scrape_do"]


def test_fetch_scrape_do_without_params_and_401_fallback(monkeypatch):
    proxy = _RecordingProxyManager([
        ("scrape_do", {"scrape_do_url": "http://api.scrape.do/?token=tok&url=x", "scrape_do_token": "tok"}),
        ("direct", {}),
    ])
    calls = []
    _install_client(monkeypatch, [_Response(401), _Response(200)], calls)

    assert _scraper(proxy)._fetch("https://letterboxd.com/x").status_code == 200
    assert calls[1] == ("get", "http://api.scrape.do/?token=tok&url=x", None)
    assert proxy.scrape_do_responses == [("tok", 401)]
    assert proxy.failures == ["scrape_do"]


@pytest.mark.parametrize("error", [httpx.TimeoutException("t"), httpx.ProxyError("p")])
def test_fetch_retries_transport_errors(monkeypatch, error):
    proxy = _RecordingProxyManager([("direct", {}), ("direct", {})])
    _install_client(monkeypatch, [error, _Response(200)], [])

    assert _scraper(proxy)._fetch("https://letterboxd.com/x").status_code == 200
    assert proxy.failures == ["direct"]
    assert proxy.successes == ["direct"]


def _install_login_client(monkeypatch, page_text, response, cookie=None, calls=None):
    calls = calls if calls is not None else []

    class Cookies:
        def get(self, key, default=None):
            return cookie if key == "letterboxd.session" else default

        def keys(self):
            return ["letterboxd.session"] if cookie else []

    class Client:
        def __init__(self, **kwargs):
            self.cookies = Cookies()
            calls.append(("init", kwargs))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url):
            calls.append(("get", url))
            return _Response(200, page_text)

        def post(self, url, data, headers):
            calls.append(("post", url, data, headers))
            return response

    monkeypatch.setattr(lb.httpx, "Client", Client)
    return calls


def test_login_rejects_missing_csrf(monkeypatch):
    _install_login_client(monkeypatch, "<html></html>", _Response())
    with pytest.raises(RuntimeError, match="csrf_token_missing"):
        _scraper().login("alice", "pw")


def test_login_returns_session_cookie_and_sends_auth_code(monkeypatch):
    calls = _install_login_client(
        monkeypatch,
        '<input name="__csrf" value="csrf123"/><input name="authenticationCode" value="999"/>',
        _Response(302, url="https://letterboxd.com/alice/"),
        cookie="sess",
    )
    assert _scraper().login("alice", "pw") == "sess"
    post = next(call for call in calls if call[0] == "post")
    assert post[2]["__csrf"] == "csrf123"
    assert post[2]["authenticationCode"] == "999"
    assert post[2]["remember"] == "true"


def test_login_without_authentication_code_sends_blank(monkeypatch):
    calls = _install_login_client(
        monkeypatch,
        '<input name="__csrf" value="csrf123"/>',
        _Response(302, url="https://letterboxd.com/alice/"),
        cookie="sess",
    )
    assert _scraper().login("alice", "pw") == "sess"
    post = next(call for call in calls if call[0] == "post")
    assert post[2]["authenticationCode"] == ""


@pytest.mark.parametrize("status", [401, 403, 429])
def test_login_maps_upstream_rejection(monkeypatch, status):
    _install_login_client(monkeypatch, '<input name="__csrf" value="c"/>', _Response(status))
    with pytest.raises(RuntimeError, match="upstream_rejected"):
        _scraper().login("alice", "pw")


@pytest.mark.parametrize(
    "html,hint",
    [
        ('<div class="form-error">Invalid password</div>', "Invalid password"),
        ("<html></html>", "no error element found in page"),
    ],
)
def test_login_reports_wrong_credentials_hint(monkeypatch, html, hint):
    _install_login_client(
        monkeypatch,
        '<input name="__csrf" value="c"/>',
        _Response(200, html, url="https://letterboxd.com/user/login.do"),
    )
    with pytest.raises(RuntimeError, match=hint):
        _scraper().login("alice", "pw")


def test_login_reports_missing_session_on_unexpected_redirect(monkeypatch):
    _install_login_client(
        monkeypatch,
        '<input name="__csrf" value="c"/>',
        _Response(200, url="https://letterboxd.com/elsewhere/"),
    )
    with pytest.raises(RuntimeError, match="session_cookie_missing"):
        _scraper().login("alice", "pw")


def test_pull_watchlist_paginates_until_empty(monkeypatch):
    scraper = _scraper()
    pages = [
        _Response(text='<div data-film-slug="a"></div>'),
        _Response(text='<div data-film-slug="b"></div>'),
        _Response(text="<html></html>"),
    ]
    calls = []
    monkeypatch.setattr(scraper, "_fetch", lambda url, **kw: (calls.append((url, kw)), pages.pop(0))[1])

    assert scraper.pull_watchlist_slugs("cookie", "alice") == {"a", "b"}
    assert calls[0][0] == "https://letterboxd.com/alice/watchlist/"
    assert calls[1][0].endswith("/alice/watchlist/page/2/")


def test_pull_watchlist_stops_when_fetch_fails(monkeypatch):
    scraper = _scraper()
    urls = []

    def fail(url, **kw):
        urls.append(url)
        raise RuntimeError("all_tiers_failed")

    monkeypatch.setattr(scraper, "_fetch", fail)
    assert scraper.pull_watchlist_slugs("cookie") == set()
    assert urls == ["https://letterboxd.com/watchlist/"]


def test_pull_diary_paginates_until_empty(monkeypatch):
    scraper = _scraper()
    pages = [
        _Response(text='<td class="td-film-details"><a href="/film/d/"></a></td>'),
        _Response(text=""),
    ]
    calls = []
    monkeypatch.setattr(scraper, "_fetch", lambda url, **kw: (calls.append((url, kw)), pages.pop(0))[1])

    assert scraper.pull_diary_slugs("cookie", "alice") == {"d"}
    assert calls[0][0] == "https://letterboxd.com/alice/diary/"
    assert calls[1][0].endswith("/alice/diary/page/2/")


def test_pull_rss_diary_returns_slugs(monkeypatch):
    scraper = _scraper()
    monkeypatch.setattr(scraper, "_fetch", lambda url: _Response(text='<a href="/film/x/">x</a>'))
    assert scraper.pull_rss_diary_slugs("alice") == ["x"]


def test_pull_rss_diary_returns_empty_on_error(monkeypatch):
    scraper = _scraper()

    def boom(url):
        raise RuntimeError("no")

    monkeypatch.setattr(scraper, "_fetch", boom)
    assert scraper.pull_rss_diary_slugs("alice") == []


def test_pull_source_rejects_unknown_source():
    with pytest.raises(ValueError, match="Unknown source"):
        _scraper().pull_source_slugs("nope")


def test_pull_source_paginates_and_dedupes(monkeypatch):
    scraper = _scraper()
    pages = [
        _Response(text=(
            '<li class="poster-container"><a href="/film/a/"></a></li>'
            '<li class="poster-container"><a href="/film/a/"></a></li>'
            '<li class="poster-container"><a href="/list/z/"></a></li>'
        )),
        _Response(text='<li class="poster-container"><a href="/film/b/"></a></li>'),
    ]
    calls = []
    monkeypatch.setattr(scraper, "_fetch", lambda url, **kw: (calls.append((url, kw)), pages.pop(0))[1])

    assert scraper.pull_source_slugs("trending", depth_pages=2) == ["a", "b"]
    assert [kw["params"] for _, kw in calls] == [{"page": 1}, {"page": 2}]


def test_pull_source_stops_on_fetch_error(monkeypatch):
    scraper = _scraper()
    calls = []

    def respond(url, **kw):
        calls.append(url)
        if len(calls) == 1:
            return _Response(text='<li class="poster-container"><a href="/film/a/"></a></li>')
        raise RuntimeError("all_tiers_failed")

    monkeypatch.setattr(scraper, "_fetch", respond)
    assert scraper.pull_source_slugs("popular", depth_pages=3) == ["a"]


def test_metadata_reads_json_ld(monkeypatch):
    scraper = _scraper()
    html = (
        '<script type="application/ld+json">'
        '{"name":"Film A","image":"https://img/a.jpg",'
        '"aggregateRating":{"ratingValue":"4.5","ratingCount":"1234"},'
        '"genre":["Drama"],"description":"Plot","actors":[{"name":"Actor A"}]}'
        "</script>"
    )
    monkeypatch.setattr(
        scraper,
        "_fetch",
        lambda url: _Response(text=html, headers={"x-letterboxd-identifier": "42"}),
    )

    movie = scraper.metadata_for_slugs(["film-a"])[0]
    assert (movie.slug, movie.title, movie.poster_url) == ("film-a", "Film A", "https://img/a.jpg")
    assert movie.rating == 4.5
    assert movie.popularity == 1234
    assert movie.genres == ["Drama"]
    assert movie.synopsis == "Plot"
    assert movie.cast == ["Actor A"]
    assert movie.lb_film_id == "42"


def test_metadata_falls_back_to_html(monkeypatch):
    scraper = _scraper()
    html = (
        '<script type="application/ld+json">not json</script>'
        '<h1 class="primaryname">Fallback Title</h1>'
        '<meta property="og:image" content="https://img/f.jpg">'
        '<a href="/genre/Drama/">Drama</a>'
        '<div class="review">Synopsis The plot.</div>'
    )
    monkeypatch.setattr(scraper, "_fetch", lambda url: _Response(text=html))

    movie = scraper.metadata_for_slugs(["film-a"])[0]
    assert movie.title == "Fallback Title"
    assert movie.poster_url == "https://img/f.jpg"
    assert movie.genres == ["Drama"]
    assert movie.synopsis == "The plot."
    assert movie.rating == 0.0
    assert movie.popularity == 0


def test_metadata_handles_string_genre_and_bad_aggregates(monkeypatch):
    scraper = _scraper()
    html = (
        '<script type="application/ld+json">'
        '{"genre":"Comedy","actors":[{"name":"A"},{"nope":1}],'
        '"aggregateRating":{"ratingValue":"4.0","ratingCount":"bad"}}'
        "</script>"
    )
    monkeypatch.setattr(scraper, "_fetch", lambda url: _Response(text=html))

    movie = scraper.metadata_for_slugs(["film-a"])[0]
    assert movie.genres == ["Comedy"]
    assert movie.cast == ["A"]
    assert movie.rating == 4.0
    assert movie.popularity == 0


def test_metadata_skips_slug_on_fetch_failure(monkeypatch):
    scraper = _scraper()

    def boom(url):
        raise RuntimeError("all_tiers_failed")

    monkeypatch.setattr(scraper, "_fetch", boom)
    assert scraper.metadata_for_slugs(["film-a"]) == []


def test_metadata_skips_slug_on_parse_error(monkeypatch):
    scraper = _scraper()
    monkeypatch.setattr(scraper, "_fetch", lambda url: _Response(text="<html></html>"))
    monkeypatch.setattr(lb, "BeautifulSoup", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert scraper.metadata_for_slugs(["film-a"]) == []


_LIST_HTML = """
<div class="listitem"><article class="list-summary">
  <h2 class="name"><a href="/alice/list/faves/">Faves</a></h2>
  <strong class="displayname">Alice</strong>
  <div class="notes"><p>Great list</p></div>
  <span class="value">1,234 films</span>
  <a href="/alice/list/faves/likes/"><span class="label">1.2K</span></a>
  <a href="/alice/list/faves/#comments"><span class="label">45</span></a>
</article></div>
<div class="listitem"><article class="list-summary">
  <h2><a href="/official/list/top/">Top</a></h2>
  <a class="owner">Official</a>
  <div class="body-text"><p>Best films</p></div>
  <span class="value">no films</span>
  <a href="/official/list/top/#comments"><span class="label">2</span></a>
</article></div>
<div class="listitem"><article class="list-summary"><h2><a href="/bad/">Bad</a></h2></article></div>
<div class="listitem"><article class="list-summary"><p>No title</p></article></div>
"""


def test_discover_site_lists_parses_entries(monkeypatch):
    scraper = _scraper()
    monkeypatch.setattr(scraper, "_fetch", lambda url: _Response(text=_LIST_HTML))

    lists = scraper.discover_site_lists()
    assert [item.list_id for item in lists] == ["alice-faves", "official-top"]
    first, second = lists
    assert first.url == "https://letterboxd.com/alice/list/faves/"
    assert (first.title, first.owner_name, first.description) == ("Faves", "Alice", "Great list")
    assert (first.film_count, first.like_count, first.comment_count) == (1234, 1200, 45)
    assert first.is_official is False
    assert second.owner_name == "Official"
    assert second.is_official is True
    assert second.film_count == 0
    assert second.like_count == 0
    assert second.comment_count == 2


@pytest.mark.parametrize(
    "query,expected",
    [("alice", ["alice-faves"]), ("best", ["official-top"]), ("missing", [])],
)
def test_discover_site_lists_filters(monkeypatch, query, expected):
    scraper = _scraper()
    monkeypatch.setattr(scraper, "_fetch", lambda url: _Response(text=_LIST_HTML))
    assert [item.list_id for item in scraper.discover_site_lists(query=query)] == expected


def test_discover_site_lists_uses_path_pagination(monkeypatch):
    scraper = _scraper()
    urls = []
    monkeypatch.setattr(scraper, "_fetch", lambda url: (urls.append(url), _Response(text=""))[1])
    assert scraper.discover_site_lists(page=2) == []
    assert urls == ["https://letterboxd.com/lists/popular/page/2/"]


def test_discover_site_lists_returns_empty_on_fetch_error(monkeypatch):
    scraper = _scraper()

    def boom(url):
        raise RuntimeError("all_tiers_failed")

    monkeypatch.setattr(scraper, "_fetch", boom)
    assert scraper.discover_site_lists() == []


def test_fetch_list_requires_url():
    with pytest.raises(ValueError, match="requires list_url"):
        _scraper().fetch_list_movie_slugs("id")


def test_fetch_list_paginates_react_then_anchor(monkeypatch):
    scraper = _scraper()
    pages = [
        _Response(text='<div class="react-component" data-item-slug="a"></div>'
                       '<div class="react-component" data-item-slug="b"></div>'),
        _Response(text='<a href="/film/c/">c</a>'),
        _Response(text=""),
    ]
    urls = []
    monkeypatch.setattr(scraper, "_fetch", lambda url: (urls.append(url), pages.pop(0))[1])

    assert scraper.fetch_list_movie_slugs("id", "https://letterboxd.com/alice/list/faves/") == ["a", "b", "c"]
    assert urls == [
        "https://letterboxd.com/alice/list/faves/",
        "https://letterboxd.com/alice/list/faves/page/2/",
        "https://letterboxd.com/alice/list/faves/page/3/",
    ]


def test_fetch_list_stops_on_404(monkeypatch):
    scraper = _scraper()
    monkeypatch.setattr(scraper, "_fetch", lambda url: _Response(404))
    assert scraper.fetch_list_movie_slugs("id", "https://letterboxd.com/a/list/b") == []


def test_fetch_list_stops_when_page_repeats(monkeypatch):
    scraper = _scraper()
    pages = [
        _Response(text='<div class="react-component" data-item-slug="a"></div>'),
        _Response(text='<div class="react-component" data-item-slug="a"></div>'),
    ]
    monkeypatch.setattr(scraper, "_fetch", lambda url: pages.pop(0))
    assert scraper.fetch_list_movie_slugs("id", "https://letterboxd.com/a/list/b") == ["a"]


def test_fetch_list_stops_on_error(monkeypatch):
    scraper = _scraper()
    pages = [_Response(text='<div class="react-component" data-item-slug="a"></div>'), RuntimeError("boom")]

    def respond(url):
        item = pages.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(scraper, "_fetch", respond)
    assert scraper.fetch_list_movie_slugs("id", "https://letterboxd.com/a/list/b") == ["a"]


def test_mock_scraper_covers_development_paths():
    scraper = MockLetterboxdScraper()
    assert scraper.login("alice", "pw") == "session::alice"
    assert scraper.pull_watchlist_slugs("cookie") == {"film-a"}
    assert scraper.pull_diary_slugs("cookie") == {"film-b"}
    assert scraper.pull_rss_diary_slugs("alice") == ["film-b"]
    assert scraper.pull_source_slugs("trending", 1) == ["film-a", "film-b", "film-c", "film-d", "film-e"]
    assert [movie.slug for movie in scraper.metadata_for_slugs(["film-a", "missing"])] == ["film-a"]
    assert [item.slug for item in scraper.discover_site_lists("hidden")] == ["community-hidden-gems"]
    assert [item.slug for item in scraper.discover_site_lists("canon")] == ["community-hidden-gems"]
    assert scraper.discover_site_lists(page=2) == []
    assert scraper.fetch_list_movie_slugs("official-best-picture") == ["film-c", "film-d", "film-e", "film-a"]
    assert scraper.fetch_list_movie_slugs("unknown") == ["film-c", "film-d"]
