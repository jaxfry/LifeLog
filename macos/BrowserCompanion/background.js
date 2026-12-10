const api = globalThis.browser || chrome;
let lastError = "Waiting for the LifeLog app";
async function send(tab, text = "") {
  if (!tab || tab.incognito || !tab.active || !/^https?:\/\//.test(tab.url || "")) return;
  const window = await api.windows.get(tab.windowId);
  if (!window.focused || window.incognito) return;
  const {token, excludedHosts = []} = await api.storage.local.get(["token", "excludedHosts"]);
  if (!token) return;
  const url = new URL(tab.url);
  const excluded = excludedHosts.some(host => url.hostname === host || url.hostname.endsWith(`.${host}`));
  if (excluded) text = "";
  // Fragment values frequently contain auth state; credentials are never retained.
  url.username = ""; url.password = ""; url.hash = "";
  for (const name of [...url.searchParams.keys()]) {
    if (/token|password|secret|auth|code|session/i.test(name)) url.searchParams.delete(name);
  }
  const browser = typeof api.runtime.getBrowserInfo === "function"
    ? (await api.runtime.getBrowserInfo()).name : "Chromium";
  const current = await api.tabs.get(tab.id);
  const currentWindow = await api.windows.get(tab.windowId);
  if (!current.active || current.incognito || current.url !== tab.url || !currentWindow.focused) return;
  try {
    const response = await fetch("http://127.0.0.1:47831/browser", {
      method: "POST", headers: {"Content-Type": "application/json", "Authorization": `Bearer ${token}`},
      body: JSON.stringify({url: excluded ? "https://excluded.invalid/" : url.href, title: excluded ? "Excluded site" : tab.title || "", text, browser, excluded,
        observedAt: Date.now(), incognito: false, audible: !!tab.audible,
        wordCount: text ? text.split(/\s+/).length : 0}), signal: AbortSignal.timeout(4000)
    });
    lastError = response.ok ? "Connected to LifeLog" : `LifeLog returned ${response.status}; check pairing or pause state`;
  } catch { lastError = "LifeLog is not reachable. Open the menu bar app."; }
}
async function active() {
  const [tab] = await api.tabs.query({active: true, lastFocusedWindow: true});
  if (!tab || tab.incognito) return;
  await send(tab);
  api.tabs.sendMessage(tab.id, {type: "sample"}).catch(() => {});
}
api.runtime.onMessage.addListener((message, sender, respond) => {
  if (message.type === "status") { respond({status: lastError}); return false; }
  if (message.type !== "context" || !sender.tab || sender.frameId !== 0) return false;
  // Re-fetch: a delayed DOM response must never be attached to a newly navigated tab.
  api.tabs.get(sender.tab.id).then(tab => {
    if (tab.url === message.url && typeof message.text === "string") return send(tab, message.text.slice(0, 24000));
  }).then(() => respond({accepted: true})).catch(() => respond({accepted: false}));
  return true;
});
api.tabs.onActivated.addListener(() => active().catch(() => {}));
api.tabs.onUpdated.addListener((_id, change, tab) => {
  if (tab.active && (change.url || change.title || "audible" in change)) active().catch(() => {});
});
api.windows.onFocusChanged.addListener(() => active().catch(() => {}));
api.webNavigation.onHistoryStateUpdated.addListener(details => { if (details.frameId === 0) active().catch(() => {}); });
api.webNavigation.onReferenceFragmentUpdated.addListener(details => { if (details.frameId === 0) active().catch(() => {}); });
api.action.onClicked.addListener(() => api.runtime.openOptionsPage());
api.alarms.create("recover", {periodInMinutes: 0.5});
api.alarms.onAlarm.addListener(() => active().catch(() => {}));
