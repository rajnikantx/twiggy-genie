// Voice: speak an order instead of typing it, and optionally hear Genie's replies.
// Both use the browser's own speech features. Where a browser has none, the
// buttons simply stay hidden and typing works as before.
import { $ } from "./dom.js";

const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
const SPEAK_KEY = "twiggy.speak";
const PROBLEMS = {
  "not-allowed": "Microphone access was blocked. Allow it in your browser to speak your order.",
  "service-not-allowed": "Microphone access was blocked. Allow it in your browser to speak your order.",
  "no-speech": "I didn't hear anything. Tap the microphone and try again.",
  "audio-capture": "No microphone was found.",
  "network": "Voice needs an internet connection. Please type instead.",
};

let recognizer = null;
let listening = false;
let speakOn = localStorage.getItem(SPEAK_KEY) === "on";

export function initVoice({ onText }) {
  const mic = $("#mic");
  const status = $("#voice-status");
  const speakButton = $("#speak");

  function setListening(value, message = "") {
    listening = value;
    mic.setAttribute("aria-pressed", String(value));
    mic.classList.toggle("listening", value);
    mic.setAttribute("aria-label", value ? "Stop listening" : "Speak your order");
    status.textContent = message;
  }

  function start() {
    let heard = false;
    let problem = "";
    recognizer = new Recognition();
    recognizer.lang = "en-IN";
    recognizer.interimResults = true;
    recognizer.maxAlternatives = 1;
    recognizer.onstart = () => setListening(true, "Listening… say what you'd like to eat.");
    recognizer.onresult = (event) => {
      let text = "";
      for (const result of event.results) text += result[0].transcript;
      $("#msg").value = text.trim().slice(0, 1000);
      heard = heard || Boolean(text.trim());
    };
    recognizer.onerror = (event) => {
      problem = PROBLEMS[event.error] || "Voice didn't work this time. Please type instead.";
    };
    recognizer.onend = () => {
      const text = $("#msg").value.trim();
      setListening(false, problem);
      if (heard && text && !problem) onText(text);
    };
    try { recognizer.start(); } catch { setListening(false, "Voice didn't start. Please type instead."); }
  }

  if (Recognition) {
    mic.hidden = false;
    mic.addEventListener("click", () => (listening ? recognizer.stop() : start()));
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
  if (listening && recognizer) recognizer.stop();
}
