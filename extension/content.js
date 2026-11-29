/* Content script injected into gemini.google.com and chatgpt.com tabs. */
(() => {
  if (window.__webchatBridgeContentLoaded) {
    return;
  }
  window.__webchatBridgeContentLoaded = true;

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

  function findVisible(selectors) {
    if (!Array.isArray(selectors)) return null;
    for (const sel of selectors) {
      const matches = querySelectorAllCompat(sel);
      for (const el of matches) {
        if (isVisible(el)) {
          return { el, selector: sel };
        }
      }
    }
    return null;
  }

  async function waitForVisible(selectors, timeoutMs) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const found = findVisible(selectors);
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
        const raw = last.innerText ?? last.textContent ?? "";
        return { count: matches.length, text: raw.trim() };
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

  function insertPrompt(el, text) {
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

    // Rich contenteditable (e.g. Gemini Quill editor or ChatGPT ProseMirror)
    try {
      document.execCommand("selectAll", false, null);
      document.execCommand("delete", false, null);
      const inserted = document.execCommand("insertText", false, text);
      if (inserted && (el.innerText || el.textContent || "").trim().length > 0) {
        if (el.classList) el.classList.remove("ql-blank");
        el.dispatchEvent(new Event("change", { bubbles: true }));
        return;
      }
    } catch {
      // Fallback below
    }

    el.textContent = text;
    if (el.classList) el.classList.remove("ql-blank");
    el.dispatchEvent(new InputEvent("input", { bubbles: true, data: text }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  async function runPrompt(msg) {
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

    insertPrompt(promptHit.el, prompt);
    await sleep(100);

    const sendHit = await waitForVisible(siteConfig.send_button, 5000);
    if (!sendHit) {
      return {
        ok: false,
        bridge_state: "error",
        selector: "send_button",
        error: "Could not find visible/enabled send_button after inserting prompt.",
      };
    }
    sendHit.el.click();

    const deadline = Date.now() + Number(timeoutS || 180) * 1000;
    const stableMs = Math.max(200, Number(stableS || 1.5) * 1000);
    let sawStop = false;
    let sawNewMessage = false;
    let lastText = "";
    let lastChangeAt = Date.now();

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

      if (Date.now() >= deadline) {
        const stopHit = findVisible(siteConfig.stop_button);
        if (stopHit) stopHit.el.click();
        return {
          ok: false,
          bridge_state: "error",
          is_timeout: true,
          error: `Timed out after ${timeoutS}s waiting for webchat reply.`,
        };
      }

      const stopVisible = Boolean(findVisible(siteConfig.stop_button));
      if (stopVisible) sawStop = true;

      const { count, text } = latestAssistantText(
        siteConfig.assistant_message,
        preferredSelector
      );
      if (count > prevCount) sawNewMessage = true;

      const now = Date.now();
      if (text !== lastText) {
        lastText = text;
        lastChangeAt = now;
      }

      const hasNonemptyReply = sawNewMessage && text.length > 0;
      const finishedEmpty = sawStop && !stopVisible;
      if (
        !stopVisible &&
        (hasNonemptyReply || finishedEmpty) &&
        now - lastChangeAt >= stableMs
      ) {
        return {
          ok: true,
          text,
          current_url: window.location.href,
        };
      }

      await sleep(100);
    }
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg || typeof msg !== "object") return false;
    if (msg.type === "ping") {
      sendResponse({ ok: true, url: window.location.href });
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
