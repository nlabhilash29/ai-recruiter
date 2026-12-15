import { fireEvent, render, screen } from "@testing-library/react";
import ResultsView from "./ResultsView";

const rubric = {
  dimensions: [
    { id: "problem_solving", label: "Problem solving", weight: 30, descriptor: "How they frame problems." },
    {
      id: "ownership",
      label: "Ownership",
      weight: 20,
      descriptor: "What they personally delivered.",
      anchors: { 8: "They owned the decision or the work, and they name a result." },
    },
  ],
};

test("an older report still shows a role knowledge score", () => {
  render(
    <ResultsView
      report={{
        candidate: { name: "Ada Lovelace" },
        job_description: { title: "Product Manager" },
        interview_summary: { overall_recommendation: "Yes — advance" },
        scoring: {
          overall_score: 8,
          dimension_scores: { role_knowledge: 8, problem_solving: 7 },
          rubric: {
            dimensions: [
              { id: "role_knowledge", label: "Role knowledge", weight: 20, descriptor: "Shows judgment about the work." },
              { id: "problem_solving", label: "Problem solving", weight: 25, descriptor: "How they frame problems." },
            ],
          },
          legacy: false,
        },
        questions: [
          {
            id: "q1",
            question_text: "How did you measure the impact of the AI Fluency Score?",
            dimension: "role_knowledge",
            responses: [{ response_text: "We tracked usage weekly.", dimension_scores: { role_knowledge: 8 }, score: 8 }],
          },
        ],
      }}
    />
  );
  expect(screen.getByText("Role knowledge")).toBeInTheDocument();
  expect(screen.getByText("How did you measure the impact of the AI Fluency Score?")).toBeInTheDocument();
});

test("an interview with no assessable answers says Not assessed, never 0.0", () => {
  render(
    <ResultsView
      report={{
        candidate: { name: "Sam Silent" },
        job_description: { title: "Customer Success Manager" },
        interview_summary: { overall_recommendation: "Not enough evidence to recommend yet" },
        scoring: {
          overall_score: null,
          technical_score: null,
          communication_score: null,
          cultural_fit_score: null,
          dimension_scores: { problem_solving: null, ownership: null },
          rubric,
          legacy: false,
        },
        questions: [],
      }}
    />
  );
  expect(screen.queryByText("0.0")).not.toBeInTheDocument();
  expect(screen.queryByText("/10")).not.toBeInTheDocument();
  expect(screen.getAllByText("Not assessed").length).toBeGreaterThanOrEqual(3);
});

test("a scored interview still shows the number out of 10", () => {
  render(
    <ResultsView
      report={{
        scoring: {
          overall_score: 7.46,
          dimension_scores: { problem_solving: 8, ownership: 7 },
          rubric,
          legacy: false,
        },
        questions: [],
      }}
    />
  );
  expect(screen.getByText("7.5")).toBeInTheDocument();
  expect(screen.getByText("8.0/10")).toBeInTheDocument();
});

test("a recruiter question card shows the score, a short transcript, and no trace details", () => {
  const words = Array.from({ length: 60 }, (_, index) => `word${index}`);
  render(
    <ResultsView
      explain
      report={{
        interview_id: "iv-1",
        observability: { trace_url: "https://cloud.langfuse.com/project/p/traces/abc", model: "openai/gpt-oss-120b" },
        scoring: { rubric, legacy: false, dimension_scores: {} },
        questions: [
          {
            id: "q1",
            progress_label: "Question 1 of 5",
            question_text: "What did you decide?",
            dimension: "ownership",
            responses: [
              {
                id: "r1",
                response_text: words.join(" "),
                score: 7,
                ai_feedback: "You named the decision.",
                improvement_suggestions: "Add a metric.",
                evidence: "I chose the checkout rewrite",
                score_reason: "Naming the decision pushed the score up. A measured result would have scored higher.",
                dimension_scores: { ownership: 7, problem_solving: null },
                not_assessed_reason: null,
                confidence: { reasons: ["The evidence quote appears in the transcript."] },
              },
            ],
          },
          {
            id: "q2",
            progress_label: "Question 2 of 5",
            question_text: "What happened next?",
            responses: [
              {
                id: "r2",
                response_text: "Yes.",
                score: null,
                ai_feedback: "There wasn't enough content.",
                dimension_scores: {},
                not_assessed_reason: "thin",
              },
            ],
          },
          {
            id: "q3",
            progress_label: "Question 3 of 5",
            question_text: "What did you own?",
            responses: [
              {
                id: "r3",
                response_text: "I owned the rollout.",
                score: 8,
                evidence: "I owned the rollout",
                dimension_scores: { ownership: 8 },
              },
            ],
          },
        ],
      }}
    />
  );
  expect(screen.getByText("7.0/10")).toBeInTheDocument();
  expect(screen.getByText("Ownership 7.0/10")).toBeInTheDocument();
  expect(screen.getByText(/Naming the decision pushed the score up/)).toBeInTheDocument();
  expect(screen.getAllByText(/Evidence:/).length).toBeGreaterThan(0);
  expect(screen.getByText("Ownership is 8.0/10: They owned the decision or the work, and they name a result.")).toBeInTheDocument();
  expect(screen.getAllByText("Not assessed").length).toBeGreaterThan(0);
  expect(screen.getByText("The answer is too thin to assess.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "View more" })).toBeInTheDocument();
  expect(screen.queryByText("What to improve")).not.toBeInTheDocument();
  expect(screen.queryByText("Open this trace in Langfuse")).not.toBeInTheDocument();
  expect(screen.queryByText("openai/gpt-oss-120b")).not.toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: "Helpful" }).length).toBe(3);
  fireEvent.click(screen.getByRole("button", { name: "View more" }));
  expect(screen.getByRole("button", { name: "View less" })).toBeInTheDocument();
  expect(screen.getByText(words.join(" "))).toBeInTheDocument();
});
