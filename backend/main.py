from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy import or_
import json
import logging
import os
import time
import uuid
import requests
from datetime import datetime
from typing import Optional

from file_processing import (
    extract_candidate_info,
    extract_job_details,
    extract_upload_text,
    process_jd_file,
    process_resume_file,
    short_role_title,
)
from question_generation import (
    NOT_ASSESSED_REASONS,
    PROMPT_VERSION,
    analyze_response,
    derive_score_reason,
    generate_interview_questions,
    generate_next_main_question,
    not_assessed_reason,
)
from rubric import DIMENSION_LABELS, aggregate, infer_role, infer_role_from_documents, rubric_for
from confidence import assess_confidence
from feedback_export import feedback_csv
import observability
from models import (
    CandidateResponse,
    CandidateResume,
    InterviewQuestion,
    InterviewSession,
    JobDescription,
    RecruiterFeedback,
)
from database import build_session_factory
from auth import TOKEN_TTL_SECONDS, issue_token, recruiter_auth_required, recruiter_passcode, require_recruiter
from settings import (
    ELEVENLABS_API_KEY,
    ELEVENLABS_MODEL_ID,
    ELEVENLABS_VOICE_ID,
    GROQ_API_KEY,
    OPENAI_API_KEY,
    ai_stub_enabled,
    missing_ai_keys,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# The process must boot when a provider key is absent so uploads, session
# lookup, and health checks still run. Routes that call a provider return 503.
_missing_keys = missing_ai_keys()
if _missing_keys:
    logger.warning(
        "Missing environment variables: %s. Endpoints that need them return HTTP 503 until they are set.",
        ", ".join(_missing_keys),
    )

app = FastAPI(title="AI Recruiter API")

_default_origins = [
    "https://ai-recruiter-one-sigma.vercel.app",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:3001",
    "http://127.0.0.1:3001",
]
_extra_origins = [item.strip() for item in os.getenv("CORS_ORIGINS", "").split(",") if item.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_default_origins + _extra_origins,
    allow_origin_regex=r"https://.*\.vercel\.app",
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Interview-Status", "X-Total-Questions", "X-Answered-Questions"],
)

engine, SessionLocal, NORMALIZED_DATABASE_URL = build_session_factory()
logger.info("Database ready (%s)", NORMALIZED_DATABASE_URL.split("://", 1)[0])
observability.start_background_check()

ALLOWED_DOCUMENT_TYPES = {".pdf", ".docx", ".txt"}
MAX_FILE_SIZE = 5 * 1024 * 1024
MAX_AUDIO_BYTES = 5 * 1024 * 1024
MOCK_CANDIDATE_NAME = "Mock Candidate"

_SILENCE_PATH = os.path.join(os.path.dirname(__file__), "assets", "silence.mp3")
with open(_SILENCE_PATH, "rb") as _silence_file:
    SILENT_MP3 = _silence_file.read()


class LoginBody(BaseModel):
    passcode: str


class FeedbackBody(BaseModel):
    vote: str
    reason: Optional[str] = None
    score_override: Optional[float] = None
    note: Optional[str] = None


class TurnEventBody(BaseModel):
    event: str
    detail: str = ""


_TURN_EVENTS = {"listening_started", "playback_failed", "upload_started"}


FEEDBACK_REASONS = {
    "score_too_high",
    "score_too_low",
    "evidence_not_in_answer",
    "bad_question",
    "transcription_error",
    "other",
}
FALLBACK_LABELS = {
    "scoring_unavailable": "Scoring unavailable",
    "thin_analysis": "Thin answer",
    "default_questions": "Default questions",
}


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@app.get("/")
async def root():
    return {"message": "Welcome to the AI Recruiter API"}


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "observability": {
            "traces": observability.tracing_enabled(),
            "langfuse": observability.langfuse_configured(),
        },
    }


@app.post("/recruiter/langfuse/test")
async def langfuse_connectivity_test(_: None = Depends(require_recruiter)):
    """Send one span to Langfuse and return its status. The body has no secrets."""
    return observability.send_test_trace()


@app.post("/recruiter/login")
async def recruiter_login(body: LoginBody):
    expected = recruiter_passcode()
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="Recruiter access is not configured. Set RECRUITER_PASSCODE on the server.",
        )
    supplied = body.passcode or ""
    # compare_digest requires equal types; length differences return False.
    import hmac

    if not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="That passcode is incorrect.")
    return {
        "token": issue_token(expected),
        "token_type": "bearer",
        "expires_in": TOKEN_TTL_SECONDS,
    }


def validate_file(file: UploadFile, allowed_types: set, max_size: int) -> None:
    file_ext = os.path.splitext(file.filename or "")[1].lower()
    if file_ext not in allowed_types:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid file type. Allowed types are: {', '.join(sorted(allowed_types))}",
        )
    # Browsers sometimes omit the type for an otherwise valid document.
    # Only reject an explicit mismatch.
    content_type = (file.content_type or "").lower()
    if content_type and not content_type.startswith(("application/", "text/")):
        raise HTTPException(status_code=400, detail="Invalid content type. Must be a document file.")
    try:
        file_size = len(file.file.read())
        file.file.seek(0)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="The file could not be read.") from exc
    if file_size > max_size:
        raise HTTPException(
            status_code=400,
            detail=f"That file is too large. Please keep it under {max_size / 1024 / 1024:.0f} MB.",
        )


def _get_interview_or_404(db: Session, interview_id: str) -> InterviewSession:
    interview = (
        db.query(InterviewSession)
        .filter(InterviewSession.id == (interview_id or "").strip())
        .first()
    )
    if not interview:
        raise HTTPException(status_code=404, detail="Interview not found")
    return interview


def _ordered_questions(interview: InterviewSession):
    return sorted(interview.questions, key=lambda question: question.sequence_number or 0)


def _is_mock(interview: InterviewSession) -> bool:
    resume = interview.candidate_resume
    return bool(resume and resume.candidate_name == MOCK_CANDIDATE_NAME)


def _mean(values):
    numbers = [float(value) for value in values if value is not None]
    if not numbers:
        return None
    return sum(numbers) / len(numbers)


def _recommendation(overall):
    if overall is None:
        return "Not enough answers to recommend yet"
    if overall >= 7:
        return "Recommended for next round"
    if overall < 5:
        return "Consider other candidates"
    return "Requires further evaluation"


def _latest_feedback(interview: InterviewSession) -> dict:
    latest = {}
    entries = list(getattr(interview, "feedback_entries", None) or [])
    entries.sort(key=lambda row: (row.created_at or datetime.min, row.id or ""))
    for row in entries:
        latest[row.response_id] = row
    return latest


def _feedback_payload(row: Optional[RecruiterFeedback]) -> Optional[dict]:
    if row is None:
        return None
    return {
        "vote": row.vote,
        "reason": row.reason,
        "score_override": row.score_override,
        "note": row.note,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def _text_from_upload(upload: Optional[UploadFile]) -> str:
    if upload is None or not (upload.filename or "").strip():
        return ""
    content = await upload.read()
    return extract_upload_text(content, upload.filename or "")


def _open_trace(interview: InterviewSession):
    rubric = interview.rubric if isinstance(interview.rubric, dict) else {}
    return observability.interview(
        interview.id,
        candidate_name=_candidate_label(interview),
        role_family=interview.role_family or rubric.get("role_family") or "",
        role_label=rubric.get("role_label") or "",
        prompt_version=interview.prompt_version or PROMPT_VERSION,
    )


def _apply_generation_meta(interview: InterviewSession, summary: Optional[dict]) -> None:
    interview.trace_id = interview.trace_id or observability.trace_id_for(interview.id)
    interview.prompt_version = interview.prompt_version or PROMPT_VERSION
    if not summary:
        return
    if summary.get("model"):
        interview.model = summary["model"]
    if summary.get("latency_ms"):
        interview.latency_ms = int(interview.latency_ms or 0) + int(summary["latency_ms"])
    if isinstance(summary.get("cost_usd"), (int, float)):
        interview.cost_usd = round(float(interview.cost_usd or 0) + float(summary["cost_usd"]), 6)
    if summary.get("fallback_used"):
        interview.fallback_used = summary["fallback_used"]


def build_report(interview: InterviewSession, include_documents: bool = True) -> dict:
    questions = _ordered_questions(interview)
    questions_with_responses = []
    answered_questions = 0
    strengths = []
    improvements = []
    per_answer_scores = []
    legacy_answers = False
    technical_values = []
    clarity_values = []
    cultural_values = []

    feedback_by_response = _latest_feedback(interview)
    for question in questions:
        responses = []
        for response in question.responses:
            feedback = _feedback_payload(feedback_by_response.get(response.id))
            confidence = assess_confidence(
                response.response_text,
                response.evidence,
                response.dimension_scores,
                response.fallback_used,
            )
            responses.append(
                {
                    "id": response.id,
                    "response_text": response.response_text,
                    "score": response.score,
                    "timestamp": response.timestamp.isoformat() if response.timestamp else None,
                    "ai_feedback": response.ai_feedback or "",
                    "technical_accuracy": response.technical_accuracy,
                    "clarity_score": response.clarity_score,
                    "improvement_suggestions": response.improvement_suggestions or "",
                    "keywords_matched": response.keywords_matched,
                    "trace_id": response.trace_id,
                    "model": response.model,
                    "latency_ms": response.latency_ms,
                    "cost_usd": response.cost_usd,
                    "fallback_used": response.fallback_used,
                    "fallback_label": FALLBACK_LABELS.get(response.fallback_used or "", None),
                    "prompt_version": response.prompt_version,
                    "confidence": confidence,
                    "feedback": feedback,
                }
            )
            if response.score is not None and response.score >= 8 and (response.ai_feedback or "").strip():
                strengths.append(response.ai_feedback.strip())
            if response.score is not None and response.score < 6 and (response.improvement_suggestions or "").strip():
                improvements.append(response.improvement_suggestions.strip())
            if response.dimension_scores:
                per_answer_scores.append(response.dimension_scores)
            elif response.technical_accuracy is not None or response.clarity_score is not None:
                legacy_answers = True
            if response.technical_accuracy is not None:
                technical_values.append(response.technical_accuracy)
            if response.clarity_score is not None:
                clarity_values.append(response.clarity_score)
            if (question.question_type or "").lower() == "cultural-fit" and response.score is not None:
                cultural_values.append(response.score)
            reason_code = not_assessed_reason(
                question.question_text,
                response.response_text or "",
                no_speech=(response.response_text or "").lower().startswith("the candidate did not speak"),
                job_text=interview.job_description.content if interview.job_description else "",
            )
            stored_reason = (getattr(response, "score_reason", None) or "").strip()
            if reason_code:
                display_reason = NOT_ASSESSED_REASONS.get(reason_code) or stored_reason
            elif stored_reason:
                display_reason = stored_reason
            else:
                reason_dims = []
                if isinstance(interview.rubric, dict):
                    reason_dims = interview.rubric.get("dimensions") or []
                if not reason_dims:
                    reason_dims = rubric_for(interview.role_family or "general")["dimensions"]
                display_reason = derive_score_reason(response.dimension_scores, reason_dims)
            responses[-1]["evidence"] = response.evidence or ""
            responses[-1]["score_reason"] = display_reason
            responses[-1]["dimension_scores"] = response.dimension_scores or {}
            responses[-1]["not_assessed_reason"] = reason_code
        if responses:
            answered_questions += 1
        main_index = question.main_index or question.sequence_number
        progress_label = "Follow-up" if question.is_follow_up else f"Question {main_index}"
        questions_with_responses.append(
            {
                "id": question.id,
                "question_text": question.question_text,
                "question_type": question.question_type,
                "category": question.category,
                "sequence_number": question.sequence_number,
                "main_index": main_index,
                "is_follow_up": bool(question.is_follow_up),
                "dimension": question.dimension,
                "progress_label": progress_label,
                "is_modified": question.is_modified,
                "original_question": question.original_question if question.is_modified else None,
                "expected_answer_keywords": question.expected_answer_keywords,
                "scoring_rubric": question.scoring_rubric,
                "responses": responses,
            }
        )

    mode = interview.question_mode or "preset"
    mains = [question for question in questions if not question.is_follow_up]
    main_answered = sum(1 for question in mains if question.responses)
    if mode == "dynamic":
        total_questions = _dynamic_target(interview)
    else:
        total_questions = len(mains) or interview.main_question_target or 1
    technical = _mean(technical_values)
    communication = _mean(clarity_values)
    cultural = _mean(cultural_values)
    role = interview.role_family or infer_role(interview.job_description.title if interview.job_description else "")
    plan = interview.rubric or rubric_for(role)
    if per_answer_scores:
        rolled = aggregate(per_answer_scores, role)
        overall = rolled["overall"]
        if overall is None and interview.overall_score:
            overall = interview.overall_score
        recommendation = rolled["recommendation"]
        dimension_scores = rolled["dimensions"]
        legacy = False
        if technical is None:
            technical = dimension_scores.get("role_knowledge")
        if communication is None:
            communication = dimension_scores.get("communication")
        if cultural is None:
            cultural = dimension_scores.get("collaboration")
    else:
        if technical is not None and communication is not None:
            overall = (technical + communication) / 2
        else:
            overall = technical if technical is not None else communication
        recommendation = _recommendation(overall)
        dimension_scores = {}
        legacy = True

    job = interview.job_description
    resume = interview.candidate_resume
    report = {
        "interview_id": interview.id,
        "status": interview.status,
        "is_mock": _is_mock(interview),
        "question_mode": mode,
        "role_family": plan.get("role_family") if isinstance(plan, dict) else role,
        "progress": {
            "total_questions": total_questions,
            "answered_questions": main_answered,
            "completion_percentage": (main_answered / total_questions * 100) if total_questions else 0,
        },
        "timing": {
            "created_at": interview.created_at.isoformat() if interview.created_at else None,
            "scheduled_datetime": interview.scheduled_datetime.isoformat() if interview.scheduled_datetime else None,
            "actual_start_time": interview.actual_start_time.isoformat() if interview.actual_start_time else None,
            "actual_end_time": interview.actual_end_time.isoformat() if interview.actual_end_time else None,
            "duration_minutes": (
                (interview.actual_end_time - interview.actual_start_time).total_seconds() / 60
                if interview.actual_end_time and interview.actual_start_time
                else None
            ),
        },
        "job_description": {
            "id": job.id if job else None,
            "title": _public_title(job) if job else None,
            "company": job.company if job else None,
        },
        "candidate": {
            "id": resume.id if resume else None,
            "name": _candidate_label(interview),
            "email": resume.email if resume else None,
        },
        "scoring": {
            "overall_score": overall,
            "technical_score": technical,
            "communication_score": communication,
            "cultural_fit_score": cultural,
            "dimension_scores": dimension_scores,
            "rubric": plan,
            "legacy": legacy,
            "score_scale": 10,
            "score_note": (
                "Each dimension is scored from 1 to 10 only when the answer contains evidence for it. "
                "Dimensions with no evidence are left blank. The overall score weights the assessed "
                "dimensions for this role. A single answer can sit above or below that overall score."
                if not legacy
                else (
                    "This interview used the earlier scorecard. The question score is relevance. "
                    "The overall score averages technical accuracy and communication, both out of 10."
                )
            ),
        },
        "questions": questions_with_responses,
        "observability": {
            "trace_id": interview.trace_id,
            # The Langfuse URL stays on the connectivity check. Recruiter reports do not show it.
            "trace_url": None,
            "prompt_version": interview.prompt_version,
            "model": interview.model,
            "latency_ms": interview.latency_ms,
            "cost_usd": interview.cost_usd,
            "fallback_used": interview.fallback_used,
            "fallback_label": FALLBACK_LABELS.get(interview.fallback_used or "", None),
            "langfuse": observability.langfuse_configured(),
        },
        "interview_summary": {
            "strengths": strengths,
            "areas_for_improvement": improvements,
            "overall_recommendation": recommendation,
        },
    }
    if include_documents:
        report["job_description"]["content"] = job.content if job else None
        report["job_description"]["requirements"] = job.requirements if job else None
        report["candidate"]["skills"] = resume.skills if resume else None
        report["candidate"]["experience"] = resume.experience if resume else None
    return report


def _candidate_view(interview: InterviewSession) -> dict:
    questions = _ordered_questions(interview)
    answered_ids = {response.question_id for response in (interview.responses or [])}
    current = next((question for question in questions if question.id not in answered_ids), None)
    mode = interview.question_mode or "preset"
    mains = [question for question in questions if not question.is_follow_up]
    total_main = _dynamic_target(interview) if mode == "dynamic" else max(len(mains), 1)
    ready = interview.status in {"ready", "in_progress"} and current is not None
    if interview.status == "completed":
        ready = False
        current = None
    progress_label = None
    main_index = None
    if current:
        main_index = current.main_index or current.sequence_number
        if current.is_follow_up:
            progress_label = "Follow-up"
        else:
            progress_label = f"Question {main_index} of {total_main}"
    return {
        "interview_id": interview.id,
        "status": interview.status,
        "job_title": _public_title(interview.job_description),
        "company": interview.job_description.company if interview.job_description else None,
        "is_mock": _is_mock(interview),
        "question_mode": mode,
        "total_questions": total_main,
        "main_question_target": total_main,
        "answered_questions": len(answered_ids),
        "candidate_name": _candidate_label(interview),
        "current_question": None
        if not current
        else {
            "id": current.id,
            "sequence_number": current.sequence_number,
            "main_index": main_index,
            "is_follow_up": bool(current.is_follow_up),
            "progress_label": progress_label,
            "question_text": current.question_text,
            "question_type": current.question_type,
            "dimension": current.dimension,
        },
        "ready": ready,
    }


@app.post("/upload/jd")
async def upload_jd(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _: None = Depends(require_recruiter),
):
    try:
        validate_file(file, ALLOWED_DOCUMENT_TYPES, MAX_FILE_SIZE)
        processed_data = await process_jd_file(file)
        jd_id = str(uuid.uuid4())
        jd = JobDescription(
            id=jd_id,
            content=processed_data["content"],
            file_name=file.filename,
            file_type=os.path.splitext(file.filename or "")[1].lower(),
            title=processed_data["title"],
            company=processed_data["company"],
            requirements=processed_data.get("metadata", {}),
        )
        db.add(jd)
        db.commit()
        return {
            "jd_id": jd_id,
            "title": processed_data["title"],
            "company": processed_data["company"],
            "file_name": file.filename,
            "file_size": len(processed_data["content"]),
            "message": "Job description uploaded successfully",
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error("Error uploading JD: %s", exc)
        raise HTTPException(status_code=500, detail="The job description could not be processed.")
    finally:
        await file.close()


@app.post("/upload/resume")
async def upload_resume(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _: None = Depends(require_recruiter),
):
    try:
        validate_file(file, ALLOWED_DOCUMENT_TYPES, MAX_FILE_SIZE)
        processed_data = await process_resume_file(file)
        resume_id = str(uuid.uuid4())
        resume = CandidateResume(
            id=resume_id,
            content=processed_data["content"],
            file_name=file.filename,
            file_type=os.path.splitext(file.filename or "")[1].lower(),
            candidate_name=processed_data["candidate_name"],
            email=processed_data["email"],
            skills=processed_data.get("skills", []),
            experience=processed_data.get("experience", []),
        )
        db.add(resume)
        db.commit()
        return {
            "resume_id": resume_id,
            "candidate_name": processed_data["candidate_name"],
            "email": processed_data["email"],
            "file_name": file.filename,
            "file_size": len(processed_data["content"]),
            "message": "Resume uploaded successfully",
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error("Error uploading resume: %s", exc)
        raise HTTPException(status_code=500, detail="The resume could not be processed.")
    finally:
        await file.close()


QUESTION_LIMIT = 4
# Interviews created before role knowledge was removed stored five questions.
_LEGACY_QUESTION_CAP = 5
DOCUMENTS_REQUIRED = "A job description and a resume are both required."
CLOSING_LINE = "That's the end of the interview. Thank you for your time."
_PLACEHOLDER_NAMES = {"", "unknown candidate", "mock candidate"}


def _question_dimension(question: dict) -> str:
    raw = str(question.get("dimension") or question.get("question_type") or "").strip().lower()
    raw = raw.replace("-", "_").replace(" ", "_")
    if raw in DIMENSION_LABELS:
        return raw
    category = str(question.get("category") or question.get("assesses") or "").strip().lower()
    for key, label in DIMENSION_LABELS.items():
        if category == label.lower() or category.replace("-", "_").replace(" ", "_") == key:
            return key
    return raw


def _evaluation(plan: dict, questions: Optional[list] = None) -> list:
    """Rubric categories plus the question text that will actually be asked.

    id, label, and description stay so older clients keep working. questions
    lists every main question for that category, including fallbacks.
    """
    grouped = {item["id"]: [] for item in plan.get("dimensions") or []}
    extras = []
    for question in questions or []:
        if question.get("is_follow_up"):
            continue
        text = " ".join(str(question.get("question_text") or "").split())
        if not text:
            continue
        entry = {"question_text": text, "fallback": bool(question.get("fallback"))}
        if question.get("id"):
            entry["id"] = question["id"]
        key = _question_dimension(question)
        if key in grouped:
            grouped[key].append(entry)
        else:
            label = str(question.get("category") or key or "Interview question")
            extras.append((label, entry))
    evaluation = [
        {
            "id": item["id"],
            "label": item["label"],
            "description": item["descriptor"],
            "questions": grouped.get(item["id"], []),
        }
        for item in plan.get("dimensions") or []
    ]
    for label, entry in extras:
        evaluation.append({"id": label, "label": label, "description": "", "questions": [entry]})
    return evaluation


async def _generated_questions(jd_content: str, resume_content: str):
    generated = await generate_interview_questions(jd_content or "", resume_content or "")
    opened = []
    for item in generated or []:
        if not str(item.get("question_text") or "").strip():
            continue
        opened.append(item)
        if len(opened) == QUESTION_LIMIT:
            break
    return opened


def _store_generated(db: Session, session_id: str, generated):
    stored = _store_questions(db, session_id, generated)
    for saved, raw in zip(stored, generated):
        saved["fallback"] = bool(raw.get("fallback"))
    return stored


def _dynamic_target(interview: InterviewSession) -> int:
    """New interviews are four questions. An older row may still store five, including role knowledge."""
    try:
        stored = int(interview.main_question_target or QUESTION_LIMIT)
    except (TypeError, ValueError):
        stored = QUESTION_LIMIT
    return max(1, min(stored, _LEGACY_QUESTION_CAP))


def _question_payload(question: InterviewQuestion) -> dict:
    return {
        "id": question.id,
        "question_text": question.question_text,
        "question_type": question.question_type,
        "category": question.category,
        "sequence_number": question.sequence_number,
        "main_index": question.main_index,
        "is_follow_up": bool(question.is_follow_up),
        "dimension": question.dimension,
    }


def _append_question(db: Session, session_id: str, question_data: dict, sequence: int, main_index: int, is_follow_up: bool = False):
    dimension = question_data.get("dimension") or question_data.get("question_type") or "problem_solving"
    question = InterviewQuestion(
        id=str(uuid.uuid4()),
        interview_session_id=session_id,
        question_text=question_data["question_text"],
        question_type=dimension if not is_follow_up else "follow_up",
        category=question_data.get("assesses") or DIMENSION_LABELS.get(dimension, dimension),
        sequence_number=sequence,
        main_index=main_index,
        is_follow_up=is_follow_up,
        dimension=dimension,
        is_generated=bool(question_data.get("is_generated", True)),
        expected_answer_keywords=question_data.get("key_points", ""),
        scoring_rubric={"key_points": question_data.get("key_points", [])},
    )
    db.add(question)
    db.flush()
    return question


def _store_questions(db: Session, session_id: str, generated_questions):
    stored = []
    for idx, question_data in enumerate(generated_questions, 1):
        question = _append_question(
            db,
            session_id,
            question_data,
            sequence=idx,
            main_index=question_data.get("main_index") or idx,
            is_follow_up=bool(question_data.get("is_follow_up")),
        )
        stored.append(_question_payload(question))
    return stored


def _parse_question_list(raw: str):
    if not (raw or "").strip():
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="The question list could not be read.") from exc
    if isinstance(data, dict):
        data = data.get("questions") or []
    if not isinstance(data, list):
        raise HTTPException(status_code=400, detail="The question list could not be read.")
    questions = []
    for item in data:
        if isinstance(item, str):
            text = item.strip()
            dimension = ""
        elif isinstance(item, dict):
            text = str(item.get("question_text") or item.get("text") or "").strip()
            dimension = str(item.get("dimension") or "").strip()
        else:
            continue
        if len(text) < 8:
            continue
        questions.append(
            {
                "question_text": text,
                "question_type": dimension or "problem_solving",
                "dimension": dimension or "problem_solving",
                "assesses": DIMENSION_LABELS.get(dimension, "Interview question"),
                "key_points": "",
                "is_generated": False,
            }
        )
    return questions


@app.get("/recruiter/access")
async def recruiter_access():
    return {"auth_required": recruiter_auth_required()}


def _documents_required():
    raise HTTPException(status_code=400, detail=DOCUMENTS_REQUIRED)


def _candidate_label(interview: InterviewSession) -> str:
    typed = " ".join((getattr(interview, "candidate_display_name", None) or "").split())
    if typed:
        return typed[:80]
    resume = interview.candidate_resume
    name = " ".join(((resume.candidate_name if resume else "") or "").split())
    if name.lower() in _PLACEHOLDER_NAMES:
        return "Candidate"
    return name[:80]


def _public_title(job: Optional[JobDescription]) -> str:
    if job is None:
        return "Role"
    return short_role_title(job.content or "", fallback=(job.title or "Role"))


def _job_from_text(db: Session, content: str, company: Optional[str] = None) -> JobDescription:
    details = extract_job_details(content)
    job = JobDescription(
        id=str(uuid.uuid4()),
        title=short_role_title(content),
        company=company or details["company"],
        content=content,
        file_name=None,
        file_type="text",
    )
    db.add(job)
    db.flush()
    return job


def _resume_from_text(db: Session, content: str, *, practice: bool) -> CandidateResume:
    info = extract_candidate_info(content)
    resume = CandidateResume(
        id=str(uuid.uuid4()),
        candidate_name=MOCK_CANDIDATE_NAME if practice else info["name"],
        email="mock@candidate.com" if practice else (info["email"] or None),
        content=content,
        file_name="practice_resume.txt" if practice else "resume.txt",
        file_type="text",
    )
    db.add(resume)
    db.flush()
    return resume


@app.post("/interview/create")
async def create_interview_session(
    jd_id: str = Form(""),
    resume_id: str = Form(""),
    jd_text: str = Form(""),
    resume_text: str = Form(""),
    question_mode: str = Form("dynamic"),
    main_question_target: int = Form(5),
    role_family: str = Form(""),
    questions_json: str = Form(""),
    jd_file: Optional[UploadFile] = File(None),
    resume_file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
    _: None = Depends(require_recruiter),
):
    try:
        jd_key = (jd_id or "").strip()
        resume_key = (resume_id or "").strip()
        jd_body = (jd_text or "").strip() or await _text_from_upload(jd_file)
        resume_body = (resume_text or "").strip() or await _text_from_upload(resume_file)
        if jd_key or resume_key:
            if not jd_key or not resume_key:
                _documents_required()
            job_description = db.query(JobDescription).filter(JobDescription.id == jd_key).first()
            candidate_resume = db.query(CandidateResume).filter(CandidateResume.id == resume_key).first()
            if not job_description:
                raise HTTPException(status_code=404, detail="Job description not found")
            if not candidate_resume:
                raise HTTPException(status_code=404, detail="Resume not found")
        elif jd_body or resume_body:
            if not jd_body or not resume_body:
                _documents_required()
            job_description = _job_from_text(db, jd_body)
            candidate_resume = _resume_from_text(db, resume_body, practice=False)
        else:
            _documents_required()

        # Older clients may still send a mode, a count, or a role. New interviews ignore them.
        _ = (question_mode, main_question_target, role_family, questions_json)
        plan = rubric_for(
            infer_role_from_documents(
                job_description.title,
                job_description.content,
                candidate_resume.content,
            )
        )
        session_id = str(uuid.uuid4())
        interview_session = InterviewSession(
            id=session_id,
            jd_id=job_description.id,
            resume_id=candidate_resume.id,
            status="ready",
            question_mode="dynamic",
            main_question_target=QUESTION_LIMIT,
            role_family=plan["role_family"],
            rubric=plan,
            scheduled_datetime=datetime.utcnow(),
        )
        db.add(interview_session)
        db.flush()
        with _open_trace(interview_session):
            interview_session.trace_id = observability.trace_id_for(session_id)
            interview_session.prompt_version = PROMPT_VERSION
            generated = await _generated_questions(job_description.content, candidate_resume.content)
            _apply_generation_meta(interview_session, observability.recall("question.generate"))
        questions = _store_generated(db, session_id, generated)
        db.commit()
        return {
            "interview_id": session_id,
            "status": "ready",
            "question_mode": "dynamic",
            "main_question_target": QUESTION_LIMIT,
            "role_family": plan["role_family"],
            "role_label": plan["role_label"],
            "evaluation": _evaluation(plan, questions),
            "candidate_name": candidate_resume.candidate_name,
            "job_title": job_description.title,
            "questions": questions,
            "message": "Interview is ready. Questions are ready.",
        }
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        logger.error("Error creating interview: %s", exc)
        raise HTTPException(status_code=500, detail="The interview could not be created.")


@app.get("/interview/{interview_id}/details")
async def get_interview_details(
    interview_id: str,
    db: Session = Depends(get_db),
    _: None = Depends(require_recruiter),
):
    try:
        interview_session = _get_interview_or_404(db, interview_id)
        return build_report(interview_session, include_documents=True)
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        logger.error("Database error getting interview details: %s", exc)
        raise HTTPException(status_code=500, detail="The interview report could not be loaded.")
    except Exception as exc:
        logger.error("Error getting interview details: %s", exc)
        raise HTTPException(status_code=500, detail="The interview report could not be loaded.")


def _clean_feedback(body: FeedbackBody) -> dict:
    vote = (body.vote or "").strip().lower()
    if vote not in {"up", "down"}:
        raise HTTPException(status_code=400, detail="Vote must be up or down.")
    reason = (body.reason or "").strip() or None
    if reason and reason not in FEEDBACK_REASONS:
        raise HTTPException(status_code=400, detail="Choose a reason from the list.")
    override = body.score_override
    if override is not None:
        try:
            override = float(override)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Score override must be between 1 and 10.") from None
        if override < 1 or override > 10:
            raise HTTPException(status_code=400, detail="Score override must be between 1 and 10.")
    note = " ".join((body.note or "").split()) or None
    if note:
        note = note[:500]
    return {"vote": vote, "reason": reason, "score_override": override, "note": note}


@app.post("/interview/{interview_id}/responses/{response_id}/feedback")
async def save_score_feedback(
    interview_id: str,
    response_id: str,
    body: FeedbackBody,
    db: Session = Depends(get_db),
    _: None = Depends(require_recruiter),
):
    """Store a recruiter verdict and, when Langfuse is configured, score the trace."""
    interview = _get_interview_or_404(db, interview_id)
    response = (
        db.query(CandidateResponse)
        .filter(
            CandidateResponse.id == response_id,
            CandidateResponse.interview_session_id == interview.id,
        )
        .first()
    )
    if response is None:
        raise HTTPException(status_code=404, detail="Answer not found")
    cleaned = _clean_feedback(body)
    row = db.query(RecruiterFeedback).filter(RecruiterFeedback.response_id == response.id).first()
    if row is None:
        row = RecruiterFeedback(
            interview_session_id=interview.id,
            response_id=response.id,
        )
        db.add(row)
    row.vote = cleaned["vote"]
    row.reason = cleaned["reason"]
    row.score_override = cleaned["score_override"]
    row.note = cleaned["note"]
    row.trace_id = response.trace_id or interview.trace_id
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    posted = False
    try:
        posted = observability.record_recruiter_feedback(
            row.trace_id,
            response_id=response.id,
            vote=row.vote,
            reason=row.reason,
            score_override=row.score_override,
            note=row.note,
        )
    except Exception:
        logger.exception("Langfuse score was not recorded")
        posted = False
    return {"feedback": _feedback_payload(row), "langfuse_score": posted}


@app.get("/recruiter/feedback.csv")
async def export_recruiter_feedback(
    db: Session = Depends(get_db),
    _: None = Depends(require_recruiter),
):
    payload = feedback_csv(db)
    return StreamingResponse(
        iter([payload.encode("utf-8")]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=recruiter-feedback.csv"},
    )


@app.get("/interview/{interview_id}/results")
async def get_interview_results(
    interview_id: str,
    db: Session = Depends(get_db),
    authorization: Optional[str] = Header(default=None),
):
    """Practice interviews are readable with the link. Real reports need recruiter sign-in."""
    try:
        interview = _get_interview_or_404(db, interview_id)
        if not _is_mock(interview):
            require_recruiter(authorization)
        return build_report(interview, include_documents=False)
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error getting interview results: %s", exc)
        raise HTTPException(status_code=500, detail="The interview report could not be loaded.")


@app.get("/interview/{interview_id}/session")
async def get_candidate_session(interview_id: str, db: Session = Depends(get_db)):
    interview = _get_interview_or_404(db, interview_id)
    # The candidate page refetches this after every answer. A cached copy would
    # still name question 1, and the interview would listen to that question again.
    return JSONResponse(content=_candidate_view(interview), headers={"Cache-Control": "no-store"})


@app.post("/interview/{interview_id}/candidate")
async def set_candidate_name(
    interview_id: str,
    candidate_name: str = Form(""),
    db: Session = Depends(get_db),
):
    interview = _get_interview_or_404(db, interview_id)
    name = " ".join((candidate_name or "").split())
    if not name:
        raise HTTPException(status_code=400, detail="Enter your name.")
    interview.candidate_display_name = name[:80]
    interview.updated_at = datetime.utcnow()
    db.commit()
    return {"interview_id": interview.id, "candidate_name": interview.candidate_display_name}


@app.post("/interview/{interview_id}/speak")
async def speak_current_question(interview_id: str, db: Session = Depends(get_db)):
    interview = _get_interview_or_404(db, interview_id)
    view = _candidate_view(interview)
    if interview.status == "completed" or not view["current_question"]:
        raise HTTPException(status_code=400, detail="Interview is already completed")
    if not view["ready"]:
        raise HTTPException(status_code=400, detail="This interview is not ready yet.")
    with _open_trace(interview):
        observability.annotate_trace(tags=[f"question:{view['current_question'].get('main_index') or 1}"])
        audio_output = text_to_speech(view["current_question"]["question_text"])
    return StreamingResponse(iter([audio_output]), media_type="audio/mpeg")


@app.post("/interview/{interview_id}/event")
async def record_turn_event(interview_id: str, body: TurnEventBody, db: Session = Depends(get_db)):
    """Client ping for where a turn stopped. The detail is a short reason, not the question."""
    interview = _get_interview_or_404(db, interview_id)
    event = " ".join((body.event or "").split()).lower()
    if event not in _TURN_EVENTS:
        raise HTTPException(status_code=400, detail="Unknown interview event.")
    detail = " ".join((body.detail or "").split())[:120]
    logger.info("Interview turn event interview=%s event=%s detail=%s", interview.id, event, detail)
    return {"ok": True}


def _can_edit_questions(interview: InterviewSession) -> bool:
    if interview.status == "completed":
        return False
    if interview.responses:
        return False
    return interview.status in {"draft", "ready"}


@app.put("/interview/questions/{question_id}")
async def update_interview_question(
    question_id: str,
    question_update: dict,
    db: Session = Depends(get_db),
    authorization: Optional[str] = Header(default=None),
):
    try:
        question = db.query(InterviewQuestion).filter(InterviewQuestion.id == question_id).first()
        if not question:
            raise HTTPException(status_code=404, detail="Question not found")
        interview = _get_interview_or_404(db, question.interview_session_id)
        if not _is_mock(interview):
            require_recruiter(authorization)
        if not _can_edit_questions(interview):
            raise HTTPException(status_code=400, detail="These questions can no longer be edited.")
        if "question_text" in question_update:
            new_text = str(question_update.get("question_text") or "").strip()
            if not new_text:
                raise HTTPException(status_code=400, detail="question_text cannot be empty")
            if not question.is_modified:
                question.original_question = question.question_text
            question.question_text = new_text
            question.is_modified = True
            question.updated_at = datetime.utcnow()
        db.commit()
        return {
            "id": question.id,
            "question_text": question.question_text,
            "question_type": question.question_type,
            "category": question.category,
            "sequence_number": question.sequence_number,
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error("Error updating question: %s", exc)
        raise HTTPException(status_code=500, detail="The question could not be saved.")


@app.post("/interview/{interview_id}/confirm")
async def confirm_interview_questions(
    interview_id: str,
    db: Session = Depends(get_db),
    _: None = Depends(require_recruiter),
):
    try:
        interview = _get_interview_or_404(db, interview_id)
        questions = (
            db.query(InterviewQuestion)
            .filter(InterviewQuestion.interview_session_id == interview.id)
            .all()
        )
        mains = [question for question in questions if not question.is_follow_up]
        if (interview.question_mode or "preset") == "preset" and not 1 <= len(mains) <= 8:
            raise HTTPException(
                status_code=400,
                detail=f"A preset interview needs 1 to 8 questions. Current count: {len(mains)}",
            )
        if (interview.question_mode or "preset") == "preset":
            interview.main_question_target = len(mains)
        interview.status = "ready"
        interview.updated_at = datetime.utcnow()
        db.commit()
        return {
            "interview_id": interview.id,
            "status": "ready",
            "message": "Interview questions confirmed and ready for use",
            "total_questions": len(mains) or interview.main_question_target,
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error("Error confirming interview: %s", exc)
        raise HTTPException(status_code=500, detail="The interview could not be confirmed.")


@app.get("/interview/search")
async def search_interviews(
    candidate_name: str = None,
    company: str = None,
    status: str = None,
    q: str = None,
    date_from: datetime = None,
    date_to: datetime = None,
    db: Session = Depends(get_db),
    _: None = Depends(require_recruiter),
):
    query = db.query(InterviewSession).join(CandidateResume).join(JobDescription)
    if candidate_name:
        query = query.filter(CandidateResume.candidate_name.ilike(f"%{candidate_name}%"))
    if company:
        query = query.filter(JobDescription.company.ilike(f"%{company}%"))
    if status:
        query = query.filter(InterviewSession.status == status)
    if q and q.strip():
        like = f"%{q.strip()}%"
        query = query.filter(
            or_(
                CandidateResume.candidate_name.ilike(like),
                InterviewSession.candidate_display_name.ilike(like),
                JobDescription.company.ilike(like),
                JobDescription.title.ilike(like),
                InterviewSession.id.ilike(like),
            )
        )
    if date_from:
        query = query.filter(InterviewSession.created_at >= date_from)
    if date_to:
        query = query.filter(InterviewSession.created_at <= date_to)
    interviews = query.order_by(InterviewSession.created_at.desc()).all()
    return [
        {
            "interview_id": interview.id,
            "candidate_name": _candidate_label(interview),
            "company": interview.job_description.company if interview.job_description else None,
            "job_title": _public_title(interview.job_description),
            "status": interview.status,
            "created_at": interview.created_at.isoformat() if interview.created_at else None,
            "overall_score": interview.overall_score,
            "is_mock": _is_mock(interview),
            "question_mode": interview.question_mode or "preset",
            "main_question_target": interview.main_question_target,
            "role_family": interview.role_family,
            "recommendation": interview.recommendation,
            "question_count": len(interview.questions or []),
            "answered_count": len(interview.responses or []),
        }
        for interview in interviews
    ]


def get_or_create_mock_resume(db: Session) -> CandidateResume:
    mock_resume = db.query(CandidateResume).filter(CandidateResume.candidate_name == MOCK_CANDIDATE_NAME).first()
    if not mock_resume:
        mock_resume = CandidateResume(
            id=str(uuid.uuid4()),
            candidate_name=MOCK_CANDIDATE_NAME,
            email="mock@candidate.com",
            content="This is a placeholder resume for practice interviews.",
            file_name="mock_resume.txt",
            file_type="generated",
        )
        db.add(mock_resume)
        db.commit()
    return mock_resume


@app.post("/mock-interview")
async def create_mock_interview(
    job_role: str = Form(""),
    candidate_name: str = Form(""),
    jd_text: str = Form(""),
    resume_text: str = Form(""),
    question_mode: str = Form(""),
    main_question_target: int = Form(5),
    role_family: str = Form(""),
    questions_json: str = Form(""),
    db: Session = Depends(get_db),
):
    try:
        # Mode, count, role, and a role-only request are ignored. Practice needs both documents.
        _ = (job_role, question_mode, main_question_target, role_family, questions_json)
        jd_body = (jd_text or "").strip()
        resume_body = (resume_text or "").strip()
        typed_name = " ".join((candidate_name or "").split())
        if not jd_body or not resume_body:
            _documents_required()
        if not typed_name:
            raise HTTPException(status_code=400, detail="Enter your name.")
        job_description = _job_from_text(db, jd_body, company="Mock Company")
        jd_content = job_description.content
        title = job_description.title
        mock_resume = _resume_from_text(db, resume_body, practice=True)
        plan = rubric_for(infer_role_from_documents(title, jd_content, mock_resume.content))
        session_id = str(uuid.uuid4())
        interview_session = InterviewSession(
            id=session_id,
            jd_id=job_description.id,
            resume_id=mock_resume.id,
            status="ready",
            question_mode="dynamic",
            main_question_target=QUESTION_LIMIT,
            role_family=plan["role_family"],
            rubric=plan,
            candidate_display_name=typed_name[:80],
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        db.add(interview_session)
        db.flush()
        with _open_trace(interview_session):
            interview_session.trace_id = observability.trace_id_for(session_id)
            interview_session.prompt_version = PROMPT_VERSION
            generated = await _generated_questions(jd_content, mock_resume.content)
            _apply_generation_meta(interview_session, observability.recall("question.generate"))
        questions = _store_generated(db, session_id, generated)
        db.commit()
        return {
            "interview_id": session_id,
            "job_role": title,
            "job_title": title,
            "candidate_name": typed_name[:80],
            "status": "ready",
            "question_mode": "dynamic",
            "main_question_target": QUESTION_LIMIT,
            "role_family": plan["role_family"],
            "role_label": plan["role_label"],
            "evaluation": _evaluation(plan, questions),
            "questions": questions,
            "message": "Practice interview created.",
        }
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        logger.error("Error creating mock interview: %s", exc)
        raise HTTPException(status_code=500, detail="The practice interview could not be created.")


def _finish_scores(db: Session, interview_session: InterviewSession) -> None:
    responses = (
        db.query(CandidateResponse)
        .filter(CandidateResponse.interview_session_id == interview_session.id)
        .all()
    )
    if not responses:
        return
    per_answer = [response.dimension_scores for response in responses if response.dimension_scores]
    role = interview_session.role_family or "general"
    if per_answer:
        rolled = aggregate(per_answer, role)
        dims = rolled["dimensions"]
        interview_session.dimension_scores = dims
        interview_session.recommendation = rolled["recommendation"]
        # None means "not assessed". Storing 0 made an interview with no assessable answers read as 0.0/10.
        interview_session.overall_score = rolled["overall"]
        interview_session.technical_score = dims.get("role_knowledge")
        interview_session.communication_score = dims.get("communication")
        interview_session.cultural_fit_score = dims.get("collaboration")
        return
    scored = [response for response in responses if response.technical_accuracy is not None or response.clarity_score is not None]
    pool = scored or responses
    interview_session.technical_score = sum(response.technical_accuracy or 0 for response in pool) / len(pool)
    interview_session.communication_score = sum(response.clarity_score or 0 for response in pool) / len(pool)
    interview_session.overall_score = (
        interview_session.technical_score + interview_session.communication_score
    ) / 2
    cultural = []
    for response in responses:
        question = response.question
        if question and (question.question_type or "").lower() == "cultural-fit" and response.score is not None:
            cultural.append(response.score)
    if cultural:
        interview_session.cultural_fit_score = sum(cultural) / len(cultural)


def _form_flag(value: str) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _renumber_questions(db: Session, interview: InterviewSession) -> None:
    questions = (
        db.query(InterviewQuestion)
        .filter(InterviewQuestion.interview_session_id == interview.id)
        .order_by(InterviewQuestion.sequence_number)
        .all()
    )
    main_index = 0
    for sequence, question in enumerate(questions, 1):
        question.sequence_number = sequence
        if question.is_follow_up:
            question.main_index = main_index or 1
        else:
            main_index += 1
            question.main_index = main_index
    if (interview.question_mode or "preset") == "preset" and main_index:
        interview.main_question_target = main_index


@app.post("/interview/{interview_id}/questions")
async def add_interview_question(
    interview_id: str,
    question_text: str = Form(...),
    db: Session = Depends(get_db),
    authorization: Optional[str] = Header(default=None),
):
    interview = _get_interview_or_404(db, interview_id)
    if not _is_mock(interview):
        require_recruiter(authorization)
    if (interview.question_mode or "preset") != "preset":
        raise HTTPException(status_code=400, detail="Questions are written during the interview in AI-generated mode.")
    if not _can_edit_questions(interview):
        raise HTTPException(status_code=400, detail="These questions can no longer be edited.")
    text = (question_text or "").strip()
    if len(text) < 8:
        raise HTTPException(status_code=400, detail="Write a full question before adding it.")
    mains = [question for question in interview.questions if not question.is_follow_up]
    if len(mains) >= 8:
        raise HTTPException(status_code=400, detail="A preset interview can have at most 8 questions.")
    sequence = max((question.sequence_number or 0) for question in interview.questions) + 1 if interview.questions else 1
    question = _append_question(
        db,
        interview.id,
        {
            "question_text": text,
            "dimension": "problem_solving",
            "question_type": "problem_solving",
            "assesses": "Interview question",
            "key_points": "",
            "is_generated": False,
        },
        sequence=sequence,
        main_index=len(mains) + 1,
    )
    db.flush()
    _renumber_questions(db, interview)
    db.commit()
    db.refresh(question)
    return _question_payload(question)


@app.delete("/interview/questions/{question_id}")
async def delete_interview_question(
    question_id: str,
    db: Session = Depends(get_db),
    authorization: Optional[str] = Header(default=None),
):
    question = db.query(InterviewQuestion).filter(InterviewQuestion.id == question_id).first()
    if not question:
        raise HTTPException(status_code=404, detail="Question not found")
    interview = _get_interview_or_404(db, question.interview_session_id)
    if not _is_mock(interview):
        require_recruiter(authorization)
    if not _can_edit_questions(interview):
        raise HTTPException(status_code=400, detail="These questions can no longer be edited.")
    mains = [item for item in interview.questions if not item.is_follow_up]
    if not question.is_follow_up and len(mains) <= 1:
        raise HTTPException(status_code=400, detail="Keep at least one question.")
    db.delete(question)
    db.flush()
    _renumber_questions(db, interview)
    db.commit()
    return {"deleted": question_id, "total_questions": interview.main_question_target}


def _store_answer(response: CandidateResponse, analysis: dict, interview: InterviewSession) -> None:
    response.score = analysis.get("relevance_score")
    response.technical_accuracy = analysis.get("technical_score")
    response.clarity_score = analysis.get("clarity_score")
    response.ai_feedback = analysis.get("feedback") or ""
    response.improvement_suggestions = analysis.get("improvement_areas") or ""
    response.evidence = analysis.get("evidence") or ""
    response.score_reason = analysis.get("score_reason") or ""
    response.dimension_scores = analysis.get("dimension_scores") or {}
    obs = analysis.get("observability") if isinstance(analysis.get("observability"), dict) else {}
    response.trace_id = interview.trace_id or observability.trace_id_for(interview.id)
    response.model = obs.get("model")
    response.latency_ms = obs.get("latency_ms")
    response.cost_usd = obs.get("cost_usd")
    response.fallback_used = analysis.get("fallback_used") or None
    response.prompt_version = analysis.get("prompt_version") or PROMPT_VERSION


@app.post("/talk-video")
async def process_video(
    interview_id: str = Form(...),
    no_speech: str = Form("false"),
    file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
):
    """Transcribe the candidate's audio, score it, and speak the next question."""
    trace_cm = None
    try:
        interview_session = _get_interview_or_404(db, interview_id)
        trace_cm = _open_trace(interview_session)
        trace_cm.__enter__()
        if not interview_session.trace_id:
            interview_session.trace_id = observability.trace_id_for(interview_session.id)
        if not interview_session.prompt_version:
            interview_session.prompt_version = PROMPT_VERSION
        silent = _form_flag(no_speech)
        if silent:
            user_message = "The candidate did not speak."
        else:
            if file is None:
                raise HTTPException(status_code=400, detail="The recording was empty. Please record again.")
            content = await file.read()
            if len(content) > MAX_AUDIO_BYTES:
                raise HTTPException(
                    status_code=400,
                    detail="That file is too large. Please keep recordings under 5 MB.",
                )
            if not content:
                raise HTTPException(status_code=400, detail="The recording was empty. Please record again.")
            user_message = await transcribe_audio_bytes(content, file.filename or "answer.webm", file.content_type or "")

        all_questions = (
            db.query(InterviewQuestion)
            .filter(InterviewQuestion.interview_session_id == interview_session.id)
            .order_by(InterviewQuestion.sequence_number)
            .all()
        )
        if not all_questions:
            raise HTTPException(status_code=400, detail="No questions found for this interview")
        if interview_session.status == "completed":
            raise HTTPException(status_code=400, detail="Interview is already completed")
        if interview_session.status == "draft":
            raise HTTPException(status_code=400, detail="This interview is not ready yet.")

        answered_ids = {
            row[0]
            for row in db.query(CandidateResponse.question_id)
            .filter(CandidateResponse.interview_session_id == interview_session.id)
            .all()
        }
        current_question = next((question for question in all_questions if question.id not in answered_ids), None)
        if current_question is None:
            interview_session.status = "completed"
            db.commit()
            raise HTTPException(status_code=400, detail="Interview is already completed")

        if interview_session.status != "in_progress":
            interview_session.status = "in_progress"
            interview_session.actual_start_time = datetime.utcnow()

        response = CandidateResponse(
            interview_session_id=interview_session.id,
            question_id=current_question.id,
            response_text=user_message,
            response_audio_url="",
            timestamp=datetime.utcnow(),
        )
        db.add(response)
        job = interview_session.job_description
        analysis = await analyze_response(
            current_question.question_text,
            user_message,
            role_family=interview_session.role_family or "general",
            dimension=current_question.dimension,
            no_speech=silent,
            job_text=job.content if job else "",
            question_index=current_question.main_index or current_question.sequence_number,
        )
        _store_answer(response, analysis, interview_session)
        db.flush()

        mode = interview_session.question_mode or "preset"
        resume = interview_session.candidate_resume
        spoken = None
        # New interviews are four main questions. A follow-up already stored on an older
        # interview is still asked, and no new follow-up is added.
        if mode == "dynamic":
            history_rows = (
                db.query(CandidateResponse, InterviewQuestion)
                .join(InterviewQuestion, CandidateResponse.question_id == InterviewQuestion.id)
                .filter(CandidateResponse.interview_session_id == interview_session.id)
                .order_by(InterviewQuestion.sequence_number)
                .all()
            )
            asked_mains = {
                question.main_index or question.sequence_number
                for _, question in history_rows
                if not question.is_follow_up
            }
            target = _dynamic_target(interview_session)
            remaining = [
                question
                for question in all_questions
                if question.id not in answered_ids and question.id != current_question.id
            ]
            # Questions prepared before the interview are the ones that get asked.
            # Older interviews that stored only the first question still generate the rest.
            if remaining:
                spoken = remaining[0].question_text
            elif len(asked_mains) < target:
                covered = []
                history = []
                for answer, question in history_rows:
                    history.append({"question": question.question_text, "answer": answer.response_text})
                    if not question.is_follow_up and question.dimension and question.dimension not in covered:
                        covered.append(question.dimension)
                nxt = await generate_next_main_question(
                    job.content if job else "",
                    resume.content if resume else "",
                    history,
                    len(asked_mains) + 1,
                    interview_session.role_family or "general",
                    covered,
                )
                _apply_generation_meta(interview_session, observability.recall("question.next"))
                sequence = max(question.sequence_number or 0 for question in all_questions) + 1
                _append_question(
                    db,
                    interview_session.id,
                    nxt,
                    sequence=sequence,
                    main_index=len(asked_mains) + 1,
                )
                spoken = nxt["question_text"]
            else:
                interview_session.status = "completed"
                interview_session.actual_end_time = datetime.utcnow()
                _finish_scores(db, interview_session)
        elif spoken is None:
            remaining = [question for question in all_questions if question.id not in answered_ids and question.id != current_question.id]
            if remaining:
                spoken = remaining[0].question_text
            else:
                interview_session.status = "completed"
                interview_session.actual_end_time = datetime.utcnow()
                _finish_scores(db, interview_session)

        if interview_session.status == "completed":
            ai_response = CLOSING_LINE
        else:
            ai_response = spoken or "Thank you."

        answered_count = (
            db.query(CandidateResponse)
            .filter(CandidateResponse.interview_session_id == interview_session.id)
            .count()
        )
        if mode == "dynamic":
            total_main = _dynamic_target(interview_session)
        else:
            total_main = sum(1 for question in all_questions if not question.is_follow_up) or 1
        db.commit()
        audio_output = text_to_speech(ai_response)
        headers = {
            "X-Interview-Status": interview_session.status,
            "X-Total-Questions": str(total_main),
            "X-Answered-Questions": str(answered_count),
            "Access-Control-Expose-Headers": "X-Interview-Status, X-Total-Questions, X-Answered-Questions",
        }
        return StreamingResponse(iter([audio_output]), media_type="audio/mpeg", headers=headers)
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.error("Error processing video: %s", exc)
        raise HTTPException(status_code=500, detail="The answer could not be processed. Please try again.")
    finally:
        if trace_cm is not None:
            try:
                trace_cm.__exit__(None, None, None)
            except Exception:
                logger.exception("Could not close the interview trace")


@app.get("/interview/check-completed")
async def check_completed_interviews(
    db: Session = Depends(get_db),
    _: None = Depends(require_recruiter),
):
    try:
        completed_count = db.query(InterviewSession).filter(InterviewSession.status == "completed").count()
        return {"has_completed_interviews": completed_count > 0}
    except Exception as exc:
        logger.error("Error checking completed interviews: %s", exc)
        raise HTTPException(status_code=500, detail="Completed interviews could not be checked.")


@app.get("/interview/validate/{interview_id}")
async def validate_interview_id(interview_id: str, db: Session = Depends(get_db)):
    try:
        interview = (
            db.query(InterviewSession)
            .filter(InterviewSession.id == interview_id.strip())
            .first()
        )
        if not interview:
            return JSONResponse(status_code=404, content={"valid": False, "message": "Interview not found"})
        if interview.status not in {"ready", "in_progress"}:
            return JSONResponse(
                status_code=400,
                content={
                    "valid": False,
                    "message": f"Interview is not ready (current status: {interview.status})",
                },
            )
        questions = (
            db.query(InterviewQuestion)
            .filter(InterviewQuestion.interview_session_id == interview.id)
            .all()
        )
        mains = [question for question in questions if not question.is_follow_up]
        if not mains:
            return JSONResponse(
                status_code=400,
                content={"valid": False, "message": "Interview is not properly set up (missing questions)"},
            )
        return {
            "valid": True,
            "message": "Interview ID is valid and ready to start",
            "total_questions": len(questions),
            "status": interview.status,
        }
    except Exception as exc:
        logger.error("Error validating interview ID: %s", exc)
        raise HTTPException(status_code=500, detail="The interview could not be validated.")


def audio_extension(content: bytes, filename: Optional[str], content_type: Optional[str]) -> str:
    """Pick a Whisper-supported extension from the recording itself.

    Sending every take as audio/mpeg made Whisper reject webm and wav uploads.
    """
    header = content[:16]
    content_type = (content_type or "").lower()
    filename = filename or ""
    if header.startswith(b"RIFF") or "wav" in content_type:
        return "wav"
    if header.startswith(b"\x1a\x45\xdf\xa3") or "webm" in content_type or "matroska" in content_type:
        return "webm"
    if header.startswith(b"OggS") or "ogg" in content_type:
        return "ogg"
    if (
        header.startswith(b"ID3")
        or header[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")
        or "mpeg" in content_type
        or "mp3" in content_type
    ):
        return "mp3"
    if b"ftyp" in header or "mp4" in content_type or "m4a" in content_type:
        if "m4a" in content_type or filename.lower().endswith(".m4a"):
            return "m4a"
        return "mp4"
    if "." in filename:
        extension = filename.rsplit(".", 1)[-1].lower()
        if extension in {"wav", "webm", "mp3", "ogg", "m4a", "mp4", "flac", "mpeg"}:
            return extension
    return "webm"


def audio_media_type(extension: str) -> str:
    return {
        "wav": "audio/wav",
        "webm": "audio/webm",
        "mp3": "audio/mpeg",
        "mpeg": "audio/mpeg",
        "ogg": "audio/ogg",
        "mp4": "audio/mp4",
        "m4a": "audio/mp4",
        "flac": "audio/flac",
    }.get(extension, "application/octet-stream")


async def transcribe_audio_bytes(content: bytes, filename: str = "answer.webm", content_type: str = "") -> str:
    started = time.perf_counter()
    with observability.span("transcription", model="stub" if ai_stub_enabled() else "whisper-1") as current:
        current.set(stub=ai_stub_enabled(), audio_bytes=len(content or b""))
        try:
            text = await _transcribe_audio_bytes(content, filename, content_type)
        except Exception:
            current.set(latency_ms=int(round((time.perf_counter() - started) * 1000)))
            raise
        current.set(
            transcript=text,
            characters=len(text or ""),
            latency_ms=int(round((time.perf_counter() - started) * 1000)),
        )
        return text


OPENAI_TRANSCRIBE_URL = "https://api.openai.com/v1/audio/transcriptions"
GROQ_TRANSCRIBE_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_WHISPER_MODEL = "whisper-large-v3-turbo"
_STUB_TRANSCRIPT = (
    "I led the work to build an AI interview product. I broke the problem into transcription, "
    "scoring, and a clear candidate experience, and I checked the result against real interviews."
)


def _transcript_text(body: str) -> str:
    """Plain text, or the text field when a provider returns JSON anyway."""
    raw = (body or "").strip()
    if raw.startswith("{"):
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("text"), str):
            return payload["text"].strip()
        return ""
    return raw


def _transcription_request(url: str, api_key: str, content: bytes, filename: str, content_type: str, model: str):
    extension = audio_extension(content, filename, content_type)
    temp_file_path = f"temp_{uuid.uuid4()}.{extension}"
    try:
        with open(temp_file_path, "wb") as temp_file:
            temp_file.write(content)
        with open(temp_file_path, "rb") as audio_file:
            return requests.post(
                url,
                headers={"Authorization": f"Bearer {api_key}"},
                files={
                    "file": (
                        os.path.basename(temp_file_path),
                        audio_file,
                        audio_media_type(extension),
                    )
                },
                data={"model": model, "response_format": "text", "language": "en"},
                timeout=90,
            )
    finally:
        if os.path.exists(temp_file_path):
            os.remove(temp_file_path)


def _transcription_failure(status_code: int) -> HTTPException:
    if status_code == 429:
        return HTTPException(
            status_code=429,
            detail="The transcription service is busy right now. Please wait a moment and try again.",
        )
    if status_code in (401, 403):
        return HTTPException(
            status_code=502,
            detail="The transcription service rejected the API key. Please try again in a moment.",
        )
    return HTTPException(
        status_code=502,
        detail="The transcription service is having trouble right now. Please try again in a moment.",
    )


def _transcribe_with(url: str, api_key: str, content: bytes, filename: str, content_type: str, model: str, provider: str):
    """Returns (transcript, failure). failure is None, an HTTPException, or 'auth'/'timeout'/'network'."""
    try:
        response = _transcription_request(url, api_key, content, filename, content_type, model)
    except requests.Timeout:
        logger.error("%s transcription timed out", provider)
        return "", "timeout"
    except requests.RequestException as exc:
        logger.error("%s transcription network error: %s", provider, exc.__class__.__name__)
        return "", "network"
    if response.status_code == 200:
        text = _transcript_text(response.text or "")
        if not text:
            return "", HTTPException(
                status_code=502,
                detail="The transcription service returned an empty transcript. Please try again.",
            )
        return text, None
    logger.error("%s transcription error %s: %s", provider, response.status_code, (response.text or "")[:200])
    if response.status_code == 429:
        return "", "busy"
    if response.status_code in (401, 403):
        return "", "auth"
    return "", _transcription_failure(response.status_code)


def _raise_transcription_fallback(failure) -> None:
    if isinstance(failure, HTTPException):
        raise failure
    if failure == "timeout":
        raise HTTPException(status_code=504, detail="Transcription timed out. Please try again.")
    if failure == "network":
        raise HTTPException(status_code=502, detail="The transcription service could not be reached. Please try again.")
    if failure == "busy":
        raise _transcription_failure(429)
    raise _transcription_failure(401)


async def _transcribe_audio_bytes(content: bytes, filename: str = "answer.webm", content_type: str = "") -> str:
    if ai_stub_enabled():
        return _STUB_TRANSCRIPT
    if not OPENAI_API_KEY and not GROQ_API_KEY:
        raise HTTPException(status_code=503, detail="OPENAI_API_KEY is not configured")

    failure = "auth"
    if OPENAI_API_KEY:
        text, failure = _transcribe_with(
            OPENAI_TRANSCRIBE_URL,
            OPENAI_API_KEY,
            content,
            filename,
            content_type,
            "whisper-1",
            "OpenAI",
        )
        if text:
            return text
        if isinstance(failure, HTTPException):
            raise failure
        if GROQ_API_KEY:
            logger.error("OpenAI transcription failed (%s); trying Groq whisper-large-v3-turbo", failure)

    if GROQ_API_KEY:
        text, failure = _transcribe_with(
            GROQ_TRANSCRIBE_URL,
            GROQ_API_KEY,
            content,
            filename,
            content_type,
            GROQ_WHISPER_MODEL,
            "Groq",
        )
        if text:
            return text
    _raise_transcription_fallback(failure)


def text_to_speech(text: str) -> bytes:
    started = time.perf_counter()
    model = "stub" if ai_stub_enabled() else ELEVENLABS_MODEL_ID
    with observability.span("tts", model=model) as current:
        current.set(stub=ai_stub_enabled(), characters=len(text or ""), text=text or "")
        try:
            audio = _text_to_speech(text)
        except Exception:
            current.set(latency_ms=int(round((time.perf_counter() - started) * 1000)))
            raise
        current.set(audio_bytes=len(audio or b""), latency_ms=int(round((time.perf_counter() - started) * 1000)))
        return audio


def _text_to_speech(text: str) -> bytes:
    if ai_stub_enabled():
        return SILENT_MP3
    if not ELEVENLABS_API_KEY:
        raise HTTPException(status_code=503, detail="ELEVENLABS_API_KEY is not configured")
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{ELEVENLABS_VOICE_ID}"
    headers = {
        "Accept": "audio/mpeg",
        "Content-Type": "application/json",
        "xi-api-key": ELEVENLABS_API_KEY,
    }
    data = {
        "text": text,
        "model_id": ELEVENLABS_MODEL_ID,
        "voice_settings": {
            "stability": 0.5,
            "similarity_boost": 0.5,
            "style": 0.5,
            "use_speaker_boost": True,
        },
    }
    try:
        response = requests.post(url, json=data, headers=headers, timeout=60)
        if response.status_code == 200 and response.content:
            return response.content
        logger.error("ElevenLabs API error: %s", response.status_code)
        if response.status_code == 429:
            raise HTTPException(status_code=429, detail="The voice service is busy right now. Please wait a moment and try again.")
        raise HTTPException(
            status_code=502,
            detail="The voice service is having trouble right now. Please try again in a moment.",
        )
    except HTTPException:
        raise
    except requests.Timeout as exc:
        logger.error("Text-to-speech timed out: %s", exc)
        raise HTTPException(status_code=504, detail="The voice service timed out. Please try again.")
    except requests.RequestException as exc:
        logger.error("Text-to-speech network error: %s", exc)
        raise HTTPException(status_code=502, detail="The voice service could not be reached. Please try again.")


def load_messages(session_id, role):
    session_file = f"sessions/{session_id}.json"
    if os.path.exists(session_file) and os.stat(session_file).st_size > 0:
        import json

        with open(session_file) as db_file:
            return json.load(db_file)
    return [
        {
            "role": "system",
            "content": (
                f"You are ai-recruiter, an experienced interviewer conducting a preliminary interview for the role of {role}."
            ),
        }
    ]


def save_messages(session_id, messages):
    import json

    os.makedirs("sessions", exist_ok=True)
    with open(f"sessions/{session_id}.json", "w") as handle:
        json.dump(messages, handle)


def extract_question(ai_response):
    sentences = ai_response.split(".")
    questions = []
    for sentence in sentences:
        sentence = sentence.strip()
        if "?" in sentence:
            if not sentence.endswith("?"):
                sentence += "?"
            questions.append(sentence)
    if questions:
        return questions[-1]
    return "No explicit question found in the AI response."


if __name__ == "__main__":
    import uvicorn

    logger.info("Starting the FastAPI server")
    uvicorn.run(app, host="0.0.0.0", port=8000)
