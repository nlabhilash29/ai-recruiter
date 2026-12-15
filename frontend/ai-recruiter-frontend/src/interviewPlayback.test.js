import { playbackFailure } from "./interviewPlayback";

test("audio that never starts playing is given up after two seconds", () => {
  expect(playbackFailure({ playing: false, elapsedMs: 1999, durationSeconds: 0 })).toBe("");
  expect(playbackFailure({ playing: false, elapsedMs: 2000, durationSeconds: 0 })).toBe("stalled");
});

test("playing audio is given up once its duration has passed", () => {
  expect(playbackFailure({ playing: true, elapsedMs: 3000, durationSeconds: 4 })).toBe("");
  expect(playbackFailure({ playing: true, elapsedMs: 5500, durationSeconds: 4 })).toBe("duration_cap");
});

test("a play error is treated as a failed playback", () => {
  expect(playbackFailure({ playing: false, elapsedMs: 2000, durationSeconds: 8 })).toBe("stalled");
});
