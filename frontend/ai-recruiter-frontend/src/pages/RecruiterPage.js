import { useCallback, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import axios from "axios";
import {
  API_URL,
  authHeaders,
  candidateLink,
  formatScore,
  friendlyError,
  getRecruiterToken,
  setRecruiterToken,
} from "../api";
import ColdStart from "../components/ColdStart";
import CopyButton from "../components/CopyButton";

const FALLBACK_EVALUATION = [
  { id: "problem_solving", label: "Problem solving", description: "Turns an unclear situation into options, chooses one, and says how they would know it worked." },
  { id: "communication", label: "Communication", description: "Makes the point easy to follow and backs it with a concrete example." },
  { id: "role_knowledge", label: "Role knowledge", description: "Shows sound judgment about the work this role actually does." },
  { id: "ownership", label: "Ownership and impact", description: "Names what they personally decided or did, and the result that followed." },
  { id: "collaboration", label: "Collaboration", description: "Works with the other people the role depends on and handles disagreement without losing the goal." },
];

function normalized(value) {
  return String(value || "").toLowerCase().replace(/[-\s]+/g, "_");
}

export function questionTexts(item, generated) {
  const attached = Array.isArray(item?.questions) ? item.questions : [];
  const fromAttached = attached
    .map((question) => (typeof question === "string" ? question : question?.question_text))
    .map((text) => (text || "").trim())
    .filter(Boolean);
  if (fromAttached.length) return fromAttached;
  const id = normalized(item?.id);
  const label = String(item?.label || "").toLowerCase();
  return (generated || [])
    .filter((question) => {
      if (question?.is_follow_up) return false;
      const dimension = normalized(question?.dimension || question?.question_type);
      const category = String(question?.category || "").toLowerCase();
      return dimension === id || category === label || normalized(category) === id;
    })
    .map((question) => (question?.question_text || "").trim())
    .filter(Boolean);
}

export function readyRows(evaluation, generated) {
  return (evaluation || [])
    .map((item) => ({
      id: item.id || item.label,
      label: item.label,
      lines: questionTexts(item, generated),
    }))
    .filter((item) => item.label && item.lines.length);
}

export default function RecruiterPage() {
  const [access, setAccess] = useState({ auth_required: false });
  const [token, setToken] = useState(getRecruiterToken());
  const [passcode, setPasscode] = useState("");
  const [authError, setAuthError] = useState("");
  const [setupMessage, setSetupMessage] = useState("");
  const [signingIn, setSigningIn] = useState(false);

  const [searchParams] = useSearchParams();
  const requested = searchParams.get("view");
  const [desk, setDesk] = useState(requested === "reports" || requested === "create" ? requested : "home");
  const [jdText, setJdText] = useState("");
  const [resumeText, setResumeText] = useState("");
  const [jdFile, setJdFile] = useState(null);
  const [resumeFile, setResumeFile] = useState(null);
  const [interviewId, setInterviewId] = useState("");
  const [evaluation, setEvaluation] = useState([]);
  const [questions, setQuestions] = useState([]);
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState("");

  const [query, setQuery] = useState("");
  const [interviews, setInterviews] = useState([]);
  const [listReady, setListReady] = useState(false);
  const [listError, setListError] = useState("");

  const authRequired = Boolean(access?.auth_required);
  const signedIn = !authRequired || Boolean(token);

  useEffect(() => {
    if (requested === "reports" || requested === "create") setDesk(requested);
  }, [requested]);

  useEffect(() => {
    let cancelled = false;
    axios
      .get(`${API_URL}/recruiter/access`, { timeout: 90000 })
      .then((response) => {
        if (!cancelled) setAccess(response.data);
      })
      .catch(() => {
        if (!cancelled) setAccess({ auth_required: false });
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const loadInterviews = useCallback(async () => {
    try {
      const response = await axios.get(`${API_URL}/interview/search`, {
        headers: authHeaders(),
        params: { q: query || undefined, status: "completed" },
        timeout: 90000,
      });
      setInterviews(Array.isArray(response.data) ? response.data : []);
      setListReady(true);
      setListError("");
      setSetupMessage("");
    } catch (error) {
      if (error.response?.status === 401) {
        setRecruiterToken("");
        setToken("");
        setAccess({ auth_required: true });
        setAuthError("Please sign in again to continue.");
        return;
      }
      const message = friendlyError(error, "The interview list could not be loaded.");
      if (error.response?.status === 503) setSetupMessage(message);
      else setListError(message);
    }
  }, [query]);

  useEffect(() => {
    if (signedIn) loadInterviews();
  }, [signedIn, loadInterviews]);

  async function signIn(event) {
    event.preventDefault();
    setSigningIn(true);
    setAuthError("");
    setSetupMessage("");
    try {
      const response = await axios.post(`${API_URL}/recruiter/login`, { passcode }, { timeout: 90000 });
      setRecruiterToken(response.data.token);
      setToken(response.data.token);
      setPasscode("");
    } catch (error) {
      const message = friendlyError(error, "Sign-in failed. Please try again.");
      if (error.response?.status === 503) setSetupMessage(message);
      else setAuthError(message);
    } finally {
      setSigningIn(false);
    }
  }

  function signOut() {
    setRecruiterToken("");
    setToken("");
    setInterviews([]);
  }

  function attachmentError(file) {
    if (!file) return "";
    if (!/\.(pdf|docx|txt)$/i.test(file.name || "")) return "Attach a PDF, DOCX, or TXT file.";
    if (file.size > 5 * 1024 * 1024) return "That file is too large. Please keep it under 5 MB.";
    return "";
  }

  async function createInterview(event) {
    event.preventDefault();
    const jdProblem = attachmentError(jdFile);
    const resumeProblem = attachmentError(resumeFile);
    if (jdProblem || resumeProblem) {
      setFormError(jdProblem || resumeProblem);
      return;
    }
    if (!(jdText.trim() || jdFile) || !(resumeText.trim() || resumeFile)) {
      setFormError("A job description and a resume are both required. Paste each one or attach a file.");
      return;
    }
    setBusy(true);
    setFormError("");
    setReady(false);
    setQuestions([]);
    try {
      const form = new FormData();
      if (jdFile) form.append("jd_file", jdFile);
      if (jdText.trim()) form.append("jd_text", jdText.trim());
      if (resumeFile) form.append("resume_file", resumeFile);
      if (resumeText.trim()) form.append("resume_text", resumeText.trim());
      const created = await axios.post(`${API_URL}/interview/create`, form, {
        headers: authHeaders(),
        timeout: 120000,
      });
      setInterviewId(created.data.interview_id);
      setEvaluation(created.data.evaluation?.length ? created.data.evaluation : FALLBACK_EVALUATION);
      setQuestions(Array.isArray(created.data.questions) ? created.data.questions : []);
      setReady(true);
      loadInterviews();
    } catch (error) {
      setFormError(friendlyError(error, "The interview could not be created."));
    } finally {
      setBusy(false);
    }
  }

  if (!signedIn) {
    return (
      <div className="page narrow">
        <p className="eyebrow">Recruiter</p>
        <h1>Recruiter sign in</h1>
        <p className="lede">
          This passcode is shared by the hiring team. Candidates with an interview link never see this page.
        </p>
        {setupMessage ? <div className="alert alert-setup">{setupMessage}</div> : null}
        {authError ? <div className="alert alert-error">{authError}</div> : null}
        <form className="card" onSubmit={signIn}>
          <label htmlFor="passcode">Passcode</label>
          <input
            id="passcode"
            type="password"
            autoComplete="current-password"
            value={passcode}
            onChange={(event) => setPasscode(event.target.value)}
            disabled={signingIn || Boolean(setupMessage)}
          />
          <button className="btn btn-primary" type="submit" disabled={signingIn || !passcode.trim() || Boolean(setupMessage)}>
            {signingIn ? "Signing in…" : "Sign in"}
          </button>
        </form>
      </div>
    );
  }

  const shareLink = interviewId ? candidateLink(interviewId) : "";
  const dimensions = evaluation.length ? evaluation : FALLBACK_EVALUATION;
  const asked = readyRows(dimensions, questions);
  const canCreate = Boolean((jdText.trim() || jdFile) && (resumeText.trim() || resumeFile));

  return (
    <div className={desk === "home" ? "page desk-home" : "page"}>
      <ColdStart active={busy} />
      <div className="interview-top">
        <div>
          <p className="eyebrow">Recruiter</p>
          <h1>Interviews</h1>
        </div>
        {authRequired ? (
          <button type="button" className="btn btn-ghost" onClick={signOut}>
            Sign out
          </button>
        ) : null}
      </div>
      <p className="lede">Create an interview from a job description and a resume, or open a finished report.</p>
      {setupMessage ? <div className="alert alert-setup">{setupMessage}</div> : null}

      {desk === "home" ? (
        <div className="desk-actions">
          <button type="button" className="btn btn-primary desk-cta" onClick={() => setDesk("create")}>
            Create new interview
          </button>
          <p className="desk-or">or</p>
          <button type="button" className="btn btn-secondary desk-cta" onClick={() => setDesk("reports")}>
            View candidate reports
          </button>
        </div>
      ) : (
        <button type="button" className="text-button desk-back" onClick={() => setDesk("home")}>
          Back
        </button>
      )}

      {formError && desk === "create" ? <div className="alert alert-error">{formError}</div> : null}

      {desk === "create" ? (
      <form className="card" onSubmit={createInterview}>
        <h2>New interview</h2>
        <label htmlFor="jd-text">Job description</label>
        <textarea
          id="jd-text"
          value={jdText}
          onChange={(event) => setJdText(event.target.value)}
          placeholder="Paste the job description"
          disabled={busy}
        />
        <label htmlFor="jd-file">Or attach the job description</label>
        <input
          id="jd-file"
          type="file"
          accept=".pdf,.docx,.txt,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain"
          disabled={busy}
          onChange={(event) => setJdFile(event.target.files?.[0] || null)}
        />
        {jdFile ? <p className="muted">{jdFile.name}</p> : null}
        <label htmlFor="resume-text">Resume</label>
        <textarea
          id="resume-text"
          value={resumeText}
          onChange={(event) => setResumeText(event.target.value)}
          placeholder="Paste the resume"
          disabled={busy}
        />
        <label htmlFor="resume-file">Or attach the resume</label>
        <input
          id="resume-file"
          type="file"
          accept=".pdf,.docx,.txt,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain"
          disabled={busy}
          onChange={(event) => setResumeFile(event.target.files?.[0] || null)}
        />
        {resumeFile ? <p className="muted">{resumeFile.name}</p> : null}
        <button className="btn btn-primary" type="submit" disabled={busy || !canCreate}>
          {busy ? "Working…" : "Create interview"}
        </button>
      </form>
      ) : null}

      {desk === "create" && ready && interviewId && (
        <section className="card ready-card">
          <h2>Interview is ready. Questions are ready.</h2>
          <p>{asked.length ? "The candidate will be asked:" : "The candidate will be evaluated on:"}</p>
          <ul className="dimension-list">
            {asked.length
              ? asked.map((item) => (
                  <li key={item.id || item.label}>
                    <strong>{item.label}</strong>
                    {item.lines.map((line, index) => (
                      <span key={`${item.id}-${index}`}>{line}</span>
                    ))}
                  </li>
                ))
              : dimensions.map((item) => (
                  <li key={item.id || item.label}>
                    <strong>{item.label}</strong>
                    <span>{item.description}</span>
                  </li>
                ))}
          </ul>
          <h3>Send this link to the candidate</h3>
          <p className="interview-link-label">Interview link</p>
          <div className="id-row">
            <code>{shareLink}</code>
            <CopyButton text={shareLink} label="Copy link" />
          </div>
        </section>
      )}

      {desk === "reports" ? (
      <section className="card">
        <h2>View candidate reports</h2>
        <label htmlFor="interview-search">Search</label>
        <input
          id="interview-search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Name, role, or link"
        />
        {listError ? <div className="alert alert-error">{listError}</div> : null}
        {listReady && interviews.length === 0 ? <p className="empty-state">No reports match this view yet.</p> : null}
        <ul className="interview-list">
          {interviews.filter((interview) => interview.status === "completed").map((interview) => {
            const score = formatScore(interview.overall_score);
            const title = interview.candidate_name || "Candidate";
            return (
              <li key={interview.interview_id}>
                <div>
                  <strong>{title}</strong>
                  <p className="muted">{score ? `${score}/10` : "Not assessed"}</p>
                </div>
                <div className="controls">
                  <Link className="btn btn-secondary" to={`/recruiter/interviews/${interview.interview_id}`}>
                    View candidate report
                  </Link>
                  <CopyButton text={candidateLink(interview.interview_id)} label="Copy link" />
                </div>
              </li>
            );
          })}
        </ul>
      </section>
      ) : null}
    </div>
  );
}
