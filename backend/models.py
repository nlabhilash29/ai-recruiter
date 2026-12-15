from sqlalchemy import Column, Integer, String, Float, ForeignKey, Text, DateTime, Boolean, JSON
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import relationship
from datetime import datetime
import uuid

Base = declarative_base()

class JobDescription(Base):
    __tablename__ = 'job_descriptions'
    
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    title = Column(String(255), nullable=False)
    company = Column(String(255), nullable=False)
    content = Column(Text, nullable=False)
    file_name = Column(String(255), nullable=True)
    original_file_path = Column(String(512), nullable=True)
    file_type = Column(String(50), nullable=True)
    uploaded_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Metadata
    requirements = Column(JSON, nullable=True)
    skills_required = Column(JSON, nullable=True)
    experience_required = Column(String(100), nullable=True)
    
    # Relationships
    interviews = relationship("InterviewSession", back_populates="job_description")

class CandidateResume(Base):
    __tablename__ = 'candidate_resumes'
    
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    candidate_name = Column(String(255), nullable=False)
    email = Column(String(255), nullable=True)
    phone = Column(String(50), nullable=True)
    content = Column(Text, nullable=False)
    file_name = Column(String(255), nullable=True)
    original_file_path = Column(String(512), nullable=True)
    file_type = Column(String(50), nullable=True)
    uploaded_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Parsed information
    skills = Column(JSON, nullable=True)
    experience = Column(JSON, nullable=True)
    education = Column(JSON, nullable=True)
    
    # Relationships
    interviews = relationship("InterviewSession", back_populates="candidate_resume")

class InterviewSession(Base):
    __tablename__ = 'interview_sessions'
    
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    jd_id = Column(String(36), ForeignKey('job_descriptions.id'), nullable=False)
    resume_id = Column(String(36), ForeignKey('candidate_resumes.id'), nullable=False)
    
    # Interview metadata
    status = Column(String(50), default='created')  # created, in_progress, completed, cancelled
    scheduled_datetime = Column(DateTime, nullable=True)
    actual_start_time = Column(DateTime, nullable=True)
    actual_end_time = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Scoring and evaluation
    overall_score = Column(Float, default=0.0)
    technical_score = Column(Float, default=0.0)
    communication_score = Column(Float, default=0.0)
    cultural_fit_score = Column(Float, default=0.0)
    interviewer_notes = Column(Text, nullable=True)
    question_mode = Column(String(32), default="dynamic")  # dynamic or preset
    main_question_target = Column(Integer, default=5)
    role_family = Column(String(64), nullable=True)
    candidate_display_name = Column(String(80), nullable=True)
    rubric = Column(JSON, nullable=True)
    dimension_scores = Column(JSON, nullable=True)
    recommendation = Column(Text, nullable=True)

    # One trace for the whole interview, plus the question-generation call.
    trace_id = Column(String(64), nullable=True)
    prompt_version = Column(String(64), nullable=True)
    model = Column(String(80), nullable=True)
    latency_ms = Column(Integer, nullable=True)
    cost_usd = Column(Float, nullable=True)
    fallback_used = Column(String(64), nullable=True)
    
    # Session data
    recording_url = Column(String(512), nullable=True)
    transcript = Column(Text, nullable=True)
    
    # Relationships
    job_description = relationship("JobDescription", back_populates="interviews")
    candidate_resume = relationship("CandidateResume", back_populates="interviews")
    questions = relationship("InterviewQuestion", back_populates="interview_session")
    responses = relationship("CandidateResponse", back_populates="interview_session")
    feedback_entries = relationship("RecruiterFeedback", back_populates="interview_session")

class InterviewQuestion(Base):
    __tablename__ = 'interview_questions'
    
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    interview_session_id = Column(String(36), ForeignKey('interview_sessions.id'), nullable=False)
    
    # Question details
    question_text = Column(Text, nullable=False)
    question_type = Column(String(50), nullable=False)  # technical, behavioral, experience
    category = Column(String(100), nullable=True)  # specific skill or competency
    sequence_number = Column(Integer, nullable=False)
    main_index = Column(Integer, nullable=True)
    is_follow_up = Column(Boolean, default=False)
    dimension = Column(String(64), nullable=True)
    
    # Question metadata
    is_generated = Column(Boolean, default=True)
    is_modified = Column(Boolean, default=False)
    original_question = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Scoring criteria
    expected_answer_keywords = Column(JSON, nullable=True)
    max_score = Column(Float, default=10.0)
    scoring_rubric = Column(JSON, nullable=True)
    
    # Relationships
    interview_session = relationship("InterviewSession", back_populates="questions")
    responses = relationship("CandidateResponse", back_populates="question")

class CandidateResponse(Base):
    __tablename__ = 'candidate_responses'
    
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    interview_session_id = Column(String(36), ForeignKey('interview_sessions.id'), nullable=False)
    question_id = Column(String(36), ForeignKey('interview_questions.id'), nullable=False)
    
    # Response details
    response_text = Column(Text, nullable=False)
    response_audio_url = Column(String(512), nullable=True)
    timestamp = Column(DateTime, default=datetime.utcnow)
    
    # Analysis and scoring
    score = Column(Float, nullable=True)
    keywords_matched = Column(JSON, nullable=True)
    sentiment_score = Column(Float, nullable=True)
    clarity_score = Column(Float, nullable=True)
    technical_accuracy = Column(Float, nullable=True)
    
    # AI Analysis
    ai_feedback = Column(Text, nullable=True)
    improvement_suggestions = Column(Text, nullable=True)
    evidence = Column(Text, nullable=True)
    score_reason = Column(Text, nullable=True)
    dimension_scores = Column(JSON, nullable=True)

    # How this score was built. Null on interviews scored before tracing shipped.
    trace_id = Column(String(64), nullable=True)
    prompt_version = Column(String(64), nullable=True)
    model = Column(String(80), nullable=True)
    latency_ms = Column(Integer, nullable=True)
    cost_usd = Column(Float, nullable=True)
    fallback_used = Column(String(64), nullable=True)
    
    # Relationships
    interview_session = relationship("InterviewSession", back_populates="responses")
    question = relationship("InterviewQuestion", back_populates="responses")
    feedback_entries = relationship("RecruiterFeedback", back_populates="response")


class RecruiterFeedback(Base):
    """One recruiter verdict per answer. Saving again replaces the previous one."""

    __tablename__ = "recruiter_feedback"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    interview_session_id = Column(String(36), ForeignKey("interview_sessions.id"), nullable=False, index=True)
    response_id = Column(String(36), ForeignKey("candidate_responses.id"), nullable=False, unique=True)
    vote = Column(String(8), nullable=False)
    reason = Column(String(64), nullable=True)
    score_override = Column(Float, nullable=True)
    note = Column(Text, nullable=True)
    trace_id = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    interview_session = relationship("InterviewSession", back_populates="feedback_entries")
    response = relationship("CandidateResponse", back_populates="feedback_entries")

def init_db(engine):
    """Create tables if they do not exist. Does not load sample interviews."""
    Base.metadata.create_all(bind=engine)