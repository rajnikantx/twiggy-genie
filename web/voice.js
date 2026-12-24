// Voice: Claude-style real-time dictation with live rolling self-correction.
// Records microphone audio via MediaRecorder, displays real audio-reactive bars,
// and streams cumulative audio snapshots to POST /api/voice/transcribe every ~1.4s
// so words appear live in the input box and self-correct with full sentence context
// (English, Hindi & Hinglish — reusing the server's existing OPENAI_API_KEY).
// Falls back automatically to browser SpeechRecognition if server voice is not set up.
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

let recognizer = null;
let recorder = null;
let mediaStream = null;
let audioCtx = null;
let rafId = null;
let listening = false;
let transcribing = false;
let cancelled = false;
let sendAfterStop = false;
let timerId = null;
let liveId = null;
let maxStopId = null;
let previewController = null;
let previewInFlight = false;
let startedAt = 0;
let serverVoiceAvailable = true;
let speakOn = localStorage.getItem(SPEAK_KEY) === "on";
let sendCallback = () => {};

function formatElapsed(ms) {
  const total = Math.max(0, Math.floor(ms / 1000));
  const mins = Math.floor(total / 60);
  const secs = String(total % 60).padStart(2, "0");
  return `${mins}:${secs}`;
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
  if (!a) return b;
  if (!b) return a;
  return `${a} ${b}`;
}

function releaseMedia() {
  if (rafId) cancelAnimationFrame(rafId);
  rafId = null;
  if (mediaStream) {
    for (const track of mediaStream.getTracks()) track.stop();
    mediaStream = null;
  }
  if (audioCtx) {
    try { audioCtx.close(); } catch { /* ignore */ }
    audioCtx = null;
  }
}

export function isListening() {
  return listening;
}

export function finishVoiceAndSend() {
  if (!listening) return false;
  sendAfterStop = true;
  if (recorder && recorder.state === "recording") {
    recorder.stop();
  } else if (recognizer) {
    recognizer.stop();
  }
  return true;
}

export function initVoice({ onText }) {
  sendCallback = onText;
  const mic = $("#mic");
  const status = $("#voice-status");
  const speakButton = $("#speak");
  const composer = $("#composer");
  const wave = $("#voice-wave");
  const timer = $("#voice-timer");
  const cancelButton = $("#voice-cancel");
  const input = $("#msg");

  let baseDraft = "";

  function setLevel(level) {
    if (!wave) return;
    for (let i = 0; i <= 4; i++) wave.classList.toggle(`level-${i}`, i === level);
  }

  function stopTimers() {
    clearInterval(timerId);
    clearInterval(liveId);
    clearTimeout(maxStopId);
    timerId = null;
    liveId = null;
    maxStopId = null;
    if (previewController) {
      previewController.abort();
      previewController = null;
    }
    previewInFlight = false;
    setLevel(0);
  }

  function startTimers(onMaxReached) {
    stopTimers();
    startedAt = Date.now();
    if (timer) timer.textContent = "0:00";
    timerId = setInterval(() => {
      if (timer) timer.textContent = formatElapsed(Date.now() - startedAt);
    }, 250);
    maxStopId = setTimeout(onMaxReached, MAX_RECORD_MS);
  }

  function setListening(value, message = "") {
    listening = value;
    mic.setAttribute("aria-pressed", String(value));
    mic.classList.toggle("listening", value);
    mic.setAttribute("aria-label", value ? "Stop voice input" : "Speak your order");
    mic.title = value ? "Stop dictation (or press Send to send immediately)" : "Voice input (English / Hindi / Hinglish)";
    const micIcon = $(".mic-icon", mic);
    const stopIcon = $(".mic-stop", mic);
    if (micIcon) micIcon.hidden = value;
    if (stopIcon) stopIcon.hidden = !value;
    if (composer) composer.classList.toggle("listening", value);
    if (wave) wave.hidden = !value;
    if (cancelButton) cancelButton.hidden = !value;
    if (input) input.placeholder = value ? "Listening… speak in English, Hindi or Hinglish" : DEFAULT_PLACEHOLDER;
    status.textContent = message;
    if (!value) stopTimers();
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

  function startMeter(stream, onVoiceEnergy) {
    const AudioContextCtor = window.AudioContext || window.webkitAudioContext;
    if (!AudioContextCtor || !wave) return;
    try {
      audioCtx = new AudioContextCtor();
      const source = audioCtx.createMediaStreamSource(stream);
      const analyser = audioCtx.createAnalyser();
      analyser.fftSize = 256;
      source.connect(analyser);
      const samples = new Uint8Array(analyser.fftSize);
      const tick = () => {
        if (!listening) return;
        analyser.getByteTimeDomainData(samples);
        let sum = 0;
        for (let i = 0; i < samples.length; i++) {
          const v = (samples[i] - 128) / 128;
          sum += v * v;
        }
        const rms = Math.sqrt(sum / samples.length);
        const level = rms > 0.14 ? 4 : rms > 0.08 ? 3 : rms > 0.04 ? 2 : rms > 0.015 ? 1 : 0;
        if (level >= 1 && onVoiceEnergy) onVoiceEnergy();
        setLevel(level);
        rafId = requestAnimationFrame(tick);
      };
      rafId = requestAnimationFrame(tick);
    } catch { /* meter is decorative; recording still works */ }
  }

  async function finalizeAudio(blob, mime, shouldSend, lastSpoken) {
    transcribing = true;
    mic.disabled = true;
    status.textContent = "Finalizing transcription…";
    try {
      const text = await requestTranscription(blob, mime);
      const combined = joinDraft(baseDraft, text || lastSpoken).slice(0, 1000);
      if (!combined) {
        status.textContent = "I didn't catch any words. Speak closer to your mic and try again.";
        return;
      }
      input.value = combined;
      fitRows(input);
      if (shouldSend) {
        status.textContent = "";
        sendCallback(combined);
      } else {
        status.textContent = "Done — edit if needed, or press Send.";
        input.focus();
        input.setSelectionRange(combined.length, combined.length);
      }
    } catch (error) {
      if (error.status === 503 && error.code === "VOICE_NOT_CONFIGURED") {
        serverVoiceAvailable = false;
        status.textContent = Recognition
          ? "Switched to browser voice. Tap the mic again to speak."
          : "Voice transcription needs OPENAI_API_KEY configured on the server.";
        return;
      }
      const fallback = joinDraft(baseDraft, lastSpoken).slice(0, 1000);
      if (fallback) {
        input.value = fallback;
        fitRows(input);
        status.textContent = "Stopped — review your text or press Send.";
      } else {
        status.textContent = error.message || "Could not transcribe voice. Please try again.";
      }
    } finally {
      transcribing = false;
      mic.disabled = false;
    }
  }

  async function startRecorder() {
    cancelled = false;
    sendAfterStop = false;
    baseDraft = input.value.trim();
    try {
      mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (error) {
      const name = error?.name || "";
      if (name === "NotAllowedError" || name === "PermissionDeniedError") {
        status.textContent = PROBLEMS["not-allowed"];
      } else if (name === "NotFoundError" || name === "DevicesNotFoundError") {
        status.textContent = PROBLEMS["audio-capture"];
      } else {
        status.textContent = "Could not access microphone. Check browser mic permissions.";
      }
      return;
    }

    const mime = pickAudioMime();
    const chunks = [];
    let speechDetected = false;
    let lastChunkCount = 0;
    let lastSpoken = "";
    try {
      recorder = mime ? new MediaRecorder(mediaStream, { mimeType: mime }) : new MediaRecorder(mediaStream);
    } catch {
      releaseMedia();
      if (Recognition) { startBrowserSpeech(); return; }
      status.textContent = "Voice recording isn't supported in this browser. Please type instead.";
      return;
    }

    recorder.ondataavailable = (event) => {
      if (event.data && event.data.size > 0) chunks.push(event.data);
    };

    recorder.onstop = async () => {
      const wasCancelled = cancelled;
      const shouldSend = sendAfterStop;
      cancelled = false;
      sendAfterStop = false;
      const actualMime = recorder?.mimeType || mime || "audio/webm";
      recorder = null;
      releaseMedia();
      setListening(false, "");
      if (wasCancelled) {
        input.value = baseDraft;
        fitRows(input);
        return;
      }
      const blob = new Blob(chunks, { type: actualMime });
      if (blob.size < 100) {
        status.textContent = "Recording was too short. Tap the mic, speak, then tap Stop or Send.";
        return;
      }
      await finalizeAudio(blob, actualMime, shouldSend, lastSpoken);
    };

    setListening(true, "Listening live… words update & self-correct as you speak. Tap Stop to edit or Send to send.");
    startTimers(() => { if (recorder && recorder.state === "recording") recorder.stop(); });
    startMeter(mediaStream, () => { speechDetected = true; });
    recorder.start(350);

    // Real-time rolling snapshots: send cumulative audio so earlier words self-correct with context.
    liveId = setInterval(async () => {
      if (!listening || previewInFlight || !speechDetected || chunks.length <= lastChunkCount) return;
      const actualMime = recorder?.mimeType || mime || "audio/webm";
      const snapshot = new Blob(chunks, { type: actualMime });
      if (snapshot.size < 1200) return;
      lastChunkCount = chunks.length;
      speechDetected = false;
      previewInFlight = true;
      previewController = new AbortController();
      try {
        const text = await requestTranscription(snapshot, actualMime, previewController.signal);
        if (listening && text) {
          lastSpoken = text;
          input.value = joinDraft(baseDraft, text).slice(0, 1000);
          fitRows(input);
        }
      } catch (error) {
        if (error.status === 503 && error.code === "VOICE_NOT_CONFIGURED") {
          serverVoiceAvailable = false;
        }
      } finally {
        previewInFlight = false;
        previewController = null;
      }
    }, LIVE_INTERVAL_MS);
  }

  function startBrowserSpeech() {
    let finalText = "";
    let latestText = "";
    let problem = "";
    cancelled = false;
    sendAfterStop = false;
    baseDraft = input.value.trim();
    recognizer = new Recognition();
    recognizer.lang = "hi-IN";
    recognizer.continuous = true;
    recognizer.interimResults = true;
    recognizer.maxAlternatives = 1;
    setListening(true, "Listening live… tap Stop to edit or Send to send.");
    startTimers(() => { if (listening && recognizer) recognizer.stop(); });
    recognizer.onresult = (event) => {
      let interim = "";
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const chunk = event.results[i][0].transcript;
        if (event.results[i].isFinal) finalText += chunk + " ";
        else interim += chunk;
      }
      latestText = (finalText + interim).trim();
      input.value = joinDraft(baseDraft, latestText).slice(0, 1000);
      fitRows(input);
      setLevel(3);
    };
    recognizer.onerror = (event) => {
      if (cancelled || event.error === "aborted") return;
      problem = PROBLEMS[event.error] || "Voice didn't work this time. Please type instead.";
    };
    recognizer.onend = () => {
      const wasCancelled = cancelled;
      const shouldSend = sendAfterStop;
      cancelled = false;
      sendAfterStop = false;
      recognizer = null;
      const combined = joinDraft(baseDraft, latestText).slice(0, 1000);
      setListening(false, wasCancelled ? "" : (combined ? "" : problem));
      if (wasCancelled) {
        input.value = baseDraft;
        fitRows(input);
        return;
      }
      if (!combined) return;
      input.value = combined;
      fitRows(input);
      if (shouldSend) sendCallback(combined);
      else {
        status.textContent = "Done — edit if needed, or press Send.";
        input.focus();
      }
    };
    try {
      recognizer.start();
    } catch {
      recognizer = null;
      setListening(false, "Voice didn't start. Please type instead.");
    }
  }

  function cancel() {
    if (!listening) return;
    cancelled = true;
    sendAfterStop = false;
    if (recorder && recorder.state === "recording") {
      try { recorder.stop(); } catch { releaseMedia(); setListening(false, ""); }
    } else if (recognizer) {
      try { recognizer.abort(); } catch { recognizer.stop(); }
      setListening(false, "");
    } else {
      releaseMedia();
      setListening(false, "");
    }
  }

  function stopForReview() {
    sendAfterStop = false;
    if (recorder && recorder.state === "recording") {
      recorder.stop();
    } else if (recognizer) {
      recognizer.stop();
    }
  }

  if (HasRecorder || Recognition) {
    mic.hidden = false;
    mic.addEventListener("click", () => {
      if (transcribing) return;
      if (listening) { stopForReview(); return; }
      if (HasRecorder && serverVoiceAvailable) startRecorder();
      else if (Recognition) startBrowserSpeech();
    });
    if (cancelButton) cancelButton.addEventListener("click", cancel);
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

// Read a reply aloud, when the user has turned that on.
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
  if (listening) {
    cancelled = true;
    sendAfterStop = false;
    if (recorder && recorder.state === "recording") {
      try { recorder.stop(); } catch { releaseMedia(); }
    } else if (recognizer) {
      try { recognizer.abort(); } catch { recognizer.stop(); }
    }
  }
}
