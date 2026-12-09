"""Unit coverage for proxy pools, circuit breaker, and legacy config paths."""

import httpx
import pytest

import src.api.proxy_manager as pm

_ENV_VARS = (
    "WEBSHARE_PROXIES",
    "SCRAPEDO_TOKENS",
    "SCRAPEDO_TOKEN",
    "SCRAPEDO_PROBE_ON_STARTUP",
)


def _clear(monkeypatch):
    for name in _ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_proxy_stats_defaults_and_recording():
    stats = pm.ProxyStats(url="u")
    assert stats.success_rate == 1.0
    assert stats.total_usage == 0

    stats.record_success()
    assert stats.success_count == 1
    assert stats.is_healthy is True
    assert stats.last_success > 0

    for _ in range(6):
        stats.record_failure()
    assert stats.failure_count == 6
    assert stats.success_rate < 0.5
    assert stats.is_healthy is False


def test_webshare_rejects_empty_pool():
    with pytest.raises(ValueError):
        pm.WebShareProxyPool([])


def test_webshare_blank_urls_yield_no_proxy():
    pool = pm.WebShareProxyPool([" ", ""])
    assert pool.get_proxy_url() is None
    assert pool.stats == {}


def test_webshare_rotates_away_from_last_used(monkeypatch):
    pool = pm.WebShareProxyPool(["http://a", "http://b"])
    monkeypatch.setattr(pm.random, "choice", lambda seq: seq[0])

    first = pool.get_proxy_url()
    second = pool.get_proxy_url()

    assert (first, second) == ("http://a", "http://b")
    pool.record_success()
    pool.record_failure()
    assert pool.stats["http://b"]["success_count"] == 1
    assert pool.stats["http://b"]["failure_count"] == 1
    assert pool._get_last_used_url() == "http://b"


def test_webshare_resets_when_all_unhealthy():
    pool = pm.WebShareProxyPool(["http://a"])
    pool._proxy_stats[0].is_healthy = False
    assert pool.get_proxy_url() == "http://a"
    assert pool._proxy_stats[0].is_healthy is True
    assert pool.stats["http://a"]["success_rate"] == 1.0


def test_webshare_record_without_selection_is_noop():
    pool = pm.WebShareProxyPool(["http://a"])
    pool.record_success()
    pool.record_failure()
    assert pool._proxy_stats[0].total_usage == 0
    assert pool._get_last_used_url() == ""


def test_scrapedo_requires_token():
    with pytest.raises(ValueError):
        pm.ScrapeDoKeyPool([], probe=False)
    with pytest.raises(ValueError):
        pm.ScrapeDoKeyPool([" "], probe=False)


def test_scrapedo_round_robin_and_token_states():
    pool = pm.ScrapeDoKeyPool(["tok1", "tok2"], probe=False)
    assert pool.has_active
    assert [pool.next_token() for _ in range(4)] == ["tok1", "tok2", "tok1", "tok2"]

    pool.record_response("tok1", 402)
    assert pool.stats == {"...tok1": "session_exhausted", "...tok2": "active"}
    assert [pool.next_token() for _ in range(3)] == ["tok2", "tok2", "tok2"]

    pool.record_response("tok2", 401)
    assert pool.has_active is False
    assert pool.next_token() is None

    pool.record_response("missing", 401)
    pool.record_response("tok2", 200)
    assert pool.stats["...tok2"] == "invalid"


def test_scrapedo_build_url_encodes_target():
    pool = pm.ScrapeDoKeyPool(["tok"], probe=False)
    assert pool.build_url("tok", "https://x.test/a?b=c") == (
        "http://api.scrape.do/?token=tok&url=https%3A%2F%2Fx.test%2Fa%3Fb%3Dc"
    )


def test_scrapedo_probe_marks_states(monkeypatch):
    class Resp:
        def __init__(self, code):
            self.status_code = code

    class Client:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url):
            if "tok1" in url:
                return Resp(200)
            if "tok2" in url:
                return Resp(402)
            raise httpx.ConnectError("boom")

    monkeypatch.setattr(httpx, "Client", Client)
    pool = pm.ScrapeDoKeyPool(["tok1", "tok2", "tok3"], probe=True)
    assert pool.stats == {
        "...tok1": "active",
        "...tok2": "session_exhausted",
        "...tok3": "session_exhausted",
    }


def test_manager_reads_pool_env(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("WEBSHARE_PROXIES", "http://a,http://b")
    monkeypatch.setenv("SCRAPEDO_TOKEN", "tok")

    manager = pm.ProxyManager()
    assert manager._webshare is not None
    assert manager._scrape_do is not None
    assert manager._scrape_do.stats == {"...tok": "active"}


def test_manager_ignores_blank_pool_env(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("WEBSHARE_PROXIES", " , ")
    monkeypatch.setenv("SCRAPEDO_TOKENS", " , ")

    manager = pm.ProxyManager()
    assert manager._webshare is None
    assert manager._scrape_do is None


def test_manager_survives_pool_init_failure(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("WEBSHARE_PROXIES", "http://a")
    monkeypatch.setenv("SCRAPEDO_TOKENS", "tok")
    monkeypatch.setattr(pm, "WebShareProxyPool", lambda urls: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(pm, "ScrapeDoKeyPool", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))

    manager = pm.ProxyManager()
    assert manager._webshare is None
    assert manager._scrape_do is None


def test_manager_enables_scrapedo_probe_from_env(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("SCRAPEDO_TOKENS", "tok")
    monkeypatch.setenv("SCRAPEDO_PROBE_ON_STARTUP", "true")
    seen = {}

    class FakePool:
        def __init__(self, tokens, probe=True):
            seen["probe"] = probe
            self.has_active = True

    monkeypatch.setattr(pm, "ScrapeDoKeyPool", FakePool)
    manager = pm.ProxyManager()
    assert seen["probe"] is True
    assert isinstance(manager._scrape_do, FakePool)


def test_iter_tiers_orders_real_pools(monkeypatch):
    _clear(monkeypatch)
    manager = pm.ProxyManager()
    manager._webshare = pm.WebShareProxyPool(["http://a"])
    manager._scrape_do = pm.ScrapeDoKeyPool(["tok"], probe=False)

    tiers = manager.iter_tiers("https://letterboxd.com/films/", "cookie")
    assert [name for name, _ in tiers] == ["cookie", "webshare", "scrape_do", "direct"]
    assert tiers[0][1]["cookies"] == {"letterboxd.user.CURRENT": "cookie"}
    assert tiers[1][1]["proxy"] == "http://a"
    assert "url=https%3A%2F%2Fletterboxd.com%2Ffilms%2F" in tiers[2][1]["scrape_do_url"]


def test_circuit_breaker_logs_once_and_recovers(monkeypatch):
    _clear(monkeypatch)
    manager = pm.ProxyManager()
    manager._webshare = pm.WebShareProxyPool(["http://a"])

    for _ in range(manager._SKIP_THRESHOLD):
        manager.record_failure_for("webshare")

    assert [name for name, _ in manager.iter_tiers("u")] == ["direct"]
    assert "webshare" in manager._circuit_logged
    manager.iter_tiers("u")
    assert manager._circuit_logged == {"webshare"}

    manager.record_success_for("webshare")
    assert [name for name, _ in manager.iter_tiers("u")] == ["webshare", "direct"]


def test_record_failure_for_scrapedo(monkeypatch):
    _clear(monkeypatch)
    manager = pm.ProxyManager()
    manager._scrape_do = pm.ScrapeDoKeyPool(["tok"], probe=False)

    manager.record_failure_for("scrape_do")
    assert manager._source_failures["scrape_do"] == 1
    assert manager._consecutive_failures["scrape_do"] == 1
    assert manager._retry_count == 1


def test_stats_includes_configured_sources(monkeypatch):
    _clear(monkeypatch)
    manager = pm.ProxyManager()
    manager._webshare = pm.WebShareProxyPool(["http://a"])
    manager._scrape_do = pm.ScrapeDoKeyPool(["tok"], probe=False)
    manager._current_source = "webshare"
    manager._retry_count = 2

    stats = manager.stats
    assert stats["current_source"] == "webshare"
    assert stats["retry_count"] == 2
    assert stats["source_failures"] == {"webshare": 0, "scrape_do": 0}
    assert "http://a" in stats["webshare"]
    assert stats["scrape_do"] == {"...tok": "active"}


def test_legacy_get_proxy_config_uses_webshare(monkeypatch):
    _clear(monkeypatch)
    manager = pm.ProxyManager()
    manager._webshare = pm.WebShareProxyPool(["http://a"])

    assert manager.get_proxy_config("https://x") == {
        "use_proxy": True,
        "proxy_url": "http://a",
        "scrape_do_url": None,
        "source": "webshare",
    }
    assert manager._current_source == "webshare"


def test_legacy_get_proxy_config_uses_scrapedo_then_direct(monkeypatch):
    _clear(monkeypatch)
    manager = pm.ProxyManager()
    manager._scrape_do = pm.ScrapeDoKeyPool(["tok"], probe=False)

    config = manager.get_proxy_config("https://x.test/a")
    assert config["source"] == "scrape_do"
    assert config["scrape_do_url"].endswith("url=https%3A%2F%2Fx.test%2Fa")

    other = pm.ProxyManager()
    other._scrape_do = pm.ScrapeDoKeyPool(["tok"], probe=False)
    assert other.get_proxy_config(None)["source"] == "direct"


def test_legacy_get_proxy_config_skips_failed_webshare(monkeypatch):
    _clear(monkeypatch)
    manager = pm.ProxyManager()
    manager._webshare = pm.WebShareProxyPool(["http://a"])
    manager._source_failures["webshare"] = 3

    assert manager.get_proxy_config("https://x")["source"] == "direct"


def test_legacy_get_proxy_config_resets_after_three_retries(monkeypatch):
    _clear(monkeypatch)
    manager = pm.ProxyManager()
    manager._retry_count = 3

    assert manager.get_proxy_config("https://x")["source"] == "direct"
    assert manager._retry_count == 0


def test_legacy_record_success_and_failure(monkeypatch):
    _clear(monkeypatch)
    manager = pm.ProxyManager()
    manager._webshare = pm.WebShareProxyPool(["http://a"])
    manager._current_source = "webshare"
    manager._source_failures["webshare"] = 2

    manager.record_success()
    assert manager._source_failures["webshare"] == 0

    manager._current_source = "webshare"
    manager.record_failure()
    assert manager._source_failures["webshare"] == 1
    assert manager._current_source == "none"


def test_default_proxy_manager_is_singleton(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.delattr(pm.get_default_proxy_manager, "_instance", raising=False)
    assert pm.get_default_proxy_manager() is pm.get_default_proxy_manager()
