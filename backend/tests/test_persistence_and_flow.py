import io
import os
import sys
import unittest
import wave

# Configure before the app imports its database and AI clients.
# test_api.py uses the same file. Do not delete it once the app is imported,
# or the two modules end up pointing at a removed database.
os.environ["AI_STUB"] = "1"
os.environ["RECRUITER_PASSCODE"] = "smoke-pass"
db_path = "/tmp/airec-unit.db"
os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
os.environ["GROQ_API_KEY"] = ""
os.environ["OPENAI_API_KEY"] = ""
os.environ["ELEVENLABS_API_KEY"] = ""

if "main" not in sys.modules and os.path.exists(db_path):
    os.remove(db_path)

from fastapi.testclient import TestClient

from auth import issue_token, token_is_valid
from database import normalize_database_url
from main import app
from models import InterviewSession


def _wav_bytes() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b"\x00\x00" * 1600)
    return buffer.getvalue()


class DatabaseUrlTests(unittest.TestCase):
    def test_render_postgres_scheme_is_normalized(self):
        self.assertEqual(
            normalize_database_url("postgres://user:p@host:5432/app"),
            "postgresql+psycopg2://user:p@host:5432/app",
        )

    def test_postgresql_scheme_gets_driver(self):
        self.assertTrue(
            normalize_database_url("postgresql://user:p@host/app").startswith("postgresql+psycopg2://")
        )

    def test_sqlite_default(self):
        self.assertEqual(normalize_database_url(""), "sqlite:///./test.db")
        self.assertEqual(normalize_database_url("sqlite:///./local.db"), "sqlite:///./local.db")


class TokenTests(unittest.TestCase):
    def test_round_trip(self):
        token = issue_token("smoke-pass", now=1_700_000_000)
        self.assertTrue(token_is_valid(token, "smoke-pass", now=1_700_000_100))
        self.assertFalse(token_is_valid(token, "other-pass", now=1_700_000_100))
        self.assertFalse(token_is_valid(token, "smoke-pass", now=1_700_000_000 + 13 * 60 * 60))


class InterviewFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def test_fresh_database_has_no_sample_interviews(self):
        from database import build_session_factory

        path = "/tmp/airec-empty-check.db"
        if os.path.exists(path):
            os.remove(path)
        _, factory, _ = build_session_factory(f"sqlite:///{path}")
        db = factory()
        try:
            self.assertEqual(db.query(InterviewSession).count(), 0)
        finally:
            db.close()

    def test_recruiter_is_open_unless_auth_is_explicitly_required(self):
        previous = os.environ.pop("RECRUITER_PASSCODE")
        previous_flag = os.environ.pop("RECRUITER_AUTH_REQUIRED", None)
        try:
            open_list = self.client.get("/interview/search")
            self.assertEqual(open_list.status_code, 200)
            access = self.client.get("/recruiter/access")
            self.assertEqual(access.status_code, 200)
            self.assertFalse(access.json()["auth_required"])
            os.environ["RECRUITER_AUTH_REQUIRED"] = "true"
            self.assertTrue(self.client.get("/recruiter/access").json()["auth_required"])
            response = self.client.post("/recruiter/login", json={"passcode": "anything"})
            self.assertEqual(response.status_code, 503)
            self.assertIn("RECRUITER_PASSCODE", response.json()["detail"])
            blocked = self.client.get("/interview/search")
            self.assertEqual(blocked.status_code, 503)
        finally:
            os.environ["RECRUITER_PASSCODE"] = previous
            if previous_flag is None:
                os.environ.pop("RECRUITER_AUTH_REQUIRED", None)
            else:
                os.environ["RECRUITER_AUTH_REQUIRED"] = previous_flag

    def test_mock_interview_answer_and_report(self):
        created = self.client.post(
            "/mock-interview",
            data={
                "candidate_name": "Alex Rivera",
                "jd_text": "Job Title: Backend Engineer\nCompany: Example\nBuild reliable APIs.",
                "resume_text": "Alex Rivera\nalex@example.com\nBackend engineer who ships APIs.",
            },
        )
        self.assertEqual(created.status_code, 200, created.text)
        interview_id = created.json()["interview_id"]

        session = self.client.get(f"/interview/{interview_id}/session")
        self.assertEqual(session.status_code, 200, session.text)
        body = session.json()
        self.assertTrue(body["ready"])
        self.assertTrue(body["is_mock"])
        self.assertEqual(body["current_question"]["sequence_number"], 1)
        self.assertTrue(body["current_question"]["question_text"])

        spoken = self.client.post(f"/interview/{interview_id}/speak")
        self.assertEqual(spoken.status_code, 200, spoken.text)
        self.assertGreater(len(spoken.content), 100)

        with self.assertLogs("main", level="INFO") as captured:
            event = self.client.post(
                f"/interview/{interview_id}/event",
                json={"event": "playback_failed", "detail": "stalled"},
            )
        self.assertEqual(event.status_code, 200, event.text)
        self.assertTrue(event.json()["ok"])
        self.assertTrue(any("playback_failed" in line and "stalled" in line for line in captured.output))
        unknown = self.client.post(
            f"/interview/{interview_id}/event",
            json={"event": "done_answering"},
        )
        self.assertEqual(unknown.status_code, 400)

        anonymous = self.client.get("/interview/search")
        self.assertEqual(anonymous.status_code, 200)

        os.environ["RECRUITER_AUTH_REQUIRED"] = "true"
        try:
            locked = self.client.get("/interview/search")
            self.assertEqual(locked.status_code, 401)
            login = self.client.post("/recruiter/login", json={"passcode": "nope"})
            self.assertEqual(login.status_code, 401)
        finally:
            os.environ.pop("RECRUITER_AUTH_REQUIRED", None)
        login = self.client.post("/recruiter/login", json={"passcode": "smoke-pass"})
        self.assertEqual(login.status_code, 200, login.text)
        token = login.json()["token"]
        headers = {"Authorization": f"Bearer {token}"}

        for expected in range(1, 5):
            answer = self.client.post(
                "/talk-video",
                data={"interview_id": interview_id},
                files={"file": ("answer.wav", _wav_bytes(), "audio/wav")},
            )
            self.assertEqual(answer.status_code, 200, answer.text)
            self.assertEqual(answer.headers["x-answered-questions"], str(expected))
            self.assertGreater(len(answer.content), 100)

        again = self.client.post(
            "/talk-video",
            data={"interview_id": interview_id},
            files={"file": ("answer.wav", _wav_bytes(), "audio/wav")},
        )
        self.assertEqual(again.status_code, 400)
        self.assertIn("already completed", again.json()["detail"].lower())

        report = self.client.get(f"/interview/{interview_id}/results")
        self.assertEqual(report.status_code, 200, report.text)
        payload = report.json()
        self.assertEqual(payload["status"], "completed")
        self.assertIsNotNone(payload["scoring"]["overall_score"])
        self.assertIsNotNone(payload["scoring"]["cultural_fit_score"])
        self.assertEqual(len(payload["questions"]), 4)
        for question in payload["questions"]:
            response = question["responses"][0]
            self.assertTrue(response["ai_feedback"].strip())
            self.assertTrue(response["improvement_suggestions"].strip())

        hidden = self.client.get(f"/interview/{interview_id}/details")
        self.assertEqual(hidden.status_code, 200, hidden.text)
        os.environ["RECRUITER_AUTH_REQUIRED"] = "true"
        try:
            locked = self.client.get(f"/interview/{interview_id}/details")
            self.assertEqual(locked.status_code, 401)
        finally:
            os.environ.pop("RECRUITER_AUTH_REQUIRED", None)
        visible = self.client.get(f"/interview/{interview_id}/details", headers=headers)
        self.assertEqual(visible.status_code, 200, visible.text)

        listing = self.client.get("/interview/search", headers=headers, params={"q": "Backend"})
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertTrue(any(item["interview_id"] == interview_id for item in listing.json()))

        filtered = self.client.get("/interview/search", headers=headers, params={"status": "completed"})
        self.assertTrue(filtered.json())

    def test_interview_with_no_assessable_answers_is_not_assessed_not_zero(self):
        created = self.client.post(
            "/mock-interview",
            data={
                "candidate_name": "Sam Silent",
                "jd_text": "Job Title: Customer Success Manager\nCompany: Example\nKeep customers successful.",
                "resume_text": "Sam Silent\nsam@example.com\nCustomer success manager.",
            },
        )
        self.assertEqual(created.status_code, 200, created.text)
        interview_id = created.json()["interview_id"]
        for _ in range(4):
            answer = self.client.post("/talk-video", data={"interview_id": interview_id, "no_speech": "true"})
            self.assertEqual(answer.status_code, 200, answer.text)

        from main import SessionLocal

        db = SessionLocal()
        try:
            stored = db.query(InterviewSession).filter(InterviewSession.id == interview_id).one()
            self.assertEqual(stored.status, "completed")
            self.assertIsNone(stored.overall_score)
            self.assertIsNone(stored.technical_score)
            self.assertIsNone(stored.communication_score)
            self.assertIsNone(stored.cultural_fit_score)
            self.assertTrue(stored.recommendation.startswith("Not enough evidence"))
        finally:
            db.close()

        scoring = self.client.get(f"/interview/{interview_id}/results").json()["scoring"]
        self.assertIsNone(scoring["overall_score"])
        listing = self.client.get("/interview/search", params={"q": "Sam Silent"}).json()
        item = next(entry for entry in listing if entry["interview_id"] == interview_id)
        self.assertIsNone(item["overall_score"])

    def test_recruiter_can_create_a_real_interview_the_candidate_cannot_report(self):
        login = self.client.post("/recruiter/login", json={"passcode": "smoke-pass"})
        headers = {"Authorization": f"Bearer {login.json()['token']}"}
        jd = self.client.post(
            "/upload/jd",
            headers=headers,
            files={"file": ("jd.txt", b"Job Title: Platform Engineer\nCompany: Northwind\nBuild APIs.", "text/plain")},
        )
        self.assertEqual(jd.status_code, 200, jd.text)
        resume = self.client.post(
            "/upload/resume",
            headers=headers,
            files={"file": ("resume.txt", b"Ada Lovelace\nada@example.com\nBuilt compilers.", "text/plain")},
        )
        self.assertEqual(resume.status_code, 200, resume.text)
        created = self.client.post(
            "/interview/create",
            headers=headers,
            data={"jd_id": jd.json()["jd_id"], "resume_id": resume.json()["resume_id"]},
        )
        self.assertEqual(created.status_code, 200, created.text)
        interview_id = created.json()["interview_id"]
        confirmed = self.client.post(f"/interview/{interview_id}/confirm", headers=headers)
        self.assertEqual(confirmed.status_code, 200, confirmed.text)

        os.environ["RECRUITER_AUTH_REQUIRED"] = "true"
        try:
            blocked = self.client.get(f"/interview/{interview_id}/results")
            self.assertEqual(blocked.status_code, 401)
        finally:
            os.environ.pop("RECRUITER_AUTH_REQUIRED", None)
        opened = self.client.get(f"/interview/{interview_id}/session")
        self.assertEqual(opened.status_code, 200, opened.text)
        self.assertFalse(opened.json()["is_mock"])
        self.assertTrue(opened.json()["ready"])
        self.assertIn("question_text", opened.json()["current_question"])


if __name__ == "__main__":
    unittest.main()
