/** When question audio should stop blocking the interview and listening should start. */

export const PLAYBACK_START_TIMEOUT_MS = 2000;
export const PLAYBACK_DURATION_SLACK_MS = 1500;

export function playbackFailure({ playing, elapsedMs, durationSeconds }) {
  if (!playing && elapsedMs >= PLAYBACK_START_TIMEOUT_MS) return "stalled";
  const durationMs = Number(durationSeconds) * 1000;
  if (
    playing &&
    Number.isFinite(durationMs) &&
    durationMs > 200 &&
    durationMs < 120000 &&
    elapsedMs >= durationMs + PLAYBACK_DURATION_SLACK_MS
  ) {
    return "duration_cap";
  }
  return "";
}
