import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import axios from "axios";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import InterviewPage from "./InterviewPage";

jest.setTimeout(20000);

function liveTrack(kind) {
  return { kind, readyState: "live", enabled: true, stop: jest.fn() };
}

function stream() {
  const audio = liveTrack("audio");
  const video = liveTrack("video");
  return {
    getTracks: () => [audio, video],
    getAudioTracks: () => [audio],
    getVideoTracks: () => [video],
  };
}

beforeEach(() => {
  const posts = [];
  axios.get.mockImplementation((url) => {
    if (String(url).includes("/session")) {
      return Promise.resolve({
        data: {
          status: "ready",
          ready: true,
          is_mock: true,
          current_question: {
            id: "q1",
            question_text: "What was the hardest security problem you solved?",
            sequence_number: 1,
            progress_label: "Question 1",
          },
        },
      });
    }
    return Promise.resolve({ data: {} });
  });
  axios.post.mockImplementation((url, body) => {
    posts.push(`${url} ${body && body.event ? body.event : ""}`);
    return Promise.resolve({ data: new ArrayBuffer(8), headers: {} });
  });
  global.__posts = posts;

  class FakeContext {
    constructor() {
      this.state = "running";
      this.destination = {};
    }
    resume() {
      return Promise.resolve();
    }
    close() {
      return Promise.resolve();
    }
    createAnalyser() {
      return {
        fftSize: 2048,
        getByteTimeDomainData(buffer) {
          buffer.fill(128);
        },
        connect() {},
      };
    }
    createMediaStreamSource() {
      return { connect() {} };
    }
    createGain() {
      return { gain: { value: 0 }, connect() {} };
    }
  }
  global.AudioContext = FakeContext;
  global.MediaStream = class {
    constructor(tracks) {
      this._tracks = tracks || [];
    }
    getAudioTracks() {
      return this._tracks;
    }
    getTracks() {
      return this._tracks;
    }
  };
  global.MediaRecorder = class {
    constructor() {
      this.state = "inactive";
      this.onstop = null;
      this.ondataavailable = null;
      this.onerror = null;
    }
    start() {
      this.state = "recording";
    }
    stop() {
      this.state = "inactive";
      if (this.onstop) this.onstop();
    }
  };
  global.MediaRecorder.isTypeSupported = () => true;
  global.URL.createObjectURL = jest.fn(() => "blob:question");
  global.URL.revokeObjectURL = jest.fn();
  window.HTMLMediaElement.prototype.play = () => ({
    then(_ok, onError) {
      if (onError) onError(new Error("blocked"));
      return this;
    },
    catch(onError) {
      if (onError) onError(new Error("blocked"));
      return this;
    },
  });
  window.HTMLMediaElement.prototype.pause = () => {};
  navigator.mediaDevices = {
    getUserMedia: jest.fn(() => Promise.resolve(stream())),
  };
});

test("blocked question audio still starts listening", async () => {
  render(
    <MemoryRouter initialEntries={["/interview/abc"]}>
      <Routes>
        <Route path="/interview/:id" element={<InterviewPage />} />
      </Routes>
    </MemoryRouter>
  );
  const begin = await screen.findByRole("button", { name: /begin interview/i }, { timeout: 4000 });
  await waitFor(() => expect(begin).toBeEnabled(), { timeout: 4000 });
  fireEvent.click(begin);
  expect(await screen.findByText(/^listening/i, {}, { timeout: 4000 })).toBeInTheDocument();
  expect(screen.getByText(/hardest security problem/i)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /done answering/i })).not.toBeInTheDocument();
  expect(await screen.findByText(/moving on in 2/i, {}, { timeout: 4000 })).toBeInTheDocument();
  await waitFor(
    () => {
      expect((global.__posts || []).join(" ")).toMatch(/talk-video/);
    },
    { timeout: 5000 }
  );
  const speakCalls = (global.__posts || []).filter((item) => item.includes("/speak"));
  expect(speakCalls).toHaveLength(1);
  expect((global.__posts || []).join(" ")).toMatch(/playback_failed/);
  expect((global.__posts || []).join(" ")).toMatch(/listening_started/);
});
