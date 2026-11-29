/* Content script injected into gemini.google.com and chatgpt.com tabs. */
(() => {
  const SCRIPT_VERSION = "0.3.1";
  if (window.__webchatBridgeContentVersion === SCRIPT_VERSION) {
    return;
  }
  window.__webchatBridgeContentVersion = SCRIPT_VERSION;

  const activeCancelledJobs = new Set();

  function splitTopLevelSelectors(raw) {
    const parts = [];
    let current = "";
    let depth = 0;
    let quote = null;
    for (let i = 0; i < raw.length; i += 1) {
      const ch = raw[i];
      if (quote) {
        current += ch;
        if (ch === "\\" && i + 1 < raw.length) {
          current += raw[i + 1];
          i += 1;
        } else if (ch === quote) {
          quote = null;
        }
        continue;
      }
      if (ch === "'" || ch === '"') {
        quote = ch;
        current += ch;
      } else if (ch === "(" || ch === "[") {
        depth += 1;
        current += ch;
      } else if (ch === ")" || ch === "]") {
        depth = Math.max(0, depth - 1);
        current += ch;
      } else if (ch === "," && depth === 0) {
        if (current.trim()) parts.push(current.trim());
        current = "";
      } else {
        current += ch;
      }
    }
    if (current.trim()) parts.push(current.trim());
    return parts;
  }

  function extractHasTextFilters(selector) {
    const texts = [];
    let out = "";
    let i = 0;
    while (i < selector.length) {
      if (selector.slice(i).startsWith(":has-text(")) {
        i += ":has-text(".length;
        const quote = selector[i];
        if (quote === "'" || quote === '"') {
          i += 1;
          let buf = "";
          while (i < selector.length) {
            if (selector[i] === "\\" && i + 1 < selector.length) {
              buf += selector[i + 1];
              i += 2;
              continue;
            }
            if (selector[i] === quote) {
              i += 1;
              break;
            }
            buf += selector[i];
            i += 1;
          }
          while (i < selector.length && selector[i] !== ")") {
            i += 1;
          }
          i += 1; // skip ')'
          texts.push(buf);
        } else {
          let buf = "";
          while (i < selector.length && selector[i] !== ")") {
            buf += selector[i];
            i += 1;
          }
          i += 1;
          texts.push(buf.trim());
        }
      } else {
        out += selector[i];
        i += 1;
      }
    }
    return { css: out.trim() || "*", texts };
  }

  function querySelectorAllCompat(rawSelector) {
    const results = [];
    const seen = new Set();
    for (const part of splitTopLevelSelectors(rawSelector)) {
      const { css, texts } = extractHasTextFilters(part);
      let nodes;
      try {
        nodes = document.querySelectorAll(css);
      } catch {
        continue;
      }
      for (const el of nodes) {
        if (seen.has(el)) continue;
        if (texts.length > 0) {
          const content = (el.innerText || el.textContent || "").toLowerCase();
          const allMatch = texts.every((needle) =>
            content.includes(needle.toLowerCase())
          );
          if (!allMatch) continue;
        }
        seen.add(el);
        results.push(el);
      }
    }
    return results;
  }

  function isVisible(el) {
    if (!el || !el.isConnected) return false;
    const style = window.getComputedStyle(el);
    if (
      style.display === "none" ||
      style.visibility === "hidden" ||
      style.opacity === "0"
    ) {
      return false;
    }
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  function isElementEnabled(el) {
    if (!el) return false;
    if (el.disabled) return false;
    const ariaDisabled = (el.getAttribute("aria-disabled") || "").toLowerCase();
    if (ariaDisabled === "true") return false;
    const dataDisabled = (el.getAttribute("data-disabled") || "").toLowerCase();
    if (dataDisabled === "true") return false;
    return true;
  }

  function findVisible(selectors, opts = {}) {
    if (!Array.isArray(selectors)) return null;
    const requireEnabled = Boolean(opts.requireEnabled);
    for (const sel of selectors) {
      const matches = querySelectorAllCompat(sel);
      for (const el of matches) {
        if (isVisible(el) && (!requireEnabled || isElementEnabled(el))) {
          return { el, selector: sel };
        }
      }
    }
    return null;
  }

  async function waitForVisible(selectors, timeoutMs, opts = {}) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const found = findVisible(selectors, opts);
      if (found) return found;
      await sleep(100);
    }
    return null;
  }

  function countMessages(selectors) {
    if (!Array.isArray(selectors)) return { count: 0, selector: null };
    for (const sel of selectors) {
      const matches = querySelectorAllCompat(sel);
      if (matches.length > 0) {
        return { count: matches.length, selector: sel };
      }
    }
    return { count: 0, selector: null };
  }

  function extractCodeBlockFence(blockEl) {
    const codeEl =
      blockEl.querySelector("pre code") ||
      blockEl.querySelector("pre") ||
      blockEl.querySelector("code") ||
      blockEl;
    const rawCode = String(codeEl.textContent || "").replace(/\r\n/g, "\n").replace(/\n+$/, "");
    let lang = "";
    const cls = (codeEl.getAttribute && codeEl.getAttribute("class")) || "";
    const langMatch = cls.match(/\blanguage-([a-z0-9_+-]+)/i);
    if (langMatch) {
      lang = langMatch[1].toLowerCase();
    }
    // Use a fence longer than any consecutive backtick run inside rawCode.
    const runs = rawCode.match(/`+/g) || [];
    const maxRun = runs.reduce((m, s) => Math.max(m, s.length), 0);
    const fence = "`".repeat(Math.max(3, maxRun + 1));
    return `${fence}${lang}\n${rawCode}\n${fence}`;
  }

  function collectFormattedParts(node, out) {
    if (!node) return;
    if (node.nodeType === Node.TEXT_NODE) {
      const val = node.nodeValue || "";
      if (val) out.push(val);
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return;

    const tag = node.tagName.toLowerCase();
    if (
      tag === "button" ||
      tag === "mat-icon" ||
      tag === "svg" ||
      (node.classList &&
        (node.classList.contains("code-block-decoration") ||
          node.classList.contains("buttons"))) ||
      node.getAttribute("aria-hidden") === "true" ||
      node.hasAttribute("hidden")
    ) {
      return;
    }

    if (tag === "code-block" || tag === "pre") {
      out.push(`\n${extractCodeBlockFence(node)}\n`);
      return;
    }

    if (tag === "br") {
      out.push("\n");
      return;
    }

    if (!node.querySelector || !node.querySelector("code-block, pre")) {
      const txt = node.innerText ?? node.textContent ?? "";
      if (txt) {
        const isBlock = /^(p|div|section|article|blockquote|li|h[1-6]|tr)$/.test(tag);
        out.push(isBlock ? `\n${txt}\n` : txt);
      }
      return;
    }

    for (const child of node.childNodes) {
      collectFormattedParts(child, out);
    }
  }

  function extractFormattedMessageText(el) {
    if (!el) return "";
    if (!el.querySelector || !el.querySelector("code-block, pre")) {
      return String(el.innerText ?? el.textContent ?? "").trim();
    }
    const parts = [];
    collectFormattedParts(el, parts);
    return parts
      .join("")
      .replace(/\n{3,}/g, "\n\n")
      .trim();
  }

  function latestAssistantText(selectors, preferredSelector) {
    const ordered = Array.isArray(selectors) ? [...selectors] : [];
    if (preferredSelector && ordered.includes(preferredSelector)) {
      ordered.splice(ordered.indexOf(preferredSelector), 1);
      ordered.unshift(preferredSelector);
    }
    for (const sel of ordered) {
      const matches = querySelectorAllCompat(sel);
      if (matches.length > 0) {
        const last = matches[matches.length - 1];
        return { count: matches.length, text: extractFormattedMessageText(last) };
      }
    }
    return { count: 0, text: "" };
  }

  function detectBlockingState(siteConfig) {
    const checks = [
      ["captcha_indicator", "captcha", "Webchat presented a captcha or human verification challenge."],
      ["logged_out_indicator", "logged_out", "Webchat session is logged out."],
      ["rate_limit_indicator", "rate_limited", "Webchat rate limit reached."],
      ["error_indicator", "error", "Webchat displayed an error banner."],
    ];
    for (const [role, state, prefix] of checks) {
      const hit = findVisible(siteConfig[role]);
      if (hit) {
        return {
          bridge_state: state,
          selector: role,
          error: `${prefix} (matched ${hit.selector})`,
        };
      }
    }
    return null;
  }

  function checkHealth(siteConfig) {
    const blocked = detectBlockingState(siteConfig);
    if (blocked) {
      return {
        bridge_state: blocked.bridge_state,
        current_url: window.location.href,
        error: blocked.error,
      };
    }
    const promptHit = findVisible(siteConfig.prompt_input);
    if (promptHit) {
      return {
        bridge_state: "ready",
        current_url: window.location.href,
        error: null,
      };
    }
    return {
      bridge_state: "error",
      current_url: window.location.href,
      error: "Prompt input is not visible on the active tab.",
    };
  }

  function readEditorText(el) {
    const tag = el.tagName.toLowerCase();
    if (tag === "textarea" || tag === "input") {
      return String(el.value || "");
    }
    return String(el.innerText || el.textContent || "");
  }

  function editorMatchesPrompt(el, expectedText) {
    const exp = String(expectedText || "").replace(/\r\n/g, "\n").trim();
    const act = readEditorText(el)
      .replace(/\r\n/g, "\n")
      .replace(/\u00a0/g, " ")
      .trim();
    if (!exp) return act.length === 0;
    if (act.length < Math.floor(exp.length * 0.9)) return false;
    if (act.length > Math.max(Math.ceil(exp.length * 1.15), exp.length + 128)) return false;
    const expCompact = exp.replace(/\s+/g, " ");
    const actCompact = act.replace(/\s+/g, " ");
    const head = expCompact.slice(0, Math.min(48, expCompact.length));
    const tail = expCompact.slice(-Math.min(48, expCompact.length));
    return actCompact.includes(head) && actCompact.includes(tail);
  }

  function selectAllContents(el) {
    el.focus();
    try {
      const sel = window.getSelection();
      if (sel) {
        const range = document.createRange();
        range.selectNodeContents(el);
        sel.removeAllRanges();
        sel.addRange(range);
      }
    } catch {
      // ignore selection errors
    }
  }

  function collapseSelectionToEnd(el) {
    try {
      const sel = window.getSelection();
      if (sel) {
        const range = document.createRange();
        range.selectNodeContents(el);
        range.collapse(false);
        sel.removeAllRanges();
        sel.addRange(range);
      }
    } catch {
      // ignore
    }
  }

  function clearContentEditable(el) {
    el.focus();
    selectAllContents(el);
    try {
      document.execCommand("delete", false, null);
    } catch {
      // ignore
    }
    el.replaceChildren();
    if (el.classList) el.classList.add("ql-blank");
    try {
      el.dispatchEvent(
        new InputEvent("input", {
          bubbles: true,
          inputType: "deleteContentBackward",
          data: null,
        })
      );
    } catch {
      // ignore
    }
  }

  function populateParagraphsFragment(el, text) {
    // Group by blank-line paragraphs and preserve single newlines with <br> so large prompts stay under ~100 <p> nodes.
    const paragraphs = String(text || "").split(/\r?\n\r?\n/);
    const frag = document.createDocumentFragment();
    for (const para of paragraphs) {
      const p = document.createElement("p");
      const subLines = para.split(/\r?\n/);
      if (subLines.length === 1 && subLines[0].length === 0) {
        p.appendChild(document.createElement("br"));
      } else {
        subLines.forEach((line, idx) => {
          if (idx > 0) p.appendChild(document.createElement("br"));
          if (line.length > 0) {
            p.appendChild(document.createTextNode(line));
          }
        });
      }
      frag.appendChild(p);
    }
    el.replaceChildren(frag);
    if (el.classList) el.classList.remove("ql-blank");
    collapseSelectionToEnd(el);
    try {
      el.dispatchEvent(
        new InputEvent("beforeinput", {
          bubbles: true,
          cancelable: true,
          inputType: "insertFromPaste",
          data: null,
        })
      );
    } catch {
      // ignore if beforeinput unsupported
    }
    el.dispatchEvent(
      new InputEvent("input", {
        bubbles: true,
        inputType: "insertFromPaste",
        data: null,
      })
    );
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.dispatchEvent(new KeyboardEvent("keyup", { bubbles: true, key: "Process" }));
  }

  async function insertPrompt(el, text) {
    el.focus();
    const tag = el.tagName.toLowerCase();
    if (tag === "textarea" || tag === "input") {
      const proto =
        tag === "textarea"
          ? window.HTMLTextAreaElement.prototype
          : window.HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
      if (setter) {
        setter.call(el, text);
      } else {
        el.value = text;
      }
      el.dispatchEvent(new InputEvent("input", { bubbles: true, data: text }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return;
    }

    // Strategy 1: Structured <p>/<br> DocumentFragment + InputEvent (fast O(N) & avoids execCommand freeze/truncation)
    try {
      clearContentEditable(el);
      populateParagraphsFragment(el, text);
      await sleep(80);
      if (editorMatchesPrompt(el, text)) {
        return;
      }
    } catch {
      // Continue to Strategy 2
    }

    // Strategy 2: Synthetic paste event fallback
    try {
      clearContentEditable(el);
      const dt = new DataTransfer();
      dt.setData("text/plain", text);
      const pasteEvt = new ClipboardEvent("paste", {
        bubbles: true,
        cancelable: true,
        clipboardData: dt,
      });
      el.dispatchEvent(pasteEvt);
      await sleep(80);
      if (editorMatchesPrompt(el, text)) {
        if (el.classList) el.classList.remove("ql-blank");
        el.dispatchEvent(new Event("change", { bubbles: true }));
        return;
      }
    } catch {
      // Continue to Strategy 3
    }

    // Strategy 3: execCommand fallback (only for small prompts; large prompts hang Quill)
    if (text.length <= 2000) {
      try {
        clearContentEditable(el);
        const inserted = document.execCommand("insertText", false, text);
        await sleep(60);
        if (inserted && editorMatchesPrompt(el, text)) {
          if (el.classList) el.classList.remove("ql-blank");
          el.dispatchEvent(new Event("change", { bubbles: true }));
          return;
        }
      } catch {
        // Fallback below
      }
    }

    populateParagraphsFragment(el, text);
    await sleep(80);
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  async function runPrompt(msg, onProgress = null) {
    const { job_id: jobId, site_config: siteConfig, prompt, new_chat: newChat, timeout_s: timeoutS, stable_s: stableS } = msg;

    const initialBlock = detectBlockingState(siteConfig);
    if (initialBlock) {
      return { ok: false, ...initialBlock };
    }

    if (newChat) {
      const newBtn = findVisible(siteConfig.new_chat_button);
      if (newBtn) {
        newBtn.el.click();
        const clearDeadline = Date.now() + 3000;
        while (Date.now() < clearDeadline) {
          const { count } = countMessages(siteConfig.assistant_message);
          if (count === 0) break;
          await sleep(50);
        }
        await sleep(250);
      }
    }

    const blockedAfterNav = detectBlockingState(siteConfig);
    if (blockedAfterNav) {
      return { ok: false, ...blockedAfterNav };
    }

    const promptHit = await waitForVisible(siteConfig.prompt_input, 5000);
    if (!promptHit) {
      return {
        ok: false,
        bridge_state: "error",
        selector: "prompt_input",
        error: "Could not find visible prompt_input on the page.",
      };
    }

    const { count: prevCount, selector: preferredSelector } = countMessages(
      siteConfig.assistant_message
    );

    await insertPrompt(promptHit.el, prompt);
    await sleep(150);

    const insertedLen = readEditorText(promptHit.el).trim().length;
    if (prompt.trim().length > 0 && insertedLen === 0) {
      return {
        ok: false,
        bridge_state: "error",
        selector: "prompt_input",
        error: `Prompt insertion left editor empty (expected ${prompt.length} chars).`,
      };
    }

    const sendHit = await waitForVisible(siteConfig.send_button, 5000, {
      requireEnabled: true,
    });
    if (!sendHit) {
      return {
        ok: false,
        bridge_state: "error",
        selector: "send_button",
        error: `Could not find visible/enabled send_button after inserting prompt (${insertedLen}/${prompt.length} chars).`,
      };
    }
    sendHit.el.click();

    const pollStartedAt = Date.now();
    const deadline = pollStartedAt + Number(timeoutS || 180) * 1000;
    const stableMs = Math.max(200, Number(stableS || 1.5) * 1000);
    const emptyGraceMs = 15000;
    let sawStop = false;
    let sawStopGoneSince = null;
    let sawNewMessage = false;
    let retriedSendClick = false;
    let lastText = "";
    let lastChangeAt = pollStartedAt;
    let lastProgressAt = pollStartedAt;

    while (true) {
      if (activeCancelledJobs.has(jobId)) {
        activeCancelledJobs.delete(jobId);
        const stopHit = findVisible(siteConfig.stop_button);
        if (stopHit) stopHit.el.click();
        return {
          ok: false,
          bridge_state: "ready",
          error: "Job cancelled.",
        };
      }

      const blocked = detectBlockingState(siteConfig);
      if (blocked) {
        return { ok: false, ...blocked };
      }

      const now = Date.now();
      if (now >= deadline) {
        const stopHit = findVisible(siteConfig.stop_button);
        if (stopHit) stopHit.el.click();
        return {
          ok: false,
          bridge_state: "error",
          is_timeout: true,
          error: `Timed out after ${timeoutS}s waiting for webchat reply (sawStop=${sawStop}, sawNewMessage=${sawNewMessage}, lastTextLen=${lastText.length}).`,
        };
      }

      const stopVisible = Boolean(
        findVisible(siteConfig.stop_button) ||
          findVisible([
            "model-response [aria-busy='true']",
            "model-response mat-progress-spinner",
            "button.send-button.stop",
          ])
      );
      if (stopVisible) {
        sawStop = true;
        sawStopGoneSince = null;
      } else if (sawStop) {
        if (sawStopGoneSince === null) sawStopGoneSince = now;
      }

      const { count, text } = latestAssistantText(
        siteConfig.assistant_message,
        preferredSelector
      );
      if (count > prevCount) sawNewMessage = true;

      // Safety retry if send click was dropped while prompt stayed in the editor
      if (
        !retriedSendClick &&
        !sawStop &&
        !sawNewMessage &&
        now - pollStartedAt >= 2000 &&
        readEditorText(promptHit.el).trim().length >= Math.min(20, insertedLen)
      ) {
        retriedSendClick = true;
        const retrySend = findVisible(siteConfig.send_button, { requireEnabled: true });
        if (retrySend) {
          retrySend.el.click();
        }
      }

      if (text !== lastText) {
        lastText = text;
        lastChangeAt = now;
      }

      if (onProgress && now - lastProgressAt >= 4000) {
        lastProgressAt = now;
        try {
          onProgress({
            elapsed_ms: now - pollStartedAt,
            saw_stop: sawStop,
            stop_visible: stopVisible,
            saw_new_message: sawNewMessage,
            text_len: text.length,
          });
        } catch {
          // ignore progress errors
        }
      }

      const hasNonemptyReply = sawNewMessage && text.length > 0;
      const requiredQuietMs = sawStop ? stableMs : Math.max(stableMs, 3500);
      if (
        !stopVisible &&
        hasNonemptyReply &&
        now - lastChangeAt >= requiredQuietMs
      ) {
        return {
          ok: true,
          text,
          current_url: window.location.href,
        };
      }

      if (
        !stopVisible &&
        sawStop &&
        !hasNonemptyReply &&
        sawStopGoneSince !== null &&
        now - sawStopGoneSince >= emptyGraceMs
      ) {
        return {
          ok: true,
          text: "",
          current_url: window.location.href,
        };
      }

      await sleep(100);
    }
  }

  if (chrome?.runtime?.onConnect) {
    chrome.runtime.onConnect.addListener((port) => {
      if (window.__webchatBridgeContentVersion !== SCRIPT_VERSION) return;
      if (!port || !port.name || !port.name.startsWith("webchat-prompt:")) return;

      let portDisconnected = false;
      port.onDisconnect.addListener(() => {
        portDisconnected = true;
      });

      port.onMessage.addListener((msg) => {
        if (window.__webchatBridgeContentVersion !== SCRIPT_VERSION) return;
        if (!msg || typeof msg !== "object") return;
        if (msg.type === "cancel_job") {
          if (msg.job_id) activeCancelledJobs.add(msg.job_id);
          return;
        }
        if (msg.type === "run_prompt") {
          const sendSafe = (payload) => {
            if (portDisconnected) return;
            try {
              port.postMessage(payload);
            } catch {
              // port closed
            }
          };
          runPrompt(msg, (progress) => sendSafe({ type: "progress", ...progress }))
            .then((result) => sendSafe({ type: "result", result }))
            .catch((err) =>
              sendSafe({
                type: "result",
                result: {
                  ok: false,
                  bridge_state: "error",
                  error: err?.message || String(err),
                },
              })
            );
        }
      });
    });
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (window.__webchatBridgeContentVersion !== SCRIPT_VERSION) return false;
    if (!msg || typeof msg !== "object") return false;
    if (msg.type === "ping") {
      sendResponse({ ok: true, version: SCRIPT_VERSION, url: window.location.href });
      return false;
    }
    if (msg.type === "check_health") {
      sendResponse(checkHealth(msg.site_config || {}));
      return false;
    }
    if (msg.type === "cancel_job") {
      if (msg.job_id) activeCancelledJobs.add(msg.job_id);
      sendResponse({ ok: true });
      return false;
    }
    if (msg.type === "run_prompt") {
      runPrompt(msg)
        .then((result) => sendResponse(result))
        .catch((err) =>
          sendResponse({
            ok: false,
            bridge_state: "error",
            error: err?.message || String(err),
          })
        );
      return true; // async sendResponse
    }
    return false;
  });
})();
