from job_hunt.ui_server import _history_analytics, _job_for_ui


def test_history_counts_jobspy_separately():
    result = _history_analytics([{"source": "jobspy_indeed"}, {"source": "jobspy_linkedin"},
                                 {"source": "apify_linkedin"}, {"source": "careers"},
                                 {"source": "other_feed"}])
    assert result["sources"] == {"jobspy": 2, "linkedin": 1, "careers": 1, "other": 1}


def test_job_details_preserve_evidence_without_inference():
    job = _job_for_ui({"location": "Remote", "sponsorship_evidence": "Sponsorship offered"})
    assert job["sponsorship_evidence"] == "Sponsorship offered"
    assert job["remote_eligibility_evidence"] == ""
    assert job["employer_region_evidence"] == ""
