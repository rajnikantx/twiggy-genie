// Voice: record speech via the browser microphone and transcribe on the server
// (OpenAI audio transcription — English, Hindi & Hinglish, no extra API key),
// falling back automatically to browser SpeechRecognition if server transcription
// is not configured. Also supports reading Genie's replies aloud.
import { $ } from "./dom.js";

const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
const HasRecorder = Boolean(navigator.mediaDevices?.getUserMedia && window.MediaRecorder);
const SPEAK_KEY = "twiggy.speak";
const DEFAULT_PLACEHOLDER = "Something spicy under ₹300, no peanuts";
const MAX_RECORD_MS = 45000;
const PROBLEMS = {
  "not-allowed": "Microphone access was blocked. Allow microphone permission in your browser.",
  "service-not-allowed": "Microphone access was blocked. Allow microphone permission in your browser.",
  "no-speech": "I didn't hear anything. Tap the microphone and speak clearly.",
  "audio-capture": "No microphone was found on this device.",
  "network": "Browser voice recognition failed. Trying server voice or please type instead.",
};

let recognizer = null;
let recorder = null;
let mediaStream = null;
let audioCtx = null;
let rafId = null;
let listening = false;
let transcribing = false;
let cancelled = false;
let timerId = null;
let maxStopId = null;
let startedAt = 0;
let serverVoiceAvailable = true;
let speakOn = localStorage.getItem(SPEAK_KEY) === "on";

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

export function initVoice({ onText }) {
  const mic = $("#mic");
  const status = $("#voice-status");
  const speakButton = $("#speak");
  const composer = $("#composer");
  const wave = $("#voice-wave");
  const timer = $("#voice-timer");
  const cancelButton = $("#voice-cancel");
  const input = $("#msg");

  function setLevel(level) {
    if (!wave) return;
    for (let i = 0; i <= 4; i++) wave.classList.toggle(`level-${i}`, i === level);
  }

  function stopTimers() {
    clearInterval(timerId);
    clearTimeout(maxStopId);
    timerId = null;
    maxStopId = null;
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
    mic.setAttribute("aria-label", value ? "Stop and send voice input" : "Speak your order");
    mic.title = value ? "Stop and send" : "Voice input (English / Hindi / Hinglish)";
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

  function startMeter(stream) {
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
        setLevel(level);
        rafId = requestAnimationFrame(tick);
      };
      rafId = requestAnimationFrame(tick);
    } catch { /* meter is decorative; recording still works */ }
  }

  async function uploadAudio(blob, mime) {
    transcribing = true;
    mic.disabled = true;
    status.textContent = "Transcribing your voice…";
    try {
      const response = await fetch("/api/voice/transcribe", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": mime || blob.type || "audio/webm" },
        body: blob,
      });
      let body = null;
      try { body = await response.json(); } catch { /* not JSON */ }
      if (!response.ok) {
        if (response.status === 503 && body?.error?.code === "VOICE_NOT_CONFIGURED") {
          serverVoiceAvailable = false;
          status.textContent = Recognition
            ? "Switched to browser voice. Tap the mic again to speak."
            : "Voice transcription needs OPENAI_API_KEY configured on the server.";
          return;
        }
        status.textContent = body?.error?.message || "Could not transcribe voice. Please try again.";
        return;
      }
      const text = String(body?.text || "").trim();
      if (!text) {
        status.textContent = "I didn't catch any words. Speak closer to your mic and try again.";
        return;
      }
      status.textContent = "";
      input.value = text.slice(0, 1000);
      onText(input.value);
    } catch {
      status.textContent = "Could not reach the server to transcribe voice. Please try again.";
    } finally {
      transcribing = false;
      mic.disabled = false;
    }
  }

  async function startRecorder() {
    cancelled = false;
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
      cancelled = false;
      const actualMime = recorder?.mimeType || mime || "audio/webm";
      recorder = null;
      releaseMedia();
      setListening(false, "");
      if (wasCancelled) return;
      const blob = new Blob(chunks, { type: actualMime });
      if (blob.size < 100) {
        status.textContent = "Recording was too short. Tap the mic, speak, then tap Stop.";
        return;
      }
      await uploadAudio(blob, actualMime);
    };

    setListening(true, "Listening (English / Hindi / Hinglish)… tap the red Stop button when done.");
    startTimers(() => { if (recorder && recorder.state === "recording") recorder.stop(); });
    startMeter(mediaStream);
    recorder.start(250);
  }

  function startBrowserSpeech() {
    let finalText = "";
    let latestText = "";
    let problem = "";
    cancelled = false;
    recognizer = new Recognition();
    recognizer.lang = "hi-IN";
    recognizer.continuous = true;
    recognizer.interimResults = true;
    recognizer.maxAlternatives = 1;
    setListening(true, "Listening… speak, then tap the red Stop button to send.");
    startTimers(() => { if (listening && recognizer) recognizer.stop(); });
    recognizer.onresult = (event) => {
      let interim = "";
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const chunk = event.results[i][0].transcript;
        if (event.results[i].isFinal) finalText += chunk + " ";
        else interim += chunk;
      }
      latestText = (finalText + interim).trim().slice(0, 1000);
      input.value = latestText;
      setLevel(3);
    };
    recognizer.onerror = (event) => {
      if (cancelled || event.error === "aborted") return;
      problem = PROBLEMS[event.error] || "Voice didn't work this time. Please type instead.";
    };
    recognizer.onend = () => {
      const text = (latestText || input.value).trim();
      const wasCancelled = cancelled;
      cancelled = false;
      recognizer = null;
      setListening(false, wasCancelled ? "" : (text ? "" : problem));
      if (!wasCancelled && text) onText(text);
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
    input.value = "";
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

  function stopAndSend() {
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
      if (listening) { stopAndSend(); return; }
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
    if (recorder && recorder.state === "recording") {
      try { recorder.stop(); } catch { releaseMedia(); }
    } else if (recognizer) {
      try { recognizer.abort(); } catch { recognizer.stop(); }
    }
  }
}
