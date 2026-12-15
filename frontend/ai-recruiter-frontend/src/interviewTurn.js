/**
 * Decides when a hands-free interview may listen, upload, or move on.
 * Playback ending is the only way into listening. Silence uploads once.
 * No-speech never speaks the question again. It uploads and moves on.
 */
export function createTurnController() {
  let mode = "idle";
  let questionKey = "";
  let uploadedKey = "";

  return {
    get mode() {
      return mode;
    },
    startPlayback(key) {
      if (key) questionKey = String(key);
      mode = "speaking";
      return "play";
    },
    playbackEnded() {
      if (mode !== "speaking") return "ignore";
      mode = "listening";
      return "listen";
    },
    vad(event) {
      if (mode !== "listening") return "ignore";
      if (event === "silence" || event === "max") {
        mode = "uploading";
        uploadedKey = questionKey;
        return "upload";
      }
      if (event === "reprompt" || event === "no-speech") {
        mode = "uploading";
        uploadedKey = questionKey;
        return "upload-silent";
      }
      return "wait";
    },
    uploaded({ nextKey, completed }) {
      if (mode !== "uploading") return "ignore";
      if (completed || !nextKey) {
        mode = "goodbye";
        questionKey = "";
        return "goodbye";
      }
      if (String(nextKey) === uploadedKey) {
        mode = "listening";
        return "listen";
      }
      questionKey = String(nextKey);
      mode = "speaking";
      return "play-next";
    },
    // The answer was not saved. Stay on this question and wait for an explicit retry.
    uploadFailed() {
      if (mode === "uploading" || mode === "speaking") {
        mode = "listening";
        return "retry";
      }
      if (mode === "listening") return "retry";
      return "ignore";
    },
  };
}

export function recoverFromUploadError(message) {
  if (/already completed/i.test(message || "")) return "goodbye";
  return "retry";
}
