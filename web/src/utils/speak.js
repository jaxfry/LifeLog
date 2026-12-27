// Read text aloud, for the large-type front door and its receipts.
export function speak(text) {
  if (typeof window !== 'undefined' && window.speechSynthesis) {
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(new window.SpeechSynthesisUtterance(text));
    return true;
  }
  return false;
}
