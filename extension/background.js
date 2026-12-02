/* Manifest V3 service worker connecting Chrome tabs to WebChat Bridge backend. */

const DEFAULTS = {
  backendUrl: "http://127.0.0.1:8000",
  apiKey: "dev-admin-key-change-me",
  targetSite: "gemini",
  singleChat: true,
};

const EXT_VERSION = chrome.runtime.getManifest().version || "0.2.0";

const SITE_URLS = {
  gemini: "https://gemini.google.com/app",
  chatgpt: "https://chatgpt.com/",
};

let ws = null;
let reconnectTimer = null;
let heartbeatTimer = null;
let reconnectAttempt = 0;
let activeSiteConfig = null;
const activeJobPorts = new Map();
let runtimeStatus = {
  connected: false,
  bridgeState: "starting",
  lastError: "Not connected yet",
  currentUrl: "",
  targetSite: DEFAULTS.targetSite,
};

async function getConfig() {
  const stored = await chrome.storage.local.get(DEFAULTS);
  return {
    backendUrl: String(stored.backendUrl || DEFAULTS.backendUrl).replace(/\/+$/, ""),
    apiKey: String(stored.apiKey || DEFAULTS.apiKey).trim(),
    targetSite: String(stored.targetSite || DEFAULTS.targetSite),
    singleChat: stored.singleChat !== undefined ? Boolean(stored.singleChat) : DEFAULTS.singleChat,
  };
}

function toWsUrl(backendUrl, apiKey) {
  const url = new URL(backendUrl);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  url.pathname = "/extension/ws";
  url.searchParams.set("token", apiKey);
  return url.toString();
}

function sendWs(payload) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(payload));
  }
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitForTabComplete(tabId, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const tab = await chrome.tabs.get(tabId);
      if (tab.status === "complete") return tab;
    } catch {
      break;
    }
    await sleep(200);
  }
  return chrome.tabs.get(tabId);
}

function isRestrictedUrl(url) {
  if (!url || typeof url !== "string") return true;
  const trimmed = url.trim();
  if (!trimmed) return true;
  return /^(chrome|chrome-error|chrome-extension|edge|about|devtools|view-source|file):/i.test(
    trimmed
  );
}

/**
 * The popup exposes a `singleChat` ("Reuse one chat") toggle that defaults to true
 * so prompts stay in the user's open conversation even when backend `conversation_mode`
 * is `"new_chat"`. Uncheck `singleChat` in the popup to honor `msg.new_chat`.
 */
function resolveUseNewChat(extCfg, msg) {
  if (extCfg && extCfg.singleChat) {
    return false;
  }
  return Boolean(msg && msg.new_chat);
}

function formatTabAccessError(err, tabUrl, siteConfig, targetSite) {
  const rawMsg = err?.message || String(err);
  const effectiveUrl =
    tabUrl || (siteConfig && siteConfig.url) || SITE_URLS[targetSite] || "";
  if (
    /cannot access contents of the page|manifest must request permission|cannot access a chrome/i.test(
      rawMsg
    )
  ) {
    return (
      `${rawMsg} (tab=${effectiveUrl || "unknown"}). ` +
      "Open chrome://extensions -> WebChat Bridge Connector -> Details -> Site access -> Allow on all sites, " +
      "and make sure the target AI tab is on an https:// page (not chrome:// or chrome-error://)."
    );
  }
  return effectiveUrl ? `${rawMsg} (tab=${effectiveUrl})` : rawMsg;
}

async function ensureContentScript(tabId) {
  try {
    const res = await chrome.tabs.sendMessage(tabId, { type: "ping" });
    if (res && res.version === EXT_VERSION) {
      return;
    }
  } catch {
    // Inject below when not loaded yet
  }
  await chrome.scripting.executeScript({
    target: { tabId },
    files: ["content.js"],
  });
  await sleep(100);
}

async function findOrOpenTargetTab(siteConfig, targetSite, activate = false) {
  const targetUrl =
    (siteConfig && siteConfig.url) ||
    SITE_URLS[targetSite] ||
    SITE_URLS.gemini;
  const origin = new URL(targetUrl).origin;
  const allTabs = await chrome.tabs.query({ url: `${origin}/*` });
  const tabs = (allTabs || []).filter(
    (t) => !isRestrictedUrl(t?.url || t?.pendingUrl)
  );

  let tab =
    tabs.find((t) => t.active) ||
    tabs.find(
      (t) =>
        typeof t.url === "string" &&
        t.url.startsWith(targetUrl.replace(/\/$/, ""))
    ) ||
    tabs[0];

  if (!tab) {
    tab = await chrome.tabs.create({ url: targetUrl, active: true });
    tab = await waitForTabComplete(tab.id, 15000);
  } else if (activate) {
    await chrome.tabs.update(tab.id, { active: true });
  }

  const tabUrl = tab?.url || tab?.pendingUrl || "";
  if (isRestrictedUrl(tabUrl)) {
    const restrictedErr = new Error(
      `Target tab has restricted URL (${tabUrl || "empty"}) instead of ${targetUrl}.`
    );
    restrictedErr.tabUrl = tabUrl;
    throw restrictedErr;
  }

  try {
    await ensureContentScript(tab.id);
  } catch (err) {
    if (err && typeof err === "object") {
      err.tabUrl = tabUrl;
    }
    throw err;
  }
  return tab;
}

async function reportTabHealth(siteConfig, targetSite, activate = false) {
  let tab = null;
  try {
    tab = await findOrOpenTargetTab(siteConfig, targetSite, activate);
    const res = await chrome.tabs.sendMessage(tab.id, {
      type: "check_health",
      site_config: siteConfig,
    });
    if (!res || typeof res !== "object") {
      throw new Error("Content script did not respond to health check.");
    }
    runtimeStatus.bridgeState = res.bridge_state || "error";
    runtimeStatus.lastError = res.error || null;
    runtimeStatus.currentUrl = res.current_url || tab.url || "";
    runtimeStatus.targetSite = targetSite || runtimeStatus.targetSite;
    return res;
  } catch (err) {
    const tabUrl = tab?.url || err?.tabUrl || "";
    const msg = formatTabAccessError(err, tabUrl, siteConfig, targetSite);
    runtimeStatus.bridgeState = "error";
    runtimeStatus.lastError = msg;
    if (tabUrl) {
      runtimeStatus.currentUrl = tabUrl;
    }
    runtimeStatus.targetSite = targetSite || runtimeStatus.targetSite;
    return { bridge_state: "error", current_url: tabUrl, error: msg };
  }
}

async function handleBackendMessage(msg) {
  if (!msg || typeof msg !== "object") return;

  if (msg.type === "welcome") {
    activeSiteConfig = msg.site_config || activeSiteConfig;
    const cfg = await getConfig();
    const targetSite = msg.target_site || cfg.targetSite;
    runtimeStatus.targetSite = targetSite;
    runtimeStatus.singleChat = cfg.singleChat;
    await chrome.storage.local.set({ targetSite });
    const health = await reportTabHealth(activeSiteConfig, targetSite);
    sendWs({
      type: "hello",
      ext_version: EXT_VERSION,
      single_chat: cfg.singleChat,
      ...health,
    });
    return;
  }

  if (msg.type === "switch_site") {
    activeSiteConfig = msg.site_config || activeSiteConfig;
    const targetSite = msg.target_site || "gemini";
    runtimeStatus.targetSite = targetSite;
    await chrome.storage.local.set({ targetSite });
    const health = await reportTabHealth(activeSiteConfig, targetSite, true);
    sendWs({ type: "state_update", ...health });
    return;
  }

  if (msg.type === "check_health") {
    activeSiteConfig = msg.site_config || activeSiteConfig;
    const health = await reportTabHealth(activeSiteConfig, msg.target_site);
    sendWs({
      type: "health_result",
      request_id: msg.request_id,
      ext_version: EXT_VERSION,
      ...health,
    });
    return;
  }

  if (msg.type === "reload_tab") {
    activeSiteConfig = msg.site_config || activeSiteConfig;
    try {
      const tab = await findOrOpenTargetTab(activeSiteConfig, msg.target_site, false);
      await chrome.tabs.reload(tab.id);
      await waitForTabComplete(tab.id, 15000);
      await ensureContentScript(tab.id);
      sendWs({ type: "reload_result", request_id: msg.request_id, ok: true });
    } catch (err) {
      sendWs({
        type: "reload_result",
        request_id: msg.request_id,
        ok: false,
        error: err?.message || String(err),
      });
    }
    return;
  }

  if (msg.type === "screenshot") {
    activeSiteConfig = msg.site_config || activeSiteConfig;
    try {
      const tab = await findOrOpenTargetTab(activeSiteConfig, msg.target_site, true);
      await chrome.windows.update(tab.windowId, { focused: true }).catch(() => {});
      await sleep(100);
      const dataUrl = await chrome.tabs.captureVisibleTab(tab.windowId, {
        format: "png",
      });
      sendWs({
        type: "screenshot_result",
        request_id: msg.request_id,
        png_base64: dataUrl,
      });
    } catch (err) {
      sendWs({
        type: "screenshot_result",
        request_id: msg.request_id,
        error: err?.message || String(err),
      });
    }
    return;
  }

  if (msg.type === "cancel_job") {
    const port = msg.job_id ? activeJobPorts.get(msg.job_id) : null;
    if (port) {
      try {
        port.postMessage({ type: "cancel_job", job_id: msg.job_id });
      } catch {
        // ignore if port disconnected
      }
    }
    try {
      const cfg = await getConfig();
      const tab = await findOrOpenTargetTab(activeSiteConfig, cfg.targetSite, false);
      await chrome.tabs.sendMessage(tab.id, {
        type: "cancel_job",
        job_id: msg.job_id,
      });
    } catch {
      // ignore if tab gone
    }
    return;
  }

  if (msg.type === "run_prompt") {
    activeSiteConfig = msg.site_config || activeSiteConfig;
    try {
      const extCfg = await getConfig();
      const useNewChat = resolveUseNewChat(extCfg, msg);
      runtimeStatus.singleChat = extCfg.singleChat;
      // Activate tab inside Chrome window (without focusing OS window) so Chrome doesn't throttle background timers.
      const tab = await findOrOpenTargetTab(activeSiteConfig, msg.target_site, true);
      const result = await new Promise((resolve, reject) => {
        let settled = false;
        const port = chrome.tabs.connect(tab.id, {
          name: `webchat-prompt:${msg.job_id}`,
        });
        activeJobPorts.set(msg.job_id, port);

        const cleanup = () => {
          activeJobPorts.delete(msg.job_id);
          try {
            port.disconnect();
          } catch {
            // ignore
          }
        };

        port.onMessage.addListener((reply) => {
          if (!reply || typeof reply !== "object") return;
          if (reply.type === "progress") {
            sendWs({
              type: "prompt_progress",
              job_id: msg.job_id,
              elapsed_ms: reply.elapsed_ms,
              saw_stop: Boolean(reply.saw_stop),
              stop_visible: Boolean(reply.stop_visible),
              saw_new_message: Boolean(reply.saw_new_message),
              text_len: Number(reply.text_len || 0),
            });
            return;
          }
          if (reply.type === "result" && !settled) {
            settled = true;
            cleanup();
            resolve(reply.result);
          }
        });

        port.onDisconnect.addListener(() => {
          if (!settled) {
            settled = true;
            activeJobPorts.delete(msg.job_id);
            const lastErr = chrome.runtime.lastError?.message;
            reject(new Error(lastErr || "Target webchat tab disconnected mid-prompt."));
          }
        });

        port.postMessage({
          type: "run_prompt",
          job_id: msg.job_id,
          site_config: activeSiteConfig,
          prompt: msg.prompt,
          new_chat: useNewChat,
          timeout_s: msg.timeout_s,
          stable_s: msg.stable_s,
        });
      });

      if (result && result.ok) {
        runtimeStatus.bridgeState = "ready";
        runtimeStatus.lastError = null;
        runtimeStatus.currentUrl = result.current_url || tab.url || "";
        sendWs({
          type: "prompt_result",
          job_id: msg.job_id,
          text: result.text || "",
          current_url: runtimeStatus.currentUrl,
        });
      } else {
        const state = result?.bridge_state || "error";
        const errText = result?.error || "Prompt failed in browser tab.";
        if (!result?.is_timeout) {
          runtimeStatus.bridgeState = state;
          runtimeStatus.lastError = errText;
        }
        sendWs({
          type: "prompt_error",
          job_id: msg.job_id,
          bridge_state: state,
          error: errText,
          selector: result?.selector || null,
          is_timeout: Boolean(result?.is_timeout),
        });
      }
    } catch (err) {
      const errText = formatTabAccessError(
        err,
        err?.tabUrl || "",
        activeSiteConfig,
        msg.target_site
      );
      runtimeStatus.bridgeState = "error";
      runtimeStatus.lastError = errText;
      sendWs({
        type: "prompt_error",
        job_id: msg.job_id,
        bridge_state: "error",
        error: errText,
      });
    }
  }
}

function scheduleReconnect() {
  if (reconnectTimer) return;
  const delayMs = Math.min(15000, 1000 * 2 ** Math.min(reconnectAttempt, 4));
  reconnectAttempt += 1;
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    void connectWebSocket();
  }, delayMs);
}

async function connectWebSocket(forceReconnect = false) {
  if (forceReconnect && ws) {
    try {
      ws.close(1000, "Manual reconnect");
    } catch {
      // ignore
    }
    ws = null;
  }
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    return;
  }

  const cfg = await getConfig();
  runtimeStatus.targetSite = cfg.targetSite;
  let wsUrl;
  try {
    wsUrl = toWsUrl(cfg.backendUrl, cfg.apiKey);
  } catch (err) {
    runtimeStatus.connected = false;
    runtimeStatus.lastError = `Invalid backend URL: ${err.message}`;
    return;
  }

  try {
    const socket = new WebSocket(wsUrl);
    ws = socket;

    socket.addEventListener("open", () => {
      if (ws !== socket) return;
      reconnectAttempt = 0;
      runtimeStatus.connected = true;
      runtimeStatus.lastError = null;
      if (heartbeatTimer) clearInterval(heartbeatTimer);
      heartbeatTimer = setInterval(() => {
        if (ws && ws.readyState === WebSocket.OPEN) {
          sendWs({
            type: "heartbeat",
            ext_version: EXT_VERSION,
            bridge_state: runtimeStatus.bridgeState,
            current_url: runtimeStatus.currentUrl,
            error: runtimeStatus.lastError,
          });
        }
      }, 15000);
    });

    socket.addEventListener("message", (event) => {
      try {
        const payload = JSON.parse(String(event.data));
        void handleBackendMessage(payload);
      } catch {
        // ignore malformed frames
      }
    });

    socket.addEventListener("close", (ev) => {
      if (ws === socket) {
        ws = null;
      }
      if (heartbeatTimer) {
        clearInterval(heartbeatTimer);
        heartbeatTimer = null;
      }
      runtimeStatus.connected = false;
      runtimeStatus.lastError = ev.reason || `WebSocket closed (${ev.code})`;
      if (ev.code !== 4401 && ev.code !== 4409) {
        scheduleReconnect();
      }
    });

    socket.addEventListener("error", () => {
      runtimeStatus.connected = false;
      runtimeStatus.lastError = "Cannot reach WebChat Bridge backend";
    });
  } catch (err) {
    runtimeStatus.connected = false;
    runtimeStatus.lastError = err?.message || String(err);
    scheduleReconnect();
  }
}

chrome.alarms.create("webchat-bridge-keepalive", { periodInMinutes: 0.4 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "webchat-bridge-keepalive") {
    void connectWebSocket(false);
  }
});

chrome.runtime.onInstalled.addListener(() => {
  void connectWebSocket(false);
});

chrome.runtime.onStartup.addListener(() => {
  void connectWebSocket(false);
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg || typeof msg !== "object") return false;
  if (msg.type === "popup_get_state") {
    getConfig().then((cfg) => {
      runtimeStatus.singleChat = cfg.singleChat;
      sendResponse({ config: cfg, status: { ...runtimeStatus, extVersion: EXT_VERSION } });
    });
    return true;
  }
  if (msg.type === "popup_save_and_connect") {
    const singleChat = Boolean(msg.singleChat);
    runtimeStatus.singleChat = singleChat;
    chrome.storage.local
      .set({
        backendUrl: msg.backendUrl,
        apiKey: msg.apiKey,
        targetSite: msg.targetSite,
        singleChat,
      })
      .then(() => connectWebSocket(true))
      .then(() => sendResponse({ ok: true, status: { ...runtimeStatus, extVersion: EXT_VERSION } }));
    return true;
  }
  if (msg.type === "popup_open_tab") {
    getConfig()
      .then((cfg) =>
        findOrOpenTargetTab(activeSiteConfig, msg.targetSite || cfg.targetSite, true)
      )
      .then((tab) => sendResponse({ ok: true, url: tab.url }))
      .catch((err) => {
        const errText = formatTabAccessError(
          err,
          err?.tabUrl || "",
          activeSiteConfig,
          msg.targetSite
        );
        runtimeStatus.bridgeState = "error";
        runtimeStatus.lastError = errText;
        sendResponse({
          ok: false,
          error: errText,
          status: { ...runtimeStatus, extVersion: EXT_VERSION },
        });
      });
    return true;
  }
  if (msg.type === "popup_check_health") {
    getConfig()
      .then((cfg) => reportTabHealth(activeSiteConfig, msg.targetSite || cfg.targetSite))
      .then((health) => {
        sendWs({ type: "state_update", ...health });
        sendResponse({ ok: true, status: runtimeStatus });
      });
    return true;
  }
  return false;
});

void connectWebSocket(false);

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    DEFAULTS,
    isRestrictedUrl,
    resolveUseNewChat,
    formatTabAccessError,
    findOrOpenTargetTab,
    reportTabHealth,
    handleBackendMessage,
    getConfig,
    runtimeStatus,
  };
}
