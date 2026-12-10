// Plays the finish sound on request from background.js (see offscreen.html).
// Independent of Windows notification settings: it is ordinary page audio, so it is heard even
// when OS toasts / "Do not disturb" hide the notification card (2026-12-10, user's PC has
// ToastEnabled=0, so the notification alone was silent).
const SOUNDS = { done: "sounds/done.wav", error: "sounds/error.wav" };

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || msg.target !== "offscreen" || msg.cmd !== "play") return;
  sendResponse({ ok: true });   // ack at once, so background's one-retry never plays it twice
  const audio = new Audio(SOUNDS[msg.sound] || SOUNDS.done);
  audio.volume = 1.0;
  audio.play().catch((e) => console.warn("[EthicalQuoc] sound failed:", e));
});
