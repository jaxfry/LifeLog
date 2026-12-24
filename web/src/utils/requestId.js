// randomUUID is absent on some local network origins. The API accepts opaque
// request IDs, so use the browser's random bytes directly in those contexts.
export function requestId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
}
