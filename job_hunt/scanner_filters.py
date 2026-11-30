import re

JOB_URL_RE = re.compile(
    r"/(job|jobs|opening|openings|position|positions|vacancy|vacancies|role|roles|apply)"
    r"/[a-zA-Z0-9_%@.-]{4,}",
    re.IGNORECASE,
)
ATS_JOB_RE = re.compile(
    r"(greenhouse\.io/.+/jobs/\d+"
    r"|lever\.co/[^/]+/[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}"
    r"|myworkdayjobs\.com/[^?#]+"
    r"|smartrecruiters\.com/[^/]+/[A-Z0-9]+"
    r"|ashbyhq\.com/[^/]+/[a-f0-9-]{32,})",
    re.IGNORECASE,
)
ATS_LISTING_RE = re.compile(
    r"^https?://(jobs\.lever\.co|boards\.greenhouse\.io|apply\.workable\.com"
    r"|jobs\.smartrecruiters\.com)/[^/?#]+/?(\?.*)?$",
    re.IGNORECASE,
)


DEFAULT_INCLUDED_TITLE_TERMS = [
    "backend engineer",
    "backend developer",
    "nodejs engineer",
    "node.js developer",
    "php developer",
    "php engineer",
    "full stack engineer",
    "full stack developer",
]

DEFAULT_EXCLUDED_TITLE_TERMS = [
    "senior",
    "staff",
    "principal",
    "lead",
    "ml",
    "machine learning",
    "ai engineer",
    "artificial intelligence",
    "java",
    "kotlin",
    "data scientist",
    "data science",
    "deep learning",
]

DEFAULT_EXCLUDED_LOCATION_TERMS = [
    "pakistan",
    "south asia",
    "afghanistan",
    "bangladesh",
    "bhutan",
    "india",
    "maldives",
    "nepal",
    "sri lanka",
]

SCORE_PROMPT = """You are evaluating job postings for a candidate. Output ONLY a JSON array, no other text.

CANDIDATE:
{candidate_profile}

RESUME SUMMARY:
{resume_summary}

JOBS TO SCORE:
{jobs_text}

For each job output:
{{
  "job_number": 1,
  "score": 0-100,
  "title": "extracted job title",
  "stack": "key tech from JD (comma-separated, max 6 items)",
  "location_remote": "location + remote policy",
  "english_working_language": true/false,
  "other_language_required": true/false,
  "reason": "one sentence why this fits or doesn't fit the candidate",
  "worth_applying": true/false
}}

Scoring: 80-100 near-perfect; 60-79 good fit; 40-59 partial; <40 poor.
Language policy:
- English must be the working language of the role and the job posting must be usable in English.
- German, French, or any other additional language is optional unless the JD explicitly says it is required, mandatory, or essential.
- Do not infer a language requirement from the country, city, or office location.
- Set english_working_language=false if the role is conducted in a non-English language or the posting explicitly requires a non-English working language.
- Set other_language_required=true only when a non-English language is explicitly required. Optional or nice-to-have language skills must be false.
- A job is not worth applying to unless english_working_language=true and other_language_required=false.
If included titles are provided, only jobs whose title clearly matches one of them should be worth applying.
If excluded titles are provided, any job matching them should be worth applying=false.
If excluded locations are provided, any job whose location mentions one of them should be worth applying=false.
Otherwise set score low and worth_applying=false even if the description has some overlap.
Set worth_applying=true only if score >= {min_score}.
Include ALL jobs. Output ONLY the JSON array."""

def _build_candidate_profile(config: dict) -> str:
    cand = config.get("candidate", {})
    name = cand.get("name", "the candidate")
    profile = cand.get("profile", "")
    seeking = cand.get("seeking", "")
    not_suitable = cand.get("not_suitable", "")
    included_titles = cand.get("included_titles", [])
    excluded_titles = cand.get("excluded_titles", []) or cand.get("blocked_titles", [])
    excluded_locations = cand.get("excluded_locations", []) or cand.get("blocked_locations", [])

    lines = [f"- {name}"]
    if profile:
        lines.append(f"- {profile}")
    if seeking:
        lines.append(f"- Seeking: {seeking}")
    if not_suitable:
        lines.append(f"- NOT suitable: {not_suitable}")
    if included_titles:
        lines.append("- Included titles: " + ", ".join(included_titles))
    if excluded_titles:
        lines.append("- Excluded titles: " + ", ".join(excluded_titles))
    if excluded_locations:
        lines.append("- Excluded locations: " + ", ".join(excluded_locations))
    return "\n".join(lines)


def _normalize_terms(values) -> list[str]:
    if not values:
        return []
    if isinstance(values, str):
        values = [values]
    return [str(value).strip() for value in values if str(value).strip()]


def _candidate_included_titles(config: dict) -> list[str]:
    cand = config.get("candidate", {})
    titles = _normalize_terms(cand.get("included_titles"))
    if titles:
        return titles
    search_titles = _normalize_terms(cand.get("search_titles"))
    if search_titles:
        return search_titles
    return DEFAULT_INCLUDED_TITLE_TERMS


def _candidate_excluded_titles(config: dict) -> list[str]:
    cand = config.get("candidate", {})
    titles = _normalize_terms(
        cand.get("excluded_titles")
        or cand.get("blocked_titles")
        or cand.get("exclude_titles")
    )
    if titles:
        return titles
    return DEFAULT_EXCLUDED_TITLE_TERMS


def _candidate_excluded_locations(config: dict) -> list[str]:
    cand = config.get("candidate", {})
    locations = _normalize_terms(
        cand.get("excluded_locations")
        or cand.get("blocked_locations")
        or cand.get("exclude_locations")
    )
    if locations:
        return locations
    return DEFAULT_EXCLUDED_LOCATION_TERMS


def _job_filter_text(job: dict) -> str:
    return "\n".join(
        str(job.get(key, ""))
        for key in ("title", "extracted_title", "company", "location", "snippet", "content", "stack")
    )


def _job_matches_candidate_filters(job: dict, config: dict) -> bool:
    text = _job_filter_text(job)

    excluded_terms = _candidate_excluded_titles(config)
    if any(_term_in_text(term, text) for term in excluded_terms):
        return False

    excluded_locations = _candidate_excluded_locations(config)
    if any(_term_in_text(term, text) for term in excluded_locations):
        return False

    included_titles = _candidate_included_titles(config)
    if included_titles and not any(_term_in_text(term, text) for term in included_titles):
        return False

    return True


def _build_search_query(domain: str, config: dict) -> str:
    titles = _candidate_included_titles(config)
    quoted_titles = " OR ".join(f'"{title}"' for title in titles)
    return f"site:{domain} ({quoted_titles})"


def _term_in_text(term: str, text: str) -> bool:
    term = term.strip()
    if not term:
        return False
    if re.fullmatch(r"[A-Za-z0-9+#]+", term):
        pattern = rf"(?<![A-Za-z0-9+#]){re.escape(term)}(?![A-Za-z0-9+#])"
        return bool(re.search(pattern, text, re.IGNORECASE))
    return term.lower() in text.lower()




def _blocked_response(text: str) -> bool:
    text = (text or "").lower()
    return any(marker in text for marker in ("access denied", "captcha", "verify you are human", "cloudflare ray id"))


class DiscoveryError(RuntimeError):
    def __init__(self, message, jobs):
        super().__init__(message)
        self.jobs = jobs


def prepare_apify_jobs(jobs, errors, source_status):
    incomplete = [job for job in jobs if "snippet" in job and not job.get("snippet")]
    if incomplete:
        errors.append(f"{len(incomplete)} Apify job(s) have no description and remain retryable")
        if source_status.get("status") != "failed":
            source_status.update(status="uncertain", detail="Some jobs lack descriptions")
    return [job for job in jobs if "snippet" not in job or job.get("snippet")], incomplete


def _parse_application_count(value) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip().lower()
    upper_bound_match = re.search(
        r"(be among the first|fewer than|less than|under|no more than)\s+(\d+)\s+applicants?",
        text,
    )
    if upper_bound_match:
        # LinkedIn often shows "Be among the first 25 applicants" or similar
        # wording when the true count is below the displayed threshold.
        upper_bound = int(upper_bound_match.group(2))
        return max(0, upper_bound - 1)

    match = re.search(r"(\d+)", text)
    return int(match.group(1)) if match else None




def apify_page_incomplete(page, count):
    get = page.get if isinstance(page, dict) else lambda name, default=None: getattr(page, name, default)
    total, offset = get("total"), get("offset", 0)
    return type(total) is not int or type(offset) is not int or total > offset + count
