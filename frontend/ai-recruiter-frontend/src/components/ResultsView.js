import { useState } from "react";
import { formatScore } from "../api";
import ScoreExplain from "./ScoreExplain";

const NOT_ASSESSED_COPY = {
  silence: "No speech was detected, so this question was not scored.",
  non_english: "The answer is not in English, so it was not assessed.",
  protected_info: "The answer only shares personal contact or identity details, so it was not assessed.",
  injection: "The answer could not be assessed.",
  dont_know: "The candidate did not answer the question, so it was not assessed.",
  thin: "The answer is too thin to assess.",
  off_topic: "The answer does not address the question, so it was not assessed.",
};

function Transcript({ text }) {
  const [open, setOpen] = useState(false);
  const words = String(text || "").trim().split(/\s+/).filter(Boolean);
  if (!words.length) return <p className="transcript">No transcript was saved.</p>;
  const clipped = words.length > 50;
  const shown = open || !clipped ? words.join(" ") : `${words.slice(0, 50).join(" ")}…`;
  return (
    <>
      <p className="transcript">{shown}</p>
      {clipped ? (
        <button type="button" className="text-button" onClick={() => setOpen((value) => !value)}>
          {open ? "View less" : "View more"}
        </button>
      ) : null}
    </>
  );
}

function ScoreBar({ value }) {
  const label = formatScore(value);
  if (label === null) return null;
  const width = Math.max(0, Math.min(100, Number(label) * 10));
  return (
    <div className="score-bar" aria-hidden="true">
      <span style={{ width: `${width}%` }} />
    </div>
  );
}

function ScoreChip({ label, value }) {
  const text = formatScore(value);
  if (text === null) return null;
  return (
    <span className="chip">
      {label} {text}/10
    </span>
  );
}

function reasonFromScores(dimensions, dimensionScores) {
  const parts = [];
  for (const dimension of dimensions) {
    const text = formatScore(dimensionScores[dimension.id]);
    if (text === null) continue;
    const anchor = anchorText(dimension.anchors, dimensionScores[dimension.id]);
    parts.push(anchor ? `${dimension.label} is ${text}/10: ${anchor}` : `${dimension.label} is ${text}/10.`);
    if (parts.length === 2) break;
  }
  return parts.join(" ");
}

function anchorText(anchors, score) {
  if (!anchors || score == null) return "";
  const value = Number(score);
  const points = Object.keys(anchors)
    .map((key) => Number(key))
    .filter((key) => Number.isFinite(key))
    .sort((left, right) => Math.abs(left - value) - Math.abs(right - value));
  if (!points.length) return "";
  return anchors[points[0]] || anchors[String(points[0])] || "";
}

const LEGACY_NOTE =
  "Each answer is scored out of 10. The number on a question is how relevant that answer was. The overall score averages technical accuracy and communication (clarity) across all answers, and it is also out of 10. Because those are different measures, one question can sit above or below the overall score.";

export default function ResultsView({ report, explain = false }) {
  const scoring = report.scoring || {};
  const summary = report.interview_summary || {};
  const strengths = (summary.strengths || []).map((item) => String(item || "").trim()).filter(Boolean);
  const improvements = (summary.areas_for_improvement || [])
    .map((item) => String(item || "").trim())
    .filter(Boolean);
  const overall = formatScore(scoring.overall_score);
  const legacy = Boolean(scoring.legacy);
  const dimensions = scoring.rubric?.dimensions || [];
  const subscores = [
    ["Technical", scoring.technical_score],
    ["Communication", scoring.communication_score],
    ["Cultural fit", scoring.cultural_fit_score],
  ].filter(([, value]) => formatScore(value) !== null);

  return (
    <div className="results">
      <article className="summary-card">
        <h2>
          {[report.candidate?.name, report.job_description?.title].filter(Boolean).join(" · ") || "Interview"}
        </h2>
        <p className="lede">{summary.overall_recommendation || "Results"}</p>
        <div className="overall-score">
          <p className="overall-number">
            <span>{overall || "Not assessed"}</span>
            {overall ? <small>/10</small> : null}
          </p>
          <div>
            <p className="overall-label">Overall score</p>
            <ScoreBar value={scoring.overall_score} />
          </div>
        </div>
        <p className="score-note">{scoring.score_note || LEGACY_NOTE}</p>
        {legacy && subscores.length > 0 && (
          <ul className="subscore-list">
            {subscores.map(([label, value]) => (
              <li key={label}>
                <span>{label}</span>
                <strong>{formatScore(value)}/10</strong>
                <ScoreBar value={value} />
              </li>
            ))}
          </ul>
        )}
        {!legacy && dimensions.length > 0 && (
          <ul className="subscore-list">
            {dimensions.map((dimension) => {
              const value = scoring.dimension_scores?.[dimension.id];
              const text = formatScore(value);
              return (
                <li key={dimension.id}>
                  <span>
                    {dimension.label}
                    <small className="weight"> {dimension.weight}%</small>
                  </span>
                  <strong>{text ? `${text}/10` : "Not assessed"}</strong>
                  {text ? <ScoreBar value={value} /> : null}
                  <p className="muted">{dimension.descriptor}</p>
                </li>
              );
            })}
          </ul>
        )}
        {!legacy && dimensions[0]?.anchors && (
          <details className="anchors">
            <summary>How a 1–10 score is anchored</summary>
            {dimensions.map((dimension) => (
              <div key={dimension.id}>
                <h3>{dimension.label}</h3>
                <ul className="plain-list">
                  {Object.keys(dimension.anchors)
                    .sort((left, right) => Number(left) - Number(right))
                    .map((mark) => (
                      <li key={mark}>
                        <strong>{mark}.</strong> {dimension.anchors[mark]}
                      </li>
                    ))}
                </ul>
              </div>
            ))}
          </details>
        )}
      </article>

      {(report.questions || []).map((question, index) => (
        <article className="question-card" key={question.id || index}>
          <header className="question-card-head">
            <p>{question.progress_label || `Question ${question.sequence_number || index + 1}`}</p>
            {question.is_follow_up ? <span className="chip">Follow-up</span> : null}
          </header>
          <h3>{question.question_text}</h3>
          {(question.responses || []).length === 0 && <p className="muted">No answer recorded.</p>}
          {(question.responses || []).map((response, responseIndex) => {
            const feedback = (response.ai_feedback || "").trim();
            const improve = (response.improvement_suggestions || "").trim();
            const evidence = (response.evidence || "").trim();
            const dimensionScores = response.dimension_scores || {};
            const scoredDimensions = dimensions.filter((dimension) => formatScore(dimensionScores[dimension.id]) !== null);
            const primary = dimensions.find((dimension) => dimension.id === question.dimension);
            const primaryScore = primary ? dimensionScores[primary.id] : null;
            const nearest = anchorText(primary?.anchors, primaryScore);
            const questionScore = formatScore(response.score);
            const assessed = questionScore !== null || scoredDimensions.length > 0;
            const reasonCode = response.not_assessed_reason;
            const confidenceReason = (response.confidence?.reasons || [])[0];
            const storedReason = String(response.score_reason || "").trim();
            const reason = !assessed
              ? NOT_ASSESSED_COPY[reasonCode] || storedReason || confidenceReason || "This answer was not assessed."
              : storedReason || reasonFromScores(dimensions, dimensionScores);
            return (
              <div className="answer-block" key={responseIndex}>
                <h4>Transcript</h4>
                {explain ? (
                  <Transcript text={response.response_text} />
                ) : (
                  <p className="transcript">{response.response_text || "No transcript was saved."}</p>
                )}
                {feedback ? (
                  <>
                    <h4>Feedback</h4>
                    <p>{feedback}</p>
                  </>
                ) : null}
                {explain ? (
                  <section className="score-reason" aria-label="Score and reason">
                    <h4>Score and reason</h4>
                    <p className="question-score">{assessed ? `${questionScore || formatScore(scoredDimensions[0] && dimensionScores[scoredDimensions[0].id])}/10` : "Not assessed"}</p>
                    {assessed && scoredDimensions.length > 0 ? (
                      <div className="chip-row">
                        {scoredDimensions.map((dimension) => (
                          <ScoreChip key={dimension.id} label={dimension.label} value={dimensionScores[dimension.id]} />
                        ))}
                      </div>
                    ) : null}
                    {reason ? <p className="score-reason-text">{reason}</p> : null}
                    {assessed && evidence ? <p className="muted">Evidence: “{evidence}”</p> : null}
                  </section>
                ) : (
                  <>
                    {evidence ? (
                      <>
                        <h4>Evidence</h4>
                        <p>“{evidence}”</p>
                      </>
                    ) : null}
                    <div className="chip-row">
                      {scoredDimensions.map((dimension) => (
                        <ScoreChip key={dimension.id} label={dimension.label} value={dimensionScores[dimension.id]} />
                      ))}
                    </div>
                    {nearest ? <p className="muted">Nearest anchor: {nearest}</p> : null}
                    {improve ? (
                      <>
                        <h4>What to improve</h4>
                        <p>{improve}</p>
                      </>
                    ) : null}
                  </>
                )}
                {explain ? <ScoreExplain interviewId={report.interview_id} response={response} /> : null}
              </div>
            );
          })}
        </article>
      ))}

      <section className="summary-card">
        <h3>Strengths</h3>
        {strengths.length > 0 ? (
          <ul className="plain-list">
            {strengths.map((item, index) => (
              <li key={index}>{item}</li>
            ))}
          </ul>
        ) : (
          <p className="empty-state">
            No standout strengths yet. Answers scored 8.0/10 or higher are collected here.
          </p>
        )}
        {improvements.length > 0 && (
          <>
            <h3>Lower-scoring answers</h3>
            <ul className="plain-list">
              {improvements.map((item, index) => (
                <li key={index}>{item}</li>
              ))}
            </ul>
          </>
        )}
      </section>
    </div>
  );
}
