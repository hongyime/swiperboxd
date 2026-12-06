from hypothesis import example, given, settings, strategies as st

from src.api.providers.letterboxd import _parse_member_count, extract_slugs_from_rss
from src.api.resilience import exponential_backoff_seconds
from src.api.store import InMemoryStore, normalize_movie_record


@settings(max_examples=50, deadline=None)
@given(st.text(max_size=64))
@example("INFINITY")
@example("-inf")
@example("1e400K")
def test_parse_member_count_never_raises(text):
    result = _parse_member_count(text)
    assert isinstance(result, int)


@settings(max_examples=50, deadline=None)
@given(st.integers(min_value=0, max_value=100000), st.sampled_from(["", "K", "M"]))
def test_parse_member_count_scales_suffixes(value, suffix):
    expected = value * {"": 1, "K": 1000, "M": 1000000}[suffix]
    assert _parse_member_count(f"{value}{suffix}") == expected


@settings(max_examples=50, deadline=None)
@given(st.lists(st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_-", min_size=1, max_size=12), max_size=8))
def test_extract_slugs_from_rss_is_unique_and_ordered(slugs):
    xml = "<rss>" + "".join(f"<item><link>/film/{slug}/</link></item>" for slug in slugs) + "</rss>"
    expected = list(dict.fromkeys(slugs))
    assert extract_slugs_from_rss(xml) == expected


@settings(max_examples=50, deadline=None)
@given(st.integers(min_value=-10, max_value=200), st.floats(min_value=0.01, max_value=2.0), st.floats(min_value=0.01, max_value=100.0))
def test_backoff_stays_bounded(attempt, base, cap):
    for jitter in (False, True):
        value = exponential_backoff_seconds(attempt, base=base, cap=cap, jitter=jitter)
        assert 0 <= value <= cap


@settings(max_examples=50, deadline=None)
@given(st.integers(min_value=10**12, max_value=10**30))
def test_backoff_handles_huge_attempts(attempt):
    assert 0 <= exponential_backoff_seconds(attempt) <= 30.0


@settings(max_examples=50, deadline=None)
@given(st.dictionaries(st.sampled_from(["slug", "title", "rating", "popularity", "genres", "cast", "synopsis"]),
                       st.one_of(st.none(), st.integers(), st.floats(allow_nan=False), st.text(max_size=20),
                                 st.lists(st.text(max_size=10), max_size=3)), max_size=8))
def test_normalize_movie_record_is_idempotent(raw):
    first = normalize_movie_record(raw)
    assert normalize_movie_record(first) == first
    assert isinstance(first["rating"], float)
    assert isinstance(first["popularity"], int)
    assert isinstance(first["genres"], list)
    assert isinstance(first["cast"], list)


@settings(max_examples=50, deadline=None)
@given(st.lists(st.fixed_dictionaries({
    "slug": st.text(min_size=1, max_size=12),
    "genres": st.lists(st.sampled_from(["Drama", "Comedy"]), max_size=3),
}), max_size=20))
def test_weighted_shuffle_is_a_permutation(movies):
    store = InMemoryStore(genre_weights={"testuser": {"Drama": 3}})
    result = store.weighted_shuffle("testuser", [dict(movie) for movie in movies])
    assert sorted(m["slug"] for m in result) == sorted(m["slug"] for m in movies)
