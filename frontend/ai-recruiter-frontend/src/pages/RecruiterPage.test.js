import { fireEvent, render, screen } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter } from "react-router-dom";
import RecruiterPage, { questionTexts, readyRows } from "./RecruiterPage";

const DESCRIPTION = "Turns an unclear situation into options, chooses one, and says how they would know it worked.";

beforeEach(() => {
  axios.get.mockImplementation((url) => {
    if (String(url).includes("/recruiter/access")) {
      return Promise.resolve({ data: { auth_required: false } });
    }
    return Promise.resolve({ data: [] });
  });
  axios.post.mockResolvedValue({ data: {} });
});

test("groups several questions, including a fallback, under one category", () => {
  const evaluation = [
    {
      id: "problem_solving",
      label: "Problem solving",
      description: DESCRIPTION,
      questions: [
        { question_text: "What unclear problem did you choose to solve as a Product Manager?" },
        { question_text: "What tradeoff did you weigh on the checkout rewrite?", fallback: true },
      ],
    },
    { id: "communication", label: "Communication", description: "Makes the point easy to follow.", questions: [] },
  ];
  const rows = readyRows(evaluation, []);
  expect(rows).toEqual([
    {
      id: "problem_solving",
      label: "Problem solving",
      lines: [
        "What unclear problem did you choose to solve as a Product Manager?",
        "What tradeoff did you weigh on the checkout rewrite?",
      ],
    },
  ]);
  expect(questionTexts(evaluation[1], [
    { dimension: "communication", question_text: "How did you explain a difficult point outside your team?", fallback: true },
  ])).toEqual(["How did you explain a difficult point outside your team?"]);
});

test("the ready screen shows the question text instead of the category description", async () => {
  axios.post.mockImplementation((url) => {
    if (String(url).includes("/interview/create")) {
      return Promise.resolve({
        data: {
          interview_id: "11111111-1111-1111-1111-111111111111",
          evaluation: [
            {
              id: "problem_solving",
              label: "Problem solving",
              description: DESCRIPTION,
              questions: [
                { question_text: "What unclear problem did you choose to solve in the checkout rewrite?" },
                { question_text: "Which option did you drop on the checkout rewrite?", fallback: true },
              ],
            },
            {
              id: "communication",
              label: "Communication",
              description: "Makes the point easy to follow and backs it with a concrete example.",
              questions: [
                { question_text: "How did you explain a difficult point outside your team at Freshworks?" },
              ],
            },
          ],
          questions: [],
        },
      });
    }
    return Promise.resolve({ data: {} });
  });

  render(
    <MemoryRouter>
      <RecruiterPage />
    </MemoryRouter>
  );

  fireEvent.click(screen.getByRole("button", { name: /create new interview/i }));
  fireEvent.change(screen.getByLabelText(/^job description$/i), { target: { value: "Build the checkout roadmap." } });
  fireEvent.change(screen.getByLabelText(/^resume$/i), { target: { value: "I shipped a checkout rewrite." } });
  fireEvent.click(screen.getByRole("button", { name: /^create interview$/i }));

  expect(await screen.findByRole("heading", { name: /questions are ready/i })).toBeInTheDocument();
  expect(screen.getByText("The candidate will be asked:")).toBeInTheDocument();
  expect(screen.getByText("Problem solving")).toBeInTheDocument();
  expect(screen.getByText("What unclear problem did you choose to solve in the checkout rewrite?")).toBeInTheDocument();
  expect(screen.getByText("Which option did you drop on the checkout rewrite?")).toBeInTheDocument();
  expect(screen.getByText("How did you explain a difficult point outside your team at Freshworks?")).toBeInTheDocument();
  expect(screen.queryByText(DESCRIPTION)).not.toBeInTheDocument();
  expect(screen.queryByText(/makes the point easy to follow/i)).not.toBeInTheDocument();
});
