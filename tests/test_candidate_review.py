import json

import pytest

from job_hunt import ui_server


@pytest.fixture
def review_env(tmp_path, monkeypatch):
    state = tmp_path / 'state'
    state.mkdir()
    listing = 'https://jobs.example/lead'
    (state / 'discovery.json').write_text(json.dumps({'candidates': [{'name': 'Example', 'evidence_url': listing, 'status': 'needs_review'}]}))
    companies = tmp_path / 'companies.json'
    companies.write_text('[]')
    monkeypatch.setattr(ui_server, 'STATE_DIR', state)
    monkeypatch.setattr(ui_server, 'COMPANIES_FILE', companies)
    return companies, {'listing_url': listing, 'careers_url': 'https://example.com/careers', 'search_domain': 'example.com', 'region': 'UK', 'region_evidence_url': 'https://example.com/about', 'ownership_confirmed': True, 'region_confirmed': True}


def test_promote_records_user_confirmation_and_does_not_duplicate(review_env):
    companies, request = review_env
    ui_server._promote_candidate(request)
    stored = json.loads(companies.read_text())
    assert stored[0]['discovery_review']['method'] == 'user_confirmed'
    assert stored[0]['discovery_review']['region_evidence_url'] == request['region_evidence_url']
    with pytest.raises(FileExistsError):
        ui_server._promote_candidate(request)
    assert len(json.loads(companies.read_text())) == 1
    candidate = ui_server._candidate_for_ui({'name': 'Example', 'evidence_url': request['listing_url']}, stored)
    assert candidate['status'] == 'added' and candidate['verification'] == 'user_confirmed'


def test_promote_requires_evidence_and_both_confirmations(review_env):
    companies, request = review_env
    for change in ({'ownership_confirmed': False}, {'region_confirmed': False}, {'region': 'Remote'}, {'region_evidence_url': 'javascript:alert(1)'}, {'listing_url': 'unknown'}):
        with pytest.raises(ValueError):
            ui_server._promote_candidate({**request, **change})
    assert json.loads(companies.read_text()) == []


def test_corrupt_watchlist_never_overwritten(review_env):
    companies, request = review_env
    companies.write_text('invalid')
    with pytest.raises(ValueError):
        ui_server._promote_candidate(request)
    assert companies.read_text() == 'invalid'


def test_domain_collision_is_a_warning_not_an_overwrite(review_env):
    companies, request = review_env
    companies.write_text(json.dumps([{'name': 'Another', 'careers_url': 'https://example.com/jobs', 'search_domain': 'example.com'}]))
    with pytest.raises(FileExistsError, match='domain'):
        ui_server._promote_candidate(request)
    assert len(json.loads(companies.read_text())) == 1


def test_candidate_page_search_is_unverified_and_filters_internal_links(review_env, monkeypatch):
    from types import SimpleNamespace
    from job_hunt import main
    import tinyfish
    _, request = review_env
    monkeypatch.setattr(ui_server, '_CANDIDATE_LAST_SEARCH', 0.0)
    monkeypatch.setattr(main, 'load_config', lambda: {'tinyfish_api_key': 'test'})
    results = [SimpleNamespace(url='http://127.0.0.1/private', title='private'), SimpleNamespace(url='https://example.com/careers', title='Careers')]
    monkeypatch.setattr(tinyfish, 'TinyFish', lambda **kw: SimpleNamespace(search=SimpleNamespace(query=lambda *a, **k: SimpleNamespace(results=results))))
    response = ui_server._suggest_candidate_pages({'listing_url': request['listing_url']})
    assert response == {'suggestions': [{'url': 'https://example.com/careers', 'title': 'Careers'}], 'verification': 'unverified'}
    with pytest.raises(ValueError, match='Wait 15 seconds'):
        ui_server._suggest_candidate_pages({'listing_url': request['listing_url']})


def test_candidate_page_search_failure_is_not_empty_success(review_env, monkeypatch):
    from types import SimpleNamespace
    from job_hunt import main
    import tinyfish
    _, request = review_env
    monkeypatch.setattr(ui_server, '_CANDIDATE_LAST_SEARCH', 0.0)
    monkeypatch.setattr(main, 'load_config', lambda: {'tinyfish_api_key': 'test'})
    def fail(*args, **kwargs): raise RuntimeError('provider failure')
    monkeypatch.setattr(tinyfish, 'TinyFish', lambda **kw: SimpleNamespace(search=SimpleNamespace(query=fail)))
    with pytest.raises(ValueError, match='failed or was rate-limited'):
        ui_server._suggest_candidate_pages({'listing_url': request['listing_url']})


def test_candidate_watchlist_evidence_is_informational():
    candidate = {'name': 'Example', 'evidence_url': 'https://example.com/jobs/123'}
    company = {'name': 'Example', 'search_domain': 'example.com', 'careers_url': 'https://example.com/careers'}
    result = ui_server._candidate_for_ui(candidate, [company])
    assert len(result['match_evidence']) == 2
    assert result['matched_careers_url'] == company['careers_url']
    assert result['status'] == 'possible_match'
    assert result.get('verification') != 'user_confirmed'
    assert 'employer_region' not in result
    shared = ui_server._candidate_for_ui({'name': 'Example', 'evidence_url': 'https://linkedin.com/jobs/1'}, [{**company, 'search_domain': 'linkedin.com'}])
    assert len(shared['match_evidence']) == 1
    ambiguous = ui_server._candidate_for_ui(candidate, [company, company])
    assert ambiguous['match_evidence'] == ['Multiple watchlist companies share this name']
    assert 'matched_careers_url' not in ambiguous
