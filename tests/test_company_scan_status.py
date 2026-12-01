import json

from job_hunt import scanner, ui_server


def test_company_status_preserves_last_success_after_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(scanner, 'COMPANY_STATUS_FILE', tmp_path / 'status.json')
    company = {'name':'Example','careers_url':'https://example.com/careers'}
    scanner._record_company_status(company, 'no_new_jobs', count=0)
    success = json.loads(scanner.COMPANY_STATUS_FILE.read_text())
    previous = success['https://example.com/careers']['last_success']
    scanner._record_company_status(company, 'failed', stage='discovery')
    records = json.loads(scanner.COMPANY_STATUS_FILE.read_text())
    result = ui_server._company_for_ui(company, [], records)
    assert result['source_status'] == 'failed'
    assert result['source_last_success'] == previous
    assert result['source_last_error'] == 'discovery'
    assert result['source_new_jobs'] is None


def test_no_record_is_not_checked():
    result = ui_server._company_for_ui({'name':'Example','careers_url':'https://example.com/careers'}, [], {})
    assert result['source_status'] == 'not_checked'
    assert not result['source_last_success']


def test_corrupt_status_file_is_preserved(tmp_path, monkeypatch):
    path = tmp_path / 'status.json'
    path.write_text('invalid')
    monkeypatch.setattr(scanner, 'COMPANY_STATUS_FILE', path)
    scanner._record_company_status({'careers_url':'https://example.com/careers'}, 'no_new_jobs', count=0)
    assert path.read_text() == 'invalid'


def test_failure_records_source_without_marking_seen(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'resume.md').write_text('resume')
    monkeypatch.setattr(scanner, 'TinyFish', lambda **kwargs: object())
    def fail(*args): raise RuntimeError('temporary provider error')
    monkeypatch.setattr(scanner, 'discover_job_urls', fail)
    config = {'tinyfish_api_key':'key', 'candidate':{'resume_path':'resume.md'}}
    company = {'name':'Example', 'careers_url':'https://example.com/careers', 'search_domain':'example.com', 'location':'UK', 'region':'UK'}
    scanner.run_scan(config, [company])
    records = json.loads(scanner.COMPANY_STATUS_FILE.read_text())
    assert records['https://example.com/careers']['status'] == 'failed'
    assert records['https://example.com/careers']['last_error'] == 'discovery'
    assert not scanner.load_state()['seen_urls']
