// Voice: Claude-style real-time dictation with live rolling self-correction.
// Primary path: MediaRecorder + audio-reactive equalizer -> POST /api/voice/transcribe
// (reuses the server's OPENAI_API_KEY; supports English, Hindi & Hinglish in all browsers).
// Fallback path: browser SpeechRecognition when server transcription is unavailable.
import { $ } from "./dom.js";

const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
const HasRecorder = Boolean(navigator.mediaDevices?.getUserMedia && window.MediaRecorder);
const SPEAK_KEY = "twiggy.speak";
const DEFAULT_PLACEHOLDER = "Something spicy under ₹300, no peanuts";
const MAX_RECORD_MS = 45000;
const LIVE_INTERVAL_MS = 1400;
const PROBLEMS = {
  "not-allowed": "Microphone access was blocked. Allow microphone permission in your browser.",
  "service-not-allowed": "Microphone access was blocked. Allow microphone permission in your browser.",
  "no-speech": "I didn't hear anything. Tap the microphone and speak clearly.",
  "audio-capture": "No microphone was found on this device.",
  "network": "Browser voice recognition failed. Please try again or type instead.",
};

let activeSession = null;   // { stop(sendNow), cancel() } while recording
let transcribing = false;
let serverVoiceAvailable = true;
let speakOn = localStorage.getItem(SPEAK_KEY) === "on";

function formatElapsed(ms) {
  const total = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

function pickAudioMime() {
  if (!window.MediaRecorder?.isTypeSupported) return "";
  for (const mime of ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"]) {
    if (MediaRecorder.isTypeSupported(mime)) return mime;
  }
  return "";
}

function fitRows(input) {
  if (!input) return;
  const lines = input.value.split("\n").reduce((n, line) => n + Math.max(1, Math.ceil(line.length / 64)), 0);
  input.rows = Math.min(4, Math.max(1, lines));
}

function joinDraft(prefix, spoken) {
  const a = prefix.trim();
  const b = spoken.trim();
  return !a ? b : !b ? a : `${a} ${b}`;
}

async function requestTranscription(blob, mime, signal) {
  const response = await fetch("/api/voice/transcribe", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": mime || blob.type || "audio/webm" },
    body: blob,
    signal,
  });
  let body = null;
  try { body = await response.json(); } catch { /* not JSON */ }
  if (!response.ok) {
    const error = new Error(body?.error?.message || "Could not transcribe voice.");
    error.status = response.status;
    error.code = body?.error?.code;
    throw error;
  }
  return String(body?.text || "").trim();
}

function startAudioMeter(stream, onLevel) {
  const AudioContextCtor = window.AudioContext || window.webkitAudioContext;
  if (!AudioContextCtor) return () => {};
  let ctx = null;
  let rafId = null;
  let active = true;
  try {
    ctx = new AudioContextCtor();
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 256;
    ctx.createMediaStreamSource(stream).connect(analyser);
    const samples = new Uint8Array(analyser.fftSize);
    const tick = () => {
      if (!active) return;
      analyser.getByteTimeDomainData(samples);
      let sum = 0;
      for (let i = 0; i < samples.length; i++) {
        const v = (samples[i] - 128) / 128;
        sum += v * v;
      }
      const rms = Math.sqrt(sum / samples.length);
      onLevel(rms > 0.14 ? 4 : rms > 0.08 ? 3 : rms > 0.04 ? 2 : rms > 0.015 ? 1 : 0);
      rafId = requestAnimationFrame(tick);
    };
    rafId = requestAnimationFrame(tick);
  } catch { /* decorative meter only */ }
  return () => {
    active = false;
    if (rafId) cancelAnimationFrame(rafId);
    if (ctx) { try { ctx.close(); } catch { /* ignore */ } }
  };
}

function createVoiceUI() {
  const mic = $("#mic");
  const status = $("#voice-status");
  const composer = $("#composer");
  const wave = $("#voice-wave");
  const timer = $("#voice-timer");
  const cancelButton = $("#voice-cancel");
  const input = $("#msg");
  let timerId = null;
  let maxStopId = null;

  function setLevel(level) {
    if (!wave) return;
    for (let i = 0; i <= 4; i++) wave.classList.toggle(`level-${i}`, i === level);
  }

  function clearTimers() {
    clearInterval(timerId);
    clearTimeout(maxStopId);
    timerId = null;
    maxStopId = null;
    setLevel(0);
  }

  function setListening(on, message = "", onMax = null) {
    mic.setAttribute("aria-pressed", String(on));
    mic.classList.toggle("listening", on);
    mic.setAttribute("aria-label", on ? "Stop voice input" : "Speak your order");
    mic.title = on ? "Stop dictation (or press Send to send immediately)" : "Voice input (English / Hindi / Hinglish)";
    const micIcon = $(".mic-icon", mic);
    const stopIcon = $(".mic-stop", mic);
    if (micIcon) micIcon.hidden = on;
    if (stopIcon) stopIcon.hidden = !on;
    if (composer) composer.classList.toggle("listening", on);
    if (wave) wave.hidden = !on;
    if (cancelButton) cancelButton.hidden = !on;
    if (input) input.placeholder = on ? "Listening… speak in English, Hindi or Hinglish" : DEFAULT_PLACEHOLDER;
    status.textContent = message;
    clearTimers();
    if (on) {
      const started = Date.now();
      if (timer) timer.textContent = "0:00";
      timerId = setInterval(() => { if (timer) timer.textContent = formatElapsed(Date.now() - started); }, 250);
      if (onMax) maxStopId = setTimeout(onMax, MAX_RECORD_MS);
    }
  }

  return { mic, status, cancelButton, input, setLevel, setListening };
}

async function startServerRecorder(ui, onText, fallbackToBrowser) {
  const baseDraft = ui.input.value.trim();
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (error) {
    const name = error?.name || "";
    ui.status.textContent = (name === "NotAllowedError" || name === "PermissionDeniedError")
      ? PROBLEMS["not-allowed"]
      : (name === "NotFoundError" || name === "DevicesNotFoundError")
        ? PROBLEMS["audio-capture"]
        : "Could not access microphone. Check browser mic permissions.";
    return;
  }

  const mime = pickAudioMime();
  let recorder;
  try {
    recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
  } catch {
    for (const track of stream.getTracks()) track.stop();
    if (Recognition) { fallbackToBrowser(); return; }
    ui.status.textContent = "Voice recording isn't supported in this browser. Please type instead.";
    return;
  }

  const chunks = [];
  let speechDetected = false;
  let lastChunkCount = 0;
  let lastSpoken = "";
  let cancelled = false;
  let sendAfterStop = false;
  let previewInFlight = false;
  let previewController = null;

  const stopMeter = startAudioMeter(stream, (level) => {
    if (level >= 1) speechDetected = true;
    ui.setLevel(level);
  });

  const liveId = setInterval(async () => {
    if (!activeSession || previewInFlight || !speechDetected || chunks.length <= lastChunkCount) return;
    const actualMime = recorder.mimeType || mime || "audio/webm";
    const snapshot = new Blob(chunks, { type: actualMime });
    if (snapshot.size < 1200) return;
    lastChunkCount = chunks.length;
    speechDetected = false;
    previewInFlight = true;
    previewController = new AbortController();
    try {
      const text = await requestTranscription(snapshot, actualMime, previewController.signal);
      if (activeSession && text) {
        lastSpoken = text;
        ui.input.value = joinDraft(baseDraft, text).slice(0, 1000);
        fitRows(ui.input);
      }
    } catch (error) {
      if (error.status === 503 && error.code === "VOICE_NOT_CONFIGURED") serverVoiceAvailable = false;
    } finally {
      previewInFlight = false;
      previewController = null;
    }
  }, LIVE_INTERVAL_MS);

  const cleanup = () => {
    clearInterval(liveId);
    if (previewController) previewController.abort();
    stopMeter();
    for (const track of stream.getTracks()) track.stop();
    activeSession = null;
    ui.setListening(false, "");
  };

  recorder.ondataavailable = (event) => {
    if (event.data && event.data.size > 0) chunks.push(event.data);
  };

  recorder.onstop = async () => {
    const actualMime = recorder.mimeType || mime || "audio/webm";
    cleanup();
    if (cancelled) {
      ui.input.value = baseDraft;
      fitRows(ui.input);
      return;
    }
    const blob = new Blob(chunks, { type: actualMime });
    if (blob.size < 100) {
      ui.status.textContent = "Recording was too short. Tap the mic, speak, then tap Stop or Send.";
      return;
    }
    transcribing = true;
    ui.mic.disabled = true;
    ui.status.textContent = "Finalizing transcription…";
    try {
      const text = await requestTranscription(blob, actualMime);
      const combined = joinDraft(baseDraft, text || lastSpoken).slice(0, 1000);
      if (!combined) {
        ui.status.textContent = "I didn't catch any words. Speak closer to your mic and try again.";
        return;
      }
      ui.input.value = combined;
      fitRows(ui.input);
      if (sendAfterStop) {
        ui.status.textContent = "";
        onText(combined);
      } else {
        ui.status.textContent = "Done — edit if needed, or press Send.";
        ui.input.focus();
        ui.input.setSelectionRange(combined.length, combined.length);
      }
    } catch (error) {
      if (error.status === 503 && error.code === "VOICE_NOT_CONFIGURED") {
        serverVoiceAvailable = false;
        ui.status.textContent = Recognition
          ? "Switched to browser voice. Tap the mic again to speak."
          : "Voice transcription needs OPENAI_API_KEY configured on the server.";
        return;
      }
      const fallback = joinDraft(baseDraft, lastSpoken).slice(0, 1000);
      if (fallback) {
        ui.input.value = fallback;
        fitRows(ui.input);
        ui.status.textContent = "Stopped — review your text or press Send.";
      } else {
        ui.status.textContent = error.message || "Could not transcribe voice. Please try again.";
      }
    } finally {
      transcribing = false;
      ui.mic.disabled = false;
    }
  };

  const stopRecording = (shouldSend) => {
    sendAfterStop = shouldSend;
    if (recorder.state === "recording") recorder.stop();
  };
  activeSession = {
    stop: stopRecording,
    cancel: () => {
      cancelled = true;
      sendAfterStop = false;
      if (recorder.state === "recording") recorder.stop();
      else cleanup();
    },
  };

  ui.setListening(
    true,
    "Listening live… words update & self-correct as you speak. Tap Stop to edit or Send to send.",
    () => stopRecording(false),
  );
  recorder.start(350);
}

function startBrowserSpeech(ui, onText) {
  const baseDraft = ui.input.value.trim();
  const recognizer = new Recognition();
  let finalText = "";
  let latestText = "";
  let problem = "";
  let cancelled = false;
  let sendAfterStop = false;

  recognizer.lang = "hi-IN";
  recognizer.continuous = true;
  recognizer.interimResults = true;
  recognizer.maxAlternatives = 1;

  recognizer.onresult = (event) => {
    let interim = "";
    for (let i = event.resultIndex; i < event.results.length; i++) {
      const chunk = event.results[i][0].transcript;
      if (event.results[i].isFinal) finalText += chunk + " ";
      else interim += chunk;
    }
    latestText = (finalText + interim).trim();
    ui.input.value = joinDraft(baseDraft, latestText).slice(0, 1000);
    fitRows(ui.input);
    ui.setLevel(3);
  };
  recognizer.onerror = (event) => {
    if (cancelled || event.error === "aborted") return;
    problem = PROBLEMS[event.error] || "Voice didn't work this time. Please type instead.";
  };
  recognizer.onend = () => {
    activeSession = null;
    const combined = joinDraft(baseDraft, latestText).slice(0, 1000);
    ui.setListening(false, cancelled ? "" : (combined ? "" : problem));
    if (cancelled) {
      ui.input.value = baseDraft;
      fitRows(ui.input);
      return;
    }
    if (!combined) return;
    ui.input.value = combined;
    fitRows(ui.input);
    if (sendAfterStop) onText(combined);
    else {
      ui.status.textContent = "Done — edit if needed, or press Send.";
      ui.input.focus();
    }
  };

  activeSession = {
    stop: (shouldSend) => { sendAfterStop = shouldSend; recognizer.stop(); },
    cancel: () => {
      cancelled = true;
      sendAfterStop = false;
      try { recognizer.abort(); } catch { recognizer.stop(); }
    },
  };
  ui.setListening(true, "Listening live… tap Stop to edit or Send to send.", () => activeSession?.stop(false));
  try {
    recognizer.start();
  } catch {
    activeSession = null;
    ui.setListening(false, "Voice didn't start. Please type instead.");
  }
}

export function isListening() {
  return Boolean(activeSession);
}

export function finishVoiceAndSend() {
  if (!activeSession) return false;
  activeSession.stop(true);
  return true;
}

export function initVoice({ onText }) {
  const ui = createVoiceUI();
  const speakButton = $("#speak");

  if (HasRecorder || Recognition) {
    ui.mic.hidden = false;
    ui.mic.addEventListener("click", () => {
      if (transcribing) return;
      if (activeSession) { activeSession.stop(false); return; }
      if (HasRecorder && serverVoiceAvailable) {
        startServerRecorder(ui, onText, () => startBrowserSpeech(ui, onText));
      } else if (Recognition) {
        startBrowserSpeech(ui, onText);
      }
    });
    if (ui.cancelButton) ui.cancelButton.addEventListener("click", () => activeSession?.cancel());
  }

  function showSpeak() {
    const label = speakOn ? "Read aloud: on" : "Read aloud: off";
    speakButton.setAttribute("aria-pressed", String(speakOn));
    speakButton.setAttribute("aria-label", label);
    speakButton.title = label;
    const onIcon = $(".speak-on", speakButton);
    const offIcon = $(".speak-off", speakButton);
    if (onIcon) onIcon.hidden = !speakOn;
    if (offIcon) offIcon.hidden = speakOn;
  }
  if ("speechSynthesis" in window) {
    speakButton.hidden = false;
    showSpeak();
    speakButton.addEventListener("click", () => {
      speakOn = !speakOn;
      localStorage.setItem(SPEAK_KEY, speakOn ? "on" : "off");
      if (!speakOn) window.speechSynthesis.cancel();
      showSpeak();
    });
  }
}

export function setVoiceStatus(message) {
  $("#voice-status").textContent = message;
}

export function speak(text) {
  if (!speakOn || !("speechSynthesis" in window) || !text) return;
  window.speechSynthesis.cancel();
  const content = String(text).slice(0, 600);
  const words = new SpeechSynthesisUtterance(content);
  words.lang = /[\u0900-\u097f]/.test(content) ? "hi-IN" : "en-IN";
  window.speechSynthesis.speak(words);
}

export function stopSpeaking() {
  if ("speechSynthesis" in window) window.speechSynthesis.cancel();
  activeSession?.cancel();
}
