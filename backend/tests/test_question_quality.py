"""Questions must be grammatical before they are shown.

The ready screen and the interview used to slot the first few lowercase
resume tokens into a template. These cases are the ones a recruiter actually
received, and the generator has to reject them.
"""

import json
import os
import re
import unittest
from unittest.mock import patch

os.environ.setdefault("AI_STUB", "1")
os.environ.setdefault("GROQ_API_KEY", "")

from question_generation import (
    _lowercased_proper_noun as _lowercased_name,
    coerce_acceptable_question,
    complete_chat,
    copied_example_issue,
    extract_entities,
    extract_job_needs,
    fallback_question,
    generate_interview_questions,
    generate_next_main_question,
    get_default_questions,
    is_acceptable_question,
    jd_aware_fallback,
    question_quality_issues,
    shape_question_text,
)

REPORTED = [
    "How did you secure the $2?",
    "How did you explain a difficult point outside your team in the relevant experience freshworks as a Product Manager?",
    "What result in the leading effort invoke best matches your work as a Product Manager?",
]

# The same slot fill without the extra article the template used to omit.
SLOT_FILL = [
    "How did you explain a difficult point outside your team in relevant experience freshworks as a Product Manager?",
    "What result in leading effort invoke best matches your work as a Product Manager?",
]

MESSY_RESUME = """
Relevant experience
Freshworks — Leading the effort to invoke the notifications platform.
Secured $2M in expansion revenue.
"""


class QuestionQualityTests(unittest.TestCase):
    def test_reported_questions_are_rejected(self):
        for text in REPORTED + SLOT_FILL:
            self.assertFalse(is_acceptable_question(text), text)
            self.assertTrue(question_quality_issues(text), text)

    def test_currency_section_headers_and_verb_slots_are_distinct_reasons(self):
        self.assertIn("currency_fragment", question_quality_issues(REPORTED[0]))
        self.assertIn("section_header", question_quality_issues(REPORTED[1]))
        self.assertIn("ungrammatical_phrase", question_quality_issues(REPORTED[2]))

    def test_clean_questions_pass(self):
        accepted = [
            "How did you explain the AI Fluency Score to a team that had not used it?",
            "How did you measure the impact of the AI Fluency Score at HackerRank?",
            "How did you secure the $2 million expansion?",
            "What unclear problem did you choose to solve as a Product Manager?",
        ]
        for text in accepted:
            self.assertTrue(is_acceptable_question(text), text)

    def test_sentence_start_capitals_are_not_proper_nouns(self):
        source = "Explain the rollout to stakeholders.\nConversational sourcing co-pilot\nBuilt the score at Freshworks."
        question = "How did you explain the conversational sourcing co-pilot to stakeholders at Freshworks?"
        self.assertEqual(_lowercased_name(question, source), "")
        self.assertEqual(_lowercased_name("How did you explain it at freshworks?", source), "Freshworks")

    def test_lowercased_company_from_the_source_is_rejected(self):
        source = "Product Manager at Freshworks. Leading the notifications platform."
        jammed = "How did you explain a difficult point outside your team in the launch freshworks as a Product Manager?"
        self.assertIn("lowercased_name", question_quality_issues(jammed, source))
        natural = "How did you explain a difficult point to someone outside your team at Freshworks?"
        self.assertTrue(is_acceptable_question(natural, source))

    def test_fallback_is_a_clean_generic_with_no_slot(self):
        question = fallback_question(
            "Product Manager",
            "role_knowledge",
            1,
            "Abhilash N L\nCurrently\nI shipped a checkout rewrite with design and engineering.",
        )
        text = question["question_text"]
        self.assertIn("product manager", text.lower())
        self.assertNotIn("checkout", text.lower())
        self.assertNotIn("Abhilash", text)
        self.assertNotIn("Currently", text)
        self.assertNotRegex(text, r"\b(?:in|at) the .+ as a ")
        self.assertTrue(question["fallback"])
        self.assertTrue(is_acceptable_question(text, dimension="role_knowledge"))

    def test_messy_resume_falls_back_to_clean_questions(self):
        questions = get_default_questions("Product Manager", MESSY_RESUME)
        self.assertEqual(len(questions), 4)
        texts = [item["question_text"] for item in questions]
        for text in texts:
            self.assertTrue(is_acceptable_question(text, MESSY_RESUME), text)
            self.assertNotIn("relevant experience", text.lower())
            self.assertNotIn("effort invoke", text.lower())
            self.assertNotRegex(text, r"\$2(?![Mm]|\s+million)")
            self.assertNotIn("freshworks", text)
        joined = " ".join(texts)
        if "freshworks" in joined.lower():
            self.assertIn("Freshworks", joined)

    def test_regeneration_gives_up_on_a_clean_generic_question(self):
        bad = REPORTED[0]
        calls = []

        def revise(_text):
            calls.append(1)
            return bad

        result = coerce_acceptable_question(
            bad,
            revise,
            "What unclear problem did you choose to solve as a Product Manager?",
            attempts=2,
        )
        self.assertEqual(len(calls), 2)
        self.assertEqual(result, "What unclear problem did you choose to solve as a Product Manager?")
        self.assertTrue(is_acceptable_question(result))

    def test_model_question_with_a_broken_amount_is_replaced(self):
        bad = json.dumps(
            {
                "questions": [
                    {
                        "question_text": "How did you secure the $2?",
                        "question_type": "problem_solving",
                        "assesses": "ownership",
                        "key_points": "the amount and who owned the work",
                    }
                ]
            }
        )
        previous = os.environ.get("AI_STUB")
        os.environ["AI_STUB"] = "0"
        try:
            with patch("question_generation.GROQ_API_KEY", "test-key"), patch(
                "question_generation.complete_chat", return_value=bad
            ):
                import asyncio

                question = asyncio.run(
                    generate_next_main_question(
                        "Product manager for the checkout team.",
                        "I shipped a checkout rewrite with design and engineering.",
                        [],
                        1,
                        "product_manager",
                        [],
                    )
                )
        finally:
            if previous is None:
                os.environ.pop("AI_STUB", None)
            else:
                os.environ["AI_STUB"] = previous
        self.assertNotIn("$2", question["question_text"])
        self.assertTrue(is_acceptable_question(question["question_text"]))
        self.assertTrue(question["question_text"].endswith("?"))
        self.assertTrue(question["fallback"])

    def test_live_broken_questions_are_rejected(self):
        name = "Abhilash N L"
        resume = PM_RESUME
        broken = [
            (
                "What unclear problem did you choose to solve in the Abhilash N L Product as a Product Manager?",
                "problem_solving",
                "awkward_slot",
            ),
            (
                "What techniques did you apply in the conversational sourcing co-pilot to achieve a 50% reduction in time-to-hire?",
                "communication",
                "category_fit",
            ),
            (
                "What did you personally decide at Currently as a Product Manager?",
                "ownership",
                "temporal_entity",
            ),
            (
                "Where did you disagree with someone you depended on in the AI Agent as a Product Manager?",
                "collaboration",
                "awkward_slot",
            ),
        ]
        for text, dimension, reason in broken:
            issues = question_quality_issues(text, resume, dimension, name)
            self.assertIn(reason, issues, text)
            self.assertFalse(is_acceptable_question(text, resume, dimension, name), text)
        fine = "How did you measure the impact of the AI Fluency Score at HackerRank?"
        self.assertEqual(question_quality_issues(fine, resume, "role_knowledge", name), [])

    def test_entities_skip_the_name_and_currently(self):
        entities = extract_entities(PM_RESUME, PM_JD, "Abhilash N L")
        labels = [(item.kind, item.text) for item in entities]
        self.assertIn(("company", "HackerRank"), labels)
        self.assertIn(("company", "Freshworks"), labels)
        self.assertTrue(any(item.kind == "project" and "Fluency" in item.text for item in entities))
        blob = " ".join(item.text for item in entities)
        self.assertNotIn("Abhilash", blob)
        self.assertNotIn("Currently", blob)
        self.assertFalse(any("Agent" in item.text for item in entities))
        self.assertFalse(any(item.text.lower() in {"product manager", "job title"} for item in entities))

    def test_generated_questions_from_a_pm_resume_pass_the_gate(self):
        import asyncio

        questions = asyncio.run(generate_interview_questions(PM_JD, PM_RESUME))
        self.assertEqual(len(questions), 4)
        self.assertEqual(
            [item["dimension"] for item in questions],
            ["problem_solving", "communication", "ownership", "collaboration"],
        )
        for item in questions:
            issues = question_quality_issues(
                item["question_text"],
                PM_RESUME,
                item["dimension"],
                "Abhilash N L",
            )
            self.assertEqual(issues, [], item["question_text"])
            self.assertNotIn("Abhilash", item["question_text"])
            self.assertNotRegex(item["question_text"], r"\bCurrently\b")
            self.assertNotRegex(item["question_text"], r"\bin the .+ as a Product Manager")

    def test_judge_rejection_falls_back_to_a_clean_question(self):
        good = json.dumps(
            {
                "questions": [
                    {
                        "question_text": "What unclear problem did you decide to solve first in the checkout rewrite?",
                        "question_type": "problem_solving",
                        "assesses": "problem_solving",
                        "key_points": "the audience, the point, and whether they understood",
                    }
                ]
            }
        )
        rejected = json.dumps(
            {"acceptable": False, "natural": True, "category_fit": False, "reason": "wrong category"}
        )

        def complete(messages, **_kwargs):
            blob = str(messages)
            if "You judge one interview question" in blob:
                return rejected
            return good

        previous = os.environ.get("AI_STUB")
        os.environ["AI_STUB"] = "0"
        try:
            with patch("question_generation.GROQ_API_KEY", "test-key"), patch(
                "question_generation.complete_chat", side_effect=complete
            ):
                import asyncio

                question = asyncio.run(
                    generate_next_main_question(
                        PM_JD,
                        PM_RESUME,
                        [],
                        1,
                        "product_manager",
                        [],
                    )
                )
        finally:
            if previous is None:
                os.environ.pop("AI_STUB", None)
            else:
                os.environ["AI_STUB"] = previous
        self.assertTrue(question["fallback"])
        self.assertTrue(
            is_acceptable_question(question["question_text"], PM_RESUME, question["dimension"], "Abhilash N L")
        )
        self.assertNotIn("Abhilash", question["question_text"])

    def test_specific_questions_and_entity_role_phrasing_pass(self):
        resume = PM_RESUME
        name = "Abhilash N L"
        tied_to_the_job = [
            (
                "What was the toughest security problem you solved while building the AI Agent Studio trust layer at Freshworks?",
                "problem_solving",
            ),
            (
                "How did you explain the AI Fluency Score concept to stakeholders at HackerRank who were unfamiliar with AI assessments?",
                "communication",
            ),
            (
                "What did you personally decide at Freshworks to drive adoption when security was not ready?",
                "ownership",
            ),
            (
                "Where did you disagree with security or engineering about the trust layer at Freshworks?",
                "collaboration",
            ),
        ]
        entity_and_role = [
            ("What did you decide at Freshworks as a Product Manager?", "ownership"),
            ("How did you explain AI assessments to stakeholders at HackerRank as a Product Manager?", "communication"),
            ("How did you measure the AI Fluency Score at HackerRank?", "role_knowledge"),
        ]
        for text, dimension in tied_to_the_job:
            issues = question_quality_issues(text, resume, dimension, name, PM_JD)
            self.assertEqual(issues, [], text)
        for text, dimension in entity_and_role:
            issues = question_quality_issues(text, resume, dimension, name)
            self.assertEqual(issues, [], text)

    def test_question_without_a_job_need_is_rejected_when_a_jd_exists(self):
        generic = "What unclear problem did you choose to solve as a Product Manager?"
        self.assertIn("missing_job_need", question_quality_issues(generic, PM_RESUME, "problem_solving", "Abhilash N L", PM_JD))
        self.assertEqual(question_quality_issues(generic, PM_RESUME, "problem_solving", "Abhilash N L", ""), [])
        one_word = "What unclear problem did you solve when trust came up as a Product Manager?"
        self.assertNotIn("missing_job_need", question_quality_issues(one_word, PM_RESUME, "problem_solving", "Abhilash N L", PM_JD))
        unrelated = "What unclear problem did you solve while migrating a payments ledger?"
        self.assertIn("missing_job_need", question_quality_issues(unrelated, PM_RESUME, "problem_solving", "Abhilash N L", PM_JD))

    def test_fallback_rate_drops_for_specific_questions(self):
        """Offline comparison of the old slot rule versus the current gate. No model calls."""
        resume = PM_RESUME
        name = "Abhilash N L"
        old_slot = re.compile(
            r"\b(?:in|at)\s+(?:the\s+)?(?:[A-Za-z0-9][\w'+.-]*\s+){1,6}as an?\s+",
            re.IGNORECASE,
        )
        old_communication = re.compile(
            r"\b(explain|explaining|explained|align|aligned|persuad|communicat|convince|convinced|message|audience|present|presented)\b",
            re.I,
        )
        samples = [
            ("What was the toughest security problem you solved while building the AI Agent Studio trust layer at Freshworks?", "problem_solving", False),
            ("How did you explain the AI Fluency Score concept to stakeholders at HackerRank who were unfamiliar with AI assessments?", "communication", False),
            ("What did you personally decide at Freshworks to drive adoption of a new AI capability?", "ownership", False),
            ("Where did you disagree with security or engineering about the trust layer at Freshworks?", "collaboration", False),
            ("What did you decide at Freshworks as a Product Manager?", "ownership", False),
            ("How did you explain AI assessments to stakeholders at HackerRank as a Product Manager?", "communication", False),
            ("How did you secure the $2?", "ownership", True),
            ("How did you explain a difficult point outside your team in the relevant experience freshworks as a Product Manager?", "communication", True),
            ("What result in the leading effort invoke best matches your work as a Product Manager?", "problem_solving", True),
            ("What unclear problem did you choose to solve in the Abhilash N L Product as a Product Manager?", "problem_solving", True),
            ("What did you personally decide at Currently as a Product Manager?", "ownership", True),
            ("Where did you disagree with someone you depended on in the AI Agent as a Product Manager?", "collaboration", True),
            ("What techniques did you apply in the conversational sourcing co-pilot to achieve a 50% reduction in time-to-hire?", "communication", True),
        ]

        def old_rejected(text, dimension):
            if old_slot.search(text):
                return True
            if dimension == "communication" and not old_communication.search(text):
                return True
            if "$2" in text and "million" not in text.lower():
                return True
            return False

        before = sum(1 for text, dimension, _bad in samples if old_rejected(text, dimension))
        after = sum(
            1
            for text, dimension, _bad in samples
            if not is_acceptable_question(text, resume, dimension, name)
        )
        still_bad = [
            text
            for text, dimension, bad in samples
            if bad and is_acceptable_question(text, resume, dimension, name)
        ]
        self.assertEqual(still_bad, [])
        self.assertEqual(before, 8)
        self.assertEqual(after, 7)
        self.assertLess(after, before)
        flipped = [
            text
            for text, dimension, bad in samples
            if not bad and old_rejected(text, dimension) and is_acceptable_question(text, resume, dimension, name)
        ]
        self.assertEqual(len(flipped), 2)

    def test_a_copied_pattern_is_rejected(self):
        from question_generation import _FEW_SHOT_BY_DIMENSION

        copied = _FEW_SHOT_BY_DIMENSION["communication"]
        self.assertEqual(copied_example_issue(copied), "copied_example")
        self.assertIn(
            "copied_example",
            question_quality_issues(copied, PM_RESUME, "communication", "Abhilash N L", PM_JD),
        )

    def test_jd_aware_fallback_names_a_job_need(self):
        text = jd_aware_fallback("Product Manager", "problem_solving", PM_JD)
        self.assertIn("launch", text.lower())
        self.assertIn("hard problem", text.lower())
        self.assertFalse(text.lower().startswith("this role is"))
        self.assertFalse(text.lower().startswith("this role involves"))
        self.assertNotIn("This role involves", text)
        self.assertEqual(
            question_quality_issues(text, PM_RESUME, "problem_solving", "Abhilash N L", PM_JD),
            [],
        )

    def test_judge_rejection_is_repaired_with_the_job_before_fallback(self):
        first = (
            "What was the toughest security problem you solved while building the trust layer at Freshworks?"
        )
        repaired = (
            "What was the hardest security problem you solved for the enterprise IT launch at Freshworks?"
        )
        prompts = []

        def complete(messages, **_kwargs):
            blob = str(messages)
            prompts.append(blob)
            if "You judge one interview question" in blob:
                return json.dumps(
                    {
                        "acceptable": False,
                        "natural": True,
                        "category_fit": True,
                        "jd_link": True,
                        "reason": "must ask how they framed an unclear problem",
                    }
                )
            if "Rewrite this question" in blob or "rewrite one interview question" in blob.lower():
                return repaired
            return json.dumps(
                {
                    "questions": [
                        {
                            "question_text": first,
                            "question_type": "problem_solving",
                            "assesses": "problem_solving",
                            "key_points": "the problem and the approach",
                        }
                    ]
                }
            )

        previous = os.environ.get("AI_STUB")
        os.environ["AI_STUB"] = "0"
        try:
            with patch("question_generation.GROQ_API_KEY", "test-key"), patch(
                "question_generation.complete_chat", side_effect=complete
            ):
                import asyncio

                question = asyncio.run(
                    generate_next_main_question(PM_JD, PM_RESUME, [], 1, "product_manager", [])
                )
        finally:
            if previous is None:
                os.environ.pop("AI_STUB", None)
            else:
                os.environ["AI_STUB"] = previous
        self.assertEqual(question["question_text"], repaired)
        self.assertFalse(question["fallback"])
        repair_prompts = [item for item in prompts if "Rewrite this question" in item]
        self.assertTrue(repair_prompts)
        self.assertIn("launch AI agents", repair_prompts[-1])
        self.assertIn("judge", repair_prompts[-1])

    def test_mock_generation_fallback_rate_on_the_production_case(self):
        """No Groq key in this environment. Replay the four production failures with a mock model."""
        from question_generation import _FEW_SHOT_BY_DIMENSION, _generic_question, shape_question_text

        repairs = {
            "problem_solving": "What was the hardest security problem you solved for the enterprise IT launch at Freshworks?",
            "communication": "How did you explain AI assessments to stakeholders at HackerRank who were unfamiliar with them?",
        }
        incoming = {
            "problem_solving": "What was the toughest security problem you solved while building the trust layer at Freshworks?",
            "communication": _FEW_SHOT_BY_DIMENSION["communication"].split(". ")[-1],
            "ownership": "What did you personally decide about the conversational sourcing co-pilot to drive adoption when security was not ready?",
            "collaboration": "Where did you disagree with engineering about security and trust at Freshworks?",
        }

        def complete(messages, **_kwargs):
            blob = str(messages)
            if "You judge one interview question" in blob:
                rejected = "toughest security" in blob
                return json.dumps(
                    {
                        "acceptable": not rejected,
                        "natural": True,
                        "category_fit": True,
                        "jd_link": True,
                        "reason": "must ask how they framed an unclear problem" if rejected else "ok",
                    }
                )
            if "Rewrite this question" in blob:
                if "toughest security" in blob:
                    return repairs["problem_solving"]
                return repairs["communication"]
            return ""

        previous = os.environ.get("AI_STUB")
        os.environ["AI_STUB"] = "0"
        kept = []
        try:
            with patch("question_generation.GROQ_API_KEY", "test-key"), patch(
                "question_generation.complete_chat", side_effect=complete
            ):
                for dimension, text in incoming.items():
                    kept.append(
                        shape_question_text(
                            text,
                            role="Product Manager",
                            dimension=dimension,
                            main_index=1,
                            resume=PM_RESUME,
                            priors=[],
                            technical_rule="",
                            use_model=True,
                            sources=PM_JD,
                        )
                    )
        finally:
            if previous is None:
                os.environ.pop("AI_STUB", None)
            else:
                os.environ["AI_STUB"] = previous
        generics = [_generic_question("Product Manager", dimension) for dimension in incoming]
        bare = [text for text in kept if text in generics]
        # The logged interview fell back on 3 of 4 categories. This replay keeps all 4.
        self.assertEqual(len(bare), 0)
        self.assertEqual(len(kept), 4)
        self.assertEqual(kept[0], repairs["problem_solving"])
        self.assertEqual(kept[1], repairs["communication"])
        for text in kept:
            self.assertEqual(question_quality_issues(text, PM_RESUME, "", "Abhilash N L", PM_JD), [])

    def test_needs_come_from_responsibilities_not_the_culture_blurb(self):
        needs = extract_job_needs(REAL_STYLE_JD)
        blob = " ".join(needs).lower()
        self.assertNotIn("team operates", blob)
        self.assertNotIn("close proximity", blob)
        self.assertNotIn("apac", blob)
        self.assertTrue(any("security" in need or "trust" in need for need in needs))
        self.assertTrue(any(need.split()[0] in {"own", "explain", "decide", "work"} for need in needs))
        linked = (
            "When you built the security and trust layer for AI Agent Studio at Freshworks, "
            "how did you troubleshoot the policy-based ACL challenges?"
        )
        self.assertNotIn(
            "missing_job_need",
            question_quality_issues(linked, PM_RESUME, "problem_solving", "Abhilash N L", REAL_STYLE_JD),
        )
        seen = set()
        for dimension in ("problem_solving", "communication", "ownership", "collaboration"):
            text = jd_aware_fallback("Product Manager", dimension, REAL_STYLE_JD)
            self.assertNotIn("The team operates", text)
            self.assertNotIn("This role involves The", text)
            self.assertNotRegex(text, r"This role involves\s+[A-Z]")
            self.assertTrue(text.endswith("?"))
            self.assertEqual(
                question_quality_issues(text, PM_RESUME, dimension, "Abhilash N L", REAL_STYLE_JD),
                [],
                text,
            )
            seen.add(text)
        self.assertEqual(len(seen), 4)

    def test_fallbacks_are_single_natural_questions(self):
        from question_generation import _generic_question

        samples = []
        for dimension in ("problem_solving", "communication", "ownership", "collaboration"):
            samples.append(_generic_question("Product Manager", dimension))
            samples.append(_generic_question("Sales", dimension))
            samples.append(jd_aware_fallback("Product Manager", dimension, ""))
            samples.append(jd_aware_fallback("Product Manager", dimension, REAL_STYLE_JD))
            samples.append(jd_aware_fallback("Forward-Deployed Engineer", dimension, PM_JD))
        for text in samples:
            lowered = text.lower()
            self.assertFalse(lowered.startswith("this role is"), text)
            self.assertFalse(lowered.startswith("this role involves"), text)
            self.assertFalse(lowered.startswith("this role requires"), text)
            for sentence in re.split(r"(?<=[.!?])\s+", text):
                if re.match(r"(?i)(tell|describe)\b", sentence.strip()):
                    self.assertTrue(sentence.rstrip().endswith("."), sentence)

    def test_ownership_question_survives_a_rate_limit(self):
        original = (
            "What decisions did you make while owning the security and trust layer "
            "for AI Agent Studio that unlocked close to $2?"
        )
        jd = "Responsibilities\n- Own the security and trust layer for the AI agent platform.\n"
        previous = os.environ.get("AI_STUB")
        os.environ["AI_STUB"] = "0"
        try:
            with patch("question_generation.GROQ_API_KEY", "test-key"), patch(
                "question_generation.complete_chat", side_effect=RuntimeError("429")
            ):
                text = shape_question_text(
                    original,
                    role="Product Manager",
                    dimension="ownership",
                    main_index=3,
                    resume=PM_RESUME,
                    priors=[],
                    technical_rule="",
                    use_model=True,
                    sources=jd,
                )
        finally:
            if previous is None:
                os.environ.pop("AI_STUB", None)
            else:
                os.environ["AI_STUB"] = previous
        self.assertIn("security and trust", text.lower())
        self.assertNotIn("$2", text)
        self.assertFalse(text.lower().startswith("this role is"))
        self.assertFalse(text.lower().startswith("this role involves"))

    def test_a_question_that_only_misses_the_job_link_is_kept(self):
        original = "What was the toughest outage you solved while migrating a payments ledger?"

        def complete(messages, **_kwargs):
            blob = str(messages)
            if "You judge one interview question" in blob:
                return json.dumps(
                    {
                        "acceptable": True,
                        "natural": True,
                        "category_fit": True,
                        "jd_link": False,
                        "reason": "no job link",
                    }
                )
            return original

        previous = os.environ.get("AI_STUB")
        os.environ["AI_STUB"] = "0"
        try:
            with patch("question_generation.GROQ_API_KEY", "test-key"), patch(
                "question_generation.complete_chat", side_effect=complete
            ):
                text = shape_question_text(
                    original,
                    role="Product Manager",
                    dimension="problem_solving",
                    main_index=1,
                    resume=PM_RESUME,
                    priors=[],
                    technical_rule="",
                    use_model=True,
                    sources=REAL_STYLE_JD,
                )
        finally:
            if previous is None:
                os.environ.pop("AI_STUB", None)
            else:
                os.environ["AI_STUB"] = previous
        self.assertEqual(text, original)
        self.assertNotIn("This role requires", text)
        self.assertNotIn("The team operates", text)

    def test_rate_limit_backs_off_then_returns_the_completion(self):
        calls = {"n": 0}

        class RateLimit(Exception):
            def __init__(self):
                super().__init__("429 too many requests")
                self.status_code = 429

        class Response:
            class Choice:
                class Message:
                    content = "What security problem did you solve?"

                message = Message()

            choices = [Choice()]
            usage = None

        class Completions:
            def create(self, **_kwargs):
                calls["n"] += 1
                if calls["n"] < 3:
                    raise RateLimit()
                return Response()

        class Client:
            class Chat:
                completions = Completions()

            chat = Chat()

        with patch("question_generation.GROQ_API_KEY", "test-key"), patch(
            "question_generation.get_client", return_value=Client()
        ), patch("question_generation.time.sleep") as slept:
            text = complete_chat([{"role": "user", "content": "hi"}], max_completion_tokens=40)
        self.assertEqual(text, "What security problem did you solve?")
        self.assertEqual(calls["n"], 3)
        self.assertEqual(len(slept.call_args_list), 2)


PM_JD = """Job Title: Product Manager
Launch AI agents for enterprise IT.
Own adoption of new AI capabilities, including security and trust.
Explain AI assessments to stakeholders who are unfamiliar with them.
Work through disagreements with security and engineering.
"""
PM_RESUME = """
Abhilash N L
abhilash@example.com
Product Manager

Experience
Currently — Product Manager, building AI products
HackerRank
Built the AI Fluency Score for customer interviews.
Freshworks
Shipped AI Agents that handled support questions.
Conversational sourcing co-pilot
Cut time-to-hire by 50%.
"""

REAL_STYLE_JD = """Job Title: Product Manager

About the job
We are building AI agents for enterprise IT teams who need to adopt new capabilities without giving up security or trust. The work spans many regions and the company cares deeply about how people collaborate, learn, and grow together over the long term of their careers here.

The team operates with close proximity to APAC markets, fostering strong partnerships.

Responsibilities
- Own the launch of AI agents for enterprise IT, including how customers adopt them, how security and trust are designed into the product, and how you measure whether the rollout actually changed the way teams work.
- Explain AI assessments and the trust model to stakeholders who are unfamiliar with them, and keep the explanation concrete enough that a buyer can repeat it.
- Decide what ships when security, product, and customer teams disagree about the trust layer, and carry the outcome yourself.
- Work through disagreements with security and engineering on policy-based access control for the agent platform, including the tradeoffs that take more than a week to settle.

Perks
- Health insurance and a learning stipend.
"""


if __name__ == "__main__":
    unittest.main()
