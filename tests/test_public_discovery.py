from job_hunt.public_discovery import search_wwr


class Response:
    def __init__(self, content): self.content = content
    def raise_for_status(self): pass
    def iter_content(self, size): yield self.content


def test_wwr_attribution_and_unknown_eligibility():
    xml = b'''<rss><channel><item><title>Example: Backend Engineer</title><link>https://weworkremotely.com/remote-jobs/example</link><region>Worldwide</region><description>Python backend</description></item></channel></rss>'''
    result = search_wwr('backend', get=lambda *a, **kw: Response(xml))
    assert result['sources'][0]['status'] == 'returned_results'
    assert result['jobs'][0]['company'] == 'Example'
    assert result['jobs'][0]['remote_eligibility'] == 'unknown'
    assert result['jobs'][0]['source'] == 'we_work_remotely'


def test_wwr_empty_distinct_from_invalid_feed():
    empty = search_wwr('backend', get=lambda *a, **kw: Response(b'<rss><channel/></rss>'))
    invalid = search_wwr('backend', get=lambda *a, **kw: Response(b'not xml'))
    assert empty['sources'][0]['status'] == 'no_matches'
    assert invalid['sources'][0]['status'] == 'failed'


def test_wwr_rejects_untrusted_links_and_dtd():
    xml = b'<rss><channel><item><title>Backend</title><link>https://evil.example/jobs</link></item></channel></rss>'
    assert not search_wwr('backend', get=lambda *a, **kw: Response(xml))['jobs']
    assert search_wwr('backend', get=lambda *a, **kw: Response(b'<!DOCTYPE rss><rss><channel/></rss>'))['sources'][0]['status'] == 'failed'
