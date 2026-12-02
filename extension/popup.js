const connPill = document.getElementById("connPill");
const backendUrlEl = document.getElementById("backendUrl");
const apiKeyEl = document.getElementById("apiKey");
const targetSiteEl = document.getElementById("targetSite");
const singleChatEl = document.getElementById("singleChat");
const statusMetaEl = document.getElementById("statusMeta");
const saveBtn = document.getElementById("saveBtn");
const openTabBtn = document.getElementById("openTabBtn");
const checkBtn = document.getElementById("checkBtn");

function renderState(status) {
  if (!status) return;
  if (status.connected) {
    connPill.textContent = `Connected (${status.bridgeState || "ready"})`;
    connPill.className = "pill ok";
  } else {
    connPill.textContent = "Disconnected";
    connPill.className = "pill err";
  }
  const lines = [
    `Extension: v${status.extVersion || "?"} | Site: ${status.targetSite || "-"}`,
    `Tab state: ${status.bridgeState || "unknown"}`,
    `Chat mode: ${status.singleChat !== false ? "Reuse one chat (overrides new_chat)" : "Follow backend conversation_mode"}`,
  ];
  if (status.currentUrl) lines.push(`URL: ${status.currentUrl}`);
  if (status.lastError) lines.push(`Note: ${status.lastError}`);
  statusMetaEl.textContent = lines.join("\n");
  statusMetaEl.style.whiteSpace = "pre-line";
}

function refresh() {
  chrome.runtime.sendMessage({ type: "popup_get_state" }, (res) => {
    if (!res) return;
    backendUrlEl.value = res.config.backendUrl || "";
    apiKeyEl.value = res.config.apiKey || "";
    targetSiteEl.value = res.config.targetSite || "gemini";
    singleChatEl.checked = res.config.singleChat !== false;
    renderState(res.status);
  });
}

saveBtn.addEventListener("click", () => {
  chrome.runtime.sendMessage(
    {
      type: "popup_save_and_connect",
      backendUrl: backendUrlEl.value.trim(),
      apiKey: apiKeyEl.value.trim(),
      targetSite: targetSiteEl.value,
      singleChat: Boolean(singleChatEl.checked),
    },
    (res) => {
      if (res?.status) renderState(res.status);
      setTimeout(refresh, 600);
    }
  );
});

openTabBtn.addEventListener("click", () => {
  chrome.runtime.sendMessage(
    {
      type: "popup_open_tab",
      targetSite: targetSiteEl.value,
    },
    (res) => {
      if (res?.status) {
        renderState(res.status);
      } else if (res && res.ok === false && res.error) {
        statusMetaEl.textContent = `Note: ${res.error}`;
      }
      setTimeout(refresh, 800);
    }
  );
});

checkBtn.addEventListener("click", () => {
  chrome.runtime.sendMessage(
    {
      type: "popup_check_health",
      targetSite: targetSiteEl.value,
    },
    (res) => {
      if (res?.status) renderState(res.status);
    }
  );
});

refresh();
