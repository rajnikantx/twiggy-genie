// Voice: speak an order instead of typing it, and optionally hear Genie's replies.
// Both use the browser's own speech features. Where a browser has none, the
// buttons simply stay hidden and typing works as before.
import { $ } from "./dom.js";

const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
const SPEAK_KEY = "twiggy.speak";
const DEFAULT_PLACEHOLDER = "Something spicy under ₹300, no peanuts";
const PROBLEMS = {
  "not-allowed": "Microphone access was blocked. Allow it in your browser to speak your order.",
  "service-not-allowed": "Microphone access was blocked. Allow it in your browser to speak your order.",
  "no-speech": "I didn't hear anything. Tap the microphone and try again.",
  "audio-capture": "No microphone was found.",
  "network": "Voice needs an internet connection. Please type instead.",
};

let recognizer = null;
let listening = false;
let cancelled = false;
let timerId = null;
let speakPulseId = null;
let startedAt = 0;
let speakOn = localStorage.getItem(SPEAK_KEY) === "on";

function formatElapsed(ms) {
  const total = Math.max(0, Math.floor(ms / 1000));
  const mins = Math.floor(total / 60);
  const secs = String(total % 60).padStart(2, "0");
  return `${mins}:${secs}`;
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

  function stopTimer() {
    clearInterval(timerId);
    clearTimeout(speakPulseId);
    timerId = null;
    speakPulseId = null;
    if (wave) wave.classList.remove("speaking");
  }

  function startTimer() {
    stopTimer();
    startedAt = Date.now();
    if (timer) timer.textContent = "0:00";
    timerId = setInterval(() => {
      if (timer) timer.textContent = formatElapsed(Date.now() - startedAt);
    }, 500);
  }

  function pulseActivity() {
    if (!wave) return;
    wave.classList.add("speaking");
    clearTimeout(speakPulseId);
    speakPulseId = setTimeout(() => wave.classList.remove("speaking"), 700);
  }

  function setListening(value, message = "") {
    listening = value;
    mic.setAttribute("aria-pressed", String(value));
    mic.classList.toggle("listening", value);
    mic.setAttribute("aria-label", value ? "Stop and send voice input" : "Speak your order");
    mic.title = value ? "Stop and send" : "Voice input";
    const micIcon = $(".mic-icon", mic);
    const stopIcon = $(".mic-stop", mic);
    if (micIcon) micIcon.hidden = value;
    if (stopIcon) stopIcon.hidden = !value;
    if (composer) composer.classList.toggle("listening", value);
    if (wave) wave.hidden = !value;
    if (cancelButton) cancelButton.hidden = !value;
    if (input) input.placeholder = value ? "Listening… speak your order" : DEFAULT_PLACEHOLDER;
    status.textContent = message;
    if (value) startTimer();
    else stopTimer();
  }

  function cancel() {
    if (!listening || !recognizer) return;
    cancelled = true;
    input.value = "";
    try { recognizer.abort(); } catch { recognizer.stop(); }
    setListening(false, "");
  }

  function start() {
    let heard = false;
    let problem = "";
    cancelled = false;
    setListening(true, "Listening… speak your order, or tap stop when done.");
    recognizer = new Recognition();
    recognizer.lang = "en-IN";
    recognizer.interimResults = true;
    recognizer.maxAlternatives = 1;
    recognizer.onstart = () => setListening(true, "Listening… speak your order, or tap stop when done.");
    recognizer.onresult = (event) => {
      let text = "";
      for (const result of event.results) text += result[0].transcript;
      input.value = text.trim().slice(0, 1000);
      heard = heard || Boolean(text.trim());
      pulseActivity();
    };
    recognizer.onerror = (event) => {
      if (cancelled || event.error === "aborted") return;
      problem = PROBLEMS[event.error] || "Voice didn't work this time. Please type instead.";
    };
    recognizer.onend = () => {
      const text = input.value.trim();
      const wasCancelled = cancelled;
      cancelled = false;
      setListening(false, wasCancelled ? "" : problem);
      if (!wasCancelled && heard && text && !problem) onText(text);
    };
    try { recognizer.start(); } catch { setListening(false, "Voice didn't start. Please type instead."); }
  }

  if (Recognition) {
    mic.hidden = false;
    mic.addEventListener("click", () => (listening ? recognizer.stop() : start()));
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
  const words = new SpeechSynthesisUtterance(String(text).slice(0, 600));
  words.lang = "en-IN";
  window.speechSynthesis.speak(words);
}

export function stopSpeaking() {
  if ("speechSynthesis" in window) window.speechSynthesis.cancel();
  if (listening && recognizer) {
    cancelled = true;
    try { recognizer.abort(); } catch { recognizer.stop(); }
  }
}
