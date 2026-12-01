"""Synthetic tests; no calls to NICE or to a model."""
import pytest

from app.services.evidence_links import parse_topic_selection, parse_stored_classification, topic_messages
from app.services.nice_reference_search import parse_published_index, NiceSearchUnavailable, _guidance_code


def test_topics_are_generic_and_do_not_generate_urls():
    result = parse_topic_selection('{"status":"matched","topics":["asthma","COPD"]}')
    assert result.topics == ("asthma", "chronic obstructive pulmonary disease")


@pytest.mark.parametrize("raw", [
    '{"status":"matched","topics":["John Smith asthma"]}',
    '{"status":"matched","topics":["https://www.nice.org.uk"]}',
    '{"status":"matched","topics":["asthma","asthma"]}',
    '{"status":"matched","topics":[]}',
    '{"status":"no_meaningful_content","topics":["asthma"]}',
    '{"status":"matched","topics":["asthma"],"url":"evil"}',
])
def test_unapproved_model_output(raw):
    with pytest.raises(ValueError):
        parse_topic_selection(raw)


def test_explicit_empty():
    assert not parse_topic_selection('{"status":"no_meaningful_content","topics":[]}').topics


def test_topic_prompt_preserves_independent_source_filter():
    _, source = topic_messages(redacted_transcript="We discussed asthma management", redacted_working_notes="OK")
    import json
    assert json.loads(source)["redacted_working_notes"] == ""


def test_parse_published_rows():
    html = """<h1>Published guidance</h1><table>
    <tr><th>Title</th><th>Reference number</th><th>Published</th><th>Last updated</th></tr>
    <tr><td><a href="/guidance/ng245">Asthma: diagnosis and management</a></td><td>NG245</td><td>27 November 2024</td><td>27 November 2024</td></tr>
    <tr><td><a href="/guidance/ng80">Asthma (withdrawn)</a></td><td>NG80</td><td>2017</td><td>2017</td></tr>
    <tr><td><a href="https://evil.example/guidance/ng12">Asthma</a></td><td>NG12</td><td>2024</td><td>2024</td></tr>
    <tr><td><a href="/guidance/ng136">Hypertension</a></td><td>NG136</td><td>2024</td><td>2024</td></tr>
    <tr><td><a href="/guidance/ta1045">Asthma</a></td><td>TA1045</td><td>2024</td><td>2024</td></tr>
    </table>"""
    refs = parse_published_index(html, "asthma")
    assert [r.code for r in refs] == ["NG245"]
    assert refs[0].url == "https://www.nice.org.uk/guidance/ng245"


def test_search_errors_not_empty_results():
    with pytest.raises(NiceSearchUnavailable):
        parse_published_index("<html>Access denied</html>", "asthma")


def test_explicit_empty_results():
    assert parse_published_index("<h1>Published guidance</h1><p>Showing 0 to 0 of 0</p>", "asthma") == ()


@pytest.mark.parametrize("href", ["//evil.example/guidance/ng245", "/guidance/ng245/chapter/recommendations",
                                  "http://www.nice.org.uk/guidance/ng245", "/guidance/ng245?q=secret"])
def test_only_canonical_nice_guidance_urls(href):
    assert _guidance_code(href) is None


def test_new_stored_result_does_not_depend_on_old_catalogue():
    result = parse_stored_classification({"status":"matched","references":[{"code":"NG245","topic":"Asthma"}]})
    assert result.references[0].url == "https://www.nice.org.uk/guidance/ng245"


def test_changed_guidance_link_markup_is_not_cached_as_empty():
    html = """<h1>Published guidance</h1><table>
    <tr><th>Title</th><th>Reference number</th><th>Published</th><th>Last updated</th></tr>
    <tr><td>Asthma</td><td>NG245</td><td>2024</td><td>2024</td></tr>
    </table>"""
    with pytest.raises(NiceSearchUnavailable):
        parse_published_index(html, "asthma")


@pytest.mark.real_db_connections
def test_shared_cache_reused_by_independent_sessions(db_session, monkeypatch):
    from datetime import timedelta
    from sqlalchemy.orm import Session
    from app.models import NiceReferenceSearchCache, utcnow
    from app.services.evidence_links import Reference
    from app.services import nice_reference_search as search

    monkeypatch.setenv("EVIDENCE_LINKS_NICE_SEARCH_ENABLED", "true")
    calls = []

    def download(topic):
        calls.append(topic)
        return (Reference("NG245", "Asthma"),)

    monkeypatch.setattr(search, "_download_topic", download)
    with Session(bind=db_session.get_bind()) as first:
        assert search.lookup_topic(first, "asthma", authorize=lambda: True)[0].code == "NG245"
    # Different application session/worker; no user or team key required.
    with Session(bind=db_session.get_bind()) as second:
        assert search.lookup_topic(second, "asthma", authorize=lambda: True)[0].code == "NG245"
        assert calls == ["asthma"]
        row = second.get(NiceReferenceSearchCache, "asthma")
        assert row.references_json == [{"code": "NG245", "topic": "Asthma"}]
        row.expires_at = utcnow() - timedelta(seconds=1)
        second.commit()
        assert search.lookup_topic(second, "asthma", authorize=lambda: True)[0].code == "NG245"
        assert calls == ["asthma", "asthma"]
        with pytest.raises(NiceSearchUnavailable):
            search.lookup_topic(second, "asthma", authorize=lambda: False)
        assert calls == ["asthma", "asthma"]


def test_search_failure_backoff_shared_and_not_cached_as_empty(db_session, monkeypatch):
    from app.models import NiceReferenceSearchCache
    from app.services import nice_reference_search as search

    monkeypatch.setenv("EVIDENCE_LINKS_NICE_SEARCH_ENABLED", "true")
    calls = []

    def blocked(topic):
        calls.append(topic)
        raise NiceSearchUnavailable("blocked")

    monkeypatch.setattr(search, "_download_topic", blocked)
    with pytest.raises(NiceSearchUnavailable):
        search.lookup_topic(db_session, "asthma", authorize=lambda: True)
    assert db_session.get(NiceReferenceSearchCache, "asthma") is None
    assert db_session.get(NiceReferenceSearchCache, search.BACKOFF_KEY) is not None
    with pytest.raises(NiceSearchUnavailable):
        search.lookup_topic(db_session, "hypertension", authorize=lambda: True)
    assert calls == ["asthma"]


def test_disabled_or_unapproved_topic_never_queries_cache_or_network(monkeypatch):
    from app.services import nice_reference_search as search

    def unexpected():
        raise AssertionError("authorization must not be called")

    monkeypatch.delenv("EVIDENCE_LINKS_NICE_SEARCH_ENABLED", raising=False)
    with pytest.raises(NiceSearchUnavailable):
        search.lookup_topic(None, "asthma", authorize=unexpected)
    monkeypatch.setenv("EVIDENCE_LINKS_NICE_SEARCH_ENABLED", "true")
    with pytest.raises(NiceSearchUnavailable):
        search.lookup_topic(None, "Jane Doe asthma", authorize=unexpected)
