/* Runs only in the top document. Never reads input values, editable drafts,
   password fields, or offscreen text. The worker independently verifies focus. */
(() => {
  let timer;
  let lastSent = 0;
  function collect() {
    if (document.visibilityState !== "visible" || !document.hasFocus()) return;
    lastSent = Date.now();
    const root = document.querySelector("main, article, [role=main]") || document.body;
    if (!root) return;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const text = [];
    let length = 0;
    let visited = 0;
    const started = performance.now();
    while (walker.nextNode() && length < 24000 && visited++ < 4000 && performance.now() - started < 30) {
      const node = walker.currentNode;
      const parent = node.parentElement;
      if (!parent || parent.closest("input, textarea, select, script, style, nav, [contenteditable]:not([contenteditable=false]), [aria-hidden=true]")) continue;
      const value = node.textContent.replace(/\s+/g, " ").trim();
      if (!value) continue;
      const rect = parent.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0 || rect.bottom < 0 || rect.top > innerHeight || rect.right < 0 || rect.left > innerWidth) continue;
      const style = getComputedStyle(parent);
      if (style.visibility === "hidden" || style.display === "none") continue;
      text.push(value.slice(0, 24000 - length)); length += value.length;
    }
    chrome.runtime.sendMessage({type: "context", text: text.join("\n").slice(0, 24000), url: location.href}).catch(() => {});
  }
  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(collect, Math.max(500, 2000 - (Date.now() - lastSent)));
  }
  new MutationObserver(schedule).observe(document.documentElement, {subtree: true, childList: true, characterData: true});
  for (const event of ["scroll", "focus", "pageshow", "visibilitychange", "popstate"]) addEventListener(event, schedule, {passive: true});
  chrome.runtime.onMessage.addListener(message => { if (message.type === "sample") schedule(); });
  // A low-frequency heartbeat recovers a restarted native client without uploads
  // of unchanged content: the native client deduplicates content separately.
  setInterval(schedule, 10000);
  schedule();
})();
