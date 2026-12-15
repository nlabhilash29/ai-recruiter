import { useState } from "react";
import { friendlyError, saveScoreFeedback } from "../api";

const REASONS = [
  ["score_too_high", "Score too high"],
  ["score_too_low", "Score too low"],
  ["evidence_not_in_answer", "Evidence not in the answer"],
  ["bad_question", "Bad question"],
  ["transcription_error", "Transcription error"],
  ["other", "Other"],
];

export default function ScoreExplain({ interviewId, response }) {
  const saved = response.feedback || {};
  const [vote, setVote] = useState(saved.vote || "");
  const [reason, setReason] = useState(saved.reason || "");
  const [override, setOverride] = useState(
    saved.score_override === null || saved.score_override === undefined ? "" : String(saved.score_override)
  );
  const [note, setNote] = useState(saved.note || "");
  const [status, setStatus] = useState(saved.vote ? "Saved" : "");
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  async function save() {
    setPending(true);
    setError("");
    try {
      const payload = {
        vote,
        reason: vote === "down" ? reason || null : null,
        note: note.trim() || null,
        score_override: override === "" ? null : Number(override),
      };
      await saveScoreFeedback(interviewId, response.id, payload);
      setStatus("Saved");
    } catch (requestError) {
      setStatus("");
      setError(friendlyError(requestError, "Feedback could not be saved."));
    } finally {
      setPending(false);
    }
  }

  return (
    <section className="explain" aria-label="Recruiter feedback">
      <div className="feedback-box">
        <h4>Recruiter feedback</h4>
        <div className="chip-row">
          <button
            type="button"
            className={`btn btn-secondary ${vote === "up" ? "is-selected" : ""}`}
            aria-pressed={vote === "up"}
            onClick={() => setVote("up")}
          >
            Helpful
          </button>
          <button
            type="button"
            className={`btn btn-secondary ${vote === "down" ? "is-selected" : ""}`}
            aria-pressed={vote === "down"}
            onClick={() => setVote("down")}
          >
            Not helpful
          </button>
        </div>
        {vote === "down" ? (
          <label>
            Reason
            <select value={reason} onChange={(event) => setReason(event.target.value)}>
              <option value="">Choose a reason</option>
              {REASONS.map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
        ) : null}
        <label>
          Score override
          <input
            type="number"
            min="1"
            max="10"
            step="0.1"
            inputMode="decimal"
            value={override}
            placeholder="Optional, 1–10"
            onChange={(event) => setOverride(event.target.value)}
          />
        </label>
        <label>
          Note
          <input value={note} maxLength={500} placeholder="Optional" onChange={(event) => setNote(event.target.value)} />
        </label>
        <div className="chip-row">
          <button type="button" className="btn btn-primary" disabled={!vote || pending} onClick={save}>
            {pending ? "Saving…" : "Save feedback"}
          </button>
          {status ? <span className="muted">{status}</span> : null}
        </div>
        {error ? <p className="alert alert-error">{error}</p> : null}
      </div>
    </section>
  );
}
