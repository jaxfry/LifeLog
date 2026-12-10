const api = globalThis.browser || chrome;
api.storage.local.get(["token", "excludedHosts"]).then(value => {
  document.querySelector("#token").value = value.token || "";
  document.querySelector("#excluded").value = (value.excludedHosts || []).join("\n");
});
document.querySelector("#save").addEventListener("click", async () => {
  const token = document.querySelector("#token").value.trim();
  if (token.length < 32) { document.querySelector("#status").textContent = "Paste the full code from LifeLog."; return; }
  const excludedHosts = document.querySelector("#excluded").value.split(/\n/).map(s => s.trim().toLowerCase()).filter(Boolean);
  await api.storage.local.set({token, excludedHosts});
  document.querySelector("#status").textContent = "Saved. Switch to a normal web page, then check the Sources status in LifeLog.";
});
