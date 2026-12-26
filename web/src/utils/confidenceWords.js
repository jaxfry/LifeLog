// Confidence is shown in words, never as a percentage: a number implies
// precision the reading does not have (REAUDIT-c3 item 26). The numeric
// value stays in the data; only the surface changes.
export function confidenceWords(value) {
  if (value == null || Number.isNaN(Number(value))) return null;
  const confidence = Number(value);
  if (confidence >= 0.85) return "I'm fairly sure about this reading";
  if (confidence >= 0.6) return 'I think this is right, but it is worth a check';
  return "I'm not sure about this reading";
}

// Short inline form for "· fairly sure" next to a reading. Same bands,
// same rule: words, never a percentage.
export function confidenceWord(value) {
  if (value == null || Number.isNaN(Number(value))) return null;
  const confidence = Number(value);
  if (confidence >= 0.85) return 'fairly sure';
  if (confidence >= 0.6) return 'worth a check';
  return 'not sure';
}
