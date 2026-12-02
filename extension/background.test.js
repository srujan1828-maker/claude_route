const test = require("node:test");
const assert = require("node:assert/strict");

function setupChromeMock(overrides = {}) {
  const storageData = {
    backendUrl: "http://127.0.0.1:8000",
    apiKey: "dev-admin-key-change-me",
    targetSite: "gemini",
    singleChat: true,
    ...(overrides.storage || {}),
  };

  let createdTabs = [];
  let messageListeners = [];

  const sentMessages = [];
  class FakeWebSocket {
    constructor(url) {
      this.url = url;
      this.readyState = 1;
      this.listeners = {};
    }
    addEventListener(type, fn) {
      (this.listeners[type] ||= []).push(fn);
    }
    send(data) {
      sentMessages.push(JSON.parse(data));
    }
    close() {}
  }
  FakeWebSocket.OPEN = 1;
  FakeWebSocket.CONNECTING = 0;
  globalThis.WebSocket = FakeWebSocket;

  globalThis.chrome = {
    runtime: {
      getManifest: () => ({ version: "0.3.1" }),
      onInstalled: { addListener: () => {} },
      onStartup: { addListener: () => {} },
      onMessage: { addListener: (fn) => messageListeners.push(fn) },
      lastError: null,
    },
    alarms: {
      create: () => {},
      onAlarm: { addListener: () => {} },
    },
    storage: {
      local: {
        get: async (defaults) => ({ ...defaults, ...storageData }),
        set: async (patch) => Object.assign(storageData, patch),
      },
    },
    tabs: {
      query: overrides.tabsQuery || (async () => []),
      create:
        overrides.tabsCreate ||
        (async ({ url }) => {
          const tab = { id: 99, url, status: "complete", windowId: 1 };
          createdTabs.push(tab);
          return tab;
        }),
      get:
        overrides.tabsGet ||
        (async (id) => ({ id, url: "https://gemini.google.com/app", status: "complete" })),
      update: async (id, patch) => ({ id, ...patch }),
      sendMessage:
        overrides.tabsSendMessage ||
        (async () => ({ ok: true, version: "0.3.1", bridge_state: "ready" })),
    },
    scripting: {
      executeScript: overrides.executeScript || (async () => []),
    },
    windows: {
      update: async () => {},
    },
  };

  delete require.cache[require.resolve("./background.js")];
  const mod = require("./background.js");
  return { mod, storageData, createdTabs, sentMessages };
}

test("isRestrictedUrl detects chrome://, chrome-error://, about:, empty, and allows https://", () => {
  const { mod } = setupChromeMock();
  assert.equal(mod.isRestrictedUrl("chrome://extensions/"), true);
  assert.equal(mod.isRestrictedUrl("chrome-error://chromewebdata/"), true);
  assert.equal(mod.isRestrictedUrl("about:blank"), true);
  assert.equal(mod.isRestrictedUrl(""), true);
  assert.equal(mod.isRestrictedUrl("https://gemini.google.com/app"), false);
  assert.equal(mod.isRestrictedUrl("https://chatgpt.com/"), false);
});

test("resolveUseNewChat honors singleChat override vs backend new_chat", () => {
  const { mod } = setupChromeMock();
  assert.equal(mod.resolveUseNewChat({ singleChat: true }, { new_chat: true }), false);
  assert.equal(mod.resolveUseNewChat({ singleChat: true }, { new_chat: false }), false);
  assert.equal(mod.resolveUseNewChat({ singleChat: false }, { new_chat: true }), true);
  assert.equal(mod.resolveUseNewChat({ singleChat: false }, { new_chat: false }), false);
});

test("findOrOpenTargetTab skips restricted URLs and opens a clean target tab", async () => {
  const { mod, createdTabs } = setupChromeMock({
    tabsQuery: async () => [
      { id: 1, url: "chrome-error://chromewebdata/", active: true },
      { id: 2, url: "chrome://settings/", active: false },
    ],
    tabsCreate: async ({ url }) => ({
      id: 42,
      url,
      status: "complete",
      windowId: 1,
    }),
    tabsGet: async (id) => ({
      id,
      url: "https://gemini.google.com/app",
      status: "complete",
    }),
  });

  const tab = await mod.findOrOpenTargetTab(null, "gemini", false);
  assert.equal(tab.id, 42);
  assert.equal(tab.url, "https://gemini.google.com/app");
  assert.equal(createdTabs.length, 0);
});

test("reportTabHealth includes tab.url and actionable host-permission guidance", async () => {
  const { mod } = setupChromeMock({
    tabsQuery: async () => [
      { id: 7, url: "https://gemini.google.com/app/123", active: true, status: "complete" },
    ],
    tabsSendMessage: async () => {
      throw new Error("Receiving end does not exist.");
    },
    executeScript: async () => {
      throw new Error(
        "Cannot access contents of the page. Extension manifest must request permission to access the respective host."
      );
    },
  });

  const health = await mod.reportTabHealth(null, "gemini");
  assert.equal(health.bridge_state, "error");
  assert.equal(health.current_url, "https://gemini.google.com/app/123");
  assert.match(health.error, /https:\/\/gemini\.google\.com\/app\/123/);
  assert.match(health.error, /chrome:\/\/extensions/);
  assert.equal(mod.runtimeStatus.lastError, health.error);
});

test("switch_site reports formatted error via state_update instead of throwing when tab access fails", async () => {
  const { mod, sentMessages } = setupChromeMock({
    tabsQuery: async () => [
      { id: 8, url: "https://chatgpt.com/", active: true, status: "complete" },
    ],
    tabsSendMessage: async () => {
      throw new Error("Receiving end does not exist.");
    },
    executeScript: async () => {
      throw new Error("Cannot access contents of the page");
    },
  });

  await mod.handleBackendMessage({ type: "switch_site", target_site: "chatgpt" });
  const update = sentMessages.find((m) => m.type === "state_update");
  assert.ok(update);
  assert.equal(update.bridge_state, "error");
  assert.equal(update.current_url, "https://chatgpt.com/");
  assert.match(update.error, /chrome:\/\/extensions/);
});

test("reportTabHealth handles undefined response from content script gracefully", async () => {
  const { mod } = setupChromeMock({
    tabsQuery: async () => [
      { id: 9, url: "https://gemini.google.com/app", active: true, status: "complete" },
    ],
    tabsSendMessage: async (tabId, payload) => {
      if (payload.type === "ping") return { ok: true, version: "0.3.1" };
      return undefined;
    },
  });

  const health = await mod.reportTabHealth(null, "gemini");
  assert.equal(health.bridge_state, "error");
  assert.equal(health.current_url, "https://gemini.google.com/app");
  assert.match(health.error, /did not respond/i);
});
