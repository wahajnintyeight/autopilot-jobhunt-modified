import { useState } from "react";

function Candidate({ candidate, onSaved }) {
  const [url, setUrl] = useState(candidate.verification?.url || "");
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [suggestions, setSuggestions] = useState([]);
  async function act(action) {
    setBusy(true);
    setFeedback("");
    try {
      const response = await fetch(`/api/candidates/${action}`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: candidate.id, url }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Request failed");
      if (action === "find") {
        setSuggestions(result.company.urls || []);
        setFeedback(result.company.urls?.length ? "Select a page to check." : "No pages found; you can enter a URL.");
      } else {
        setFeedback(action === "verify" ? "Page checked. Review the evidence before adding." : "Added to the watchlist.");
        onSaved();
      }
    } catch (error) {
      setFeedback(error.message || "Request failed");
      if (action === "verify") onSaved();
    }
    finally { setBusy(false); }
  }
  return <article className="candidate-row">
    <div><h4>{candidate.name}</h4>
      <p>Employer location: {candidate.employer_location?.value || "Unknown"}{candidate.employer_location?.source_url && <> · <a href={candidate.employer_location.source_url} target="_blank" rel="noreferrer">Evidence</a></>}</p>
      {candidate.duplicate_hints?.length > 0 && <p>Possible duplicates: {candidate.duplicate_hints.join(", ")}</p>}
      <ul>{candidate.listings.slice(0, 3).map((listing) => <li key={listing.url}><a href={listing.url} target="_blank" rel="noreferrer">{listing.title || "Job listing"}</a> · {listing.listing_location || "Location unknown"} · {listing.source}</li>)}</ul>
      {candidate.verification && <p>Checked page: <a href={candidate.verification.url} target="_blank" rel="noreferrer">{candidate.verification.page_title || candidate.verification.url}</a> · {candidate.verification.checked_at}</p>}
    </div>
    <div className="candidate-actions"><button type="button" onClick={() => act("find")} disabled={busy}>Find careers pages</button>{suggestions.length > 0 && <label>Search results<select value="" onChange={(event) => setUrl(event.target.value)}><option value="">Select a page</option>{suggestions.map((item) => <option key={item} value={item}>{item}</option>)}</select></label>}<label>Careers or ATS URL<input type="url" value={url} onChange={(event) => setUrl(event.target.value)} placeholder="https://company.com/careers" /></label>
      <div><button type="button" onClick={() => act("verify")} disabled={busy || !url}>Check page</button>{candidate.verification && candidate.verification.url === url && <button type="button" onClick={() => act("approve")} disabled={busy}>Add verified company</button>}</div>
      {feedback && <p role="status">{feedback}</p>}
    </div>
  </article>;
}

export function CandidateReview({ candidates, onSaved }) {
  return <section className="review-panel"><h3>Companies to review <span>({candidates.length})</span></h3>
    <p>Leads come from discovered jobs. Listing locations do not establish where the employer is based.</p>
    {candidates.length ? candidates.map((candidate) => <Candidate key={candidate.id} candidate={candidate} onSaved={onSaved} />) : <p>No unfamiliar companies to review yet.</p>}
  </section>;
}

export function SourceHealth({ outcomes }) {
  if (!outcomes?.length) return null;
  return <section className="review-panel"><h3>Source outcomes</h3><p>Latest recorded result for each source and query.</p>
    <div className="source-health">{outcomes.map((entry, i) => <div key={`${entry.source}-${entry.query}-${i}`}><strong>{entry.source}{entry.query ? ` · ${entry.query}` : ""}</strong><span>{entry.status || "unknown"}{entry.count != null ? ` · ${entry.count} ${entry.source === "pending" ? "pending" : entry.source === "scoring" ? "attempted" : "new"}` : ""}</span>{entry.checked_at && <small>Checked {Number.isNaN(new Date(entry.checked_at).getTime()) ? "time unavailable" : new Date(entry.checked_at).toLocaleString()}</small>}{entry.detail && <small>{entry.detail}</small>}</div>)}</div>
  </section>;
}
