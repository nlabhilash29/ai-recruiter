"""Questions must be grammatical before they are shown.

The ready screen and the interview used to slot the first few lowercase
resume tokens into a template. These cases are the ones a recruiter actually
received, and the generator has to reject them.
"""

import json
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("AI_STUB", "1")
os.environ.setdefault("GROQ_API_KEY", "")

from question_generation import (
    coerce_acceptable_question,
    fallback_question,
    generate_next_main_question,
    get_default_questions,
    is_acceptable_question,
    question_quality_issues,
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
            "What result in the checkout rewrite best matches your work as a Product Manager?",
            "How did you explain a difficult point outside your team at Freshworks as a Product Manager?",
            "How did you secure the $2 million expansion?",
            "What unclear problem did you choose to solve as a Product Manager?",
        ]
        for text in accepted:
            self.assertTrue(is_acceptable_question(text), text)

    def test_lowercased_company_from_the_source_is_rejected(self):
        source = "Product Manager at Freshworks. Leading the notifications platform."
        jammed = "How did you explain a difficult point outside your team in the launch freshworks as a Product Manager?"
        self.assertIn("lowercased_name", question_quality_issues(jammed, source))
        natural = "How did you explain a difficult point outside your team at Freshworks as a Product Manager?"
        self.assertTrue(is_acceptable_question(natural, source))

    def test_fallback_uses_a_real_anchor_instead_of_a_token_slot(self):
        question = fallback_question(
            "Product Manager",
            "role_knowledge",
            1,
            "I shipped a checkout rewrite with design and engineering.",
        )
        text = question["question_text"]
        self.assertIn("checkout", text.lower())
        self.assertIn("Product Manager", text)
        self.assertTrue(question["fallback"])
        self.assertTrue(is_acceptable_question(text))
        self.assertNotIn("relevant experience", text.lower())

    def test_messy_resume_falls_back_to_clean_questions(self):
        questions = get_default_questions("Product Manager", MESSY_RESUME)
        self.assertEqual(len(questions), 5)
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


if __name__ == "__main__":
    unittest.main()
