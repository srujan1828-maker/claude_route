import http from "http";
import { expect, test } from "@playwright/test";

const SECRET_ADMIN_KEY = "super-secret-admin-key-must-never-leak";
const DASHBOARD_PASSWORD = "test-dashboard-password";
const MOCK_BACKEND_PORT = 18999;

function startMockBackend(): Promise<{
  server: http.Server;
  receivedAdminKeys: string[];
}> {
  const receivedAdminKeys: string[] = [];

  const server = http.createServer((req, res) => {
    const adminHeader = req.headers["x-api-key"];
    if (typeof adminHeader === "string") {
      receivedAdminKeys.push(adminHeader);
    }

    const url = req.url || "/";

    if (url.startsWith("/admin/status")) {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          bridge_state: "ready",
          paused: false,
          queue_length: 0,
          current_job: null,
          uptime_seconds: 125,
          browser_alive: true,
          last_successful_reply_at: "2026-11-24T12:00:00Z",
          last_error: null,
          drive_sync: {
            backend: "drive",
            last_sync_at: "2026-11-24T12:00:00Z",
            last_sync_status: "ok",
            last_error: null,
            dirty: false,
            file_id: "1AbCdEfGhIjKlMnOpQrStUvWxYz",
          },
          version: "0.1.0",
          mock_mode: true,
        })
      );
      return;
    }

    if (url.startsWith("/admin/stats")) {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          total_requests: 12,
          success_count: 11,
          failed_count: 1,
          cancelled_count: 0,
          success_rate: 0.917,
          avg_latency_ms: 420,
          p95_latency_ms: 880,
          total_tokens_est: { input: 2400, output: 1100 },
          hourly: [{ bucket: "2026-11-24T12:00", count: 12, errors: 1 }],
          daily: [{ bucket: "2026-11-24", count: 12, errors: 1 }],
          tool_counts: [
            { name: "bash", count: 5 },
            { name: "read_file", count: 3 },
          ],
        })
      );
      return;
    }

    if (url.startsWith("/admin/requests/req_001")) {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          id: "req_001",
          ts: "2026-11-24T12:00:00Z",
          client_ip_hash: "abc123",
          model: "web-bridge",
          request: {
            system_chars: 120,
            n_messages: 1,
            n_tools: 1,
            last_user_text: "Check repository status",
          },
          prompt_chars: 320,
          full_prompt: "System: helper\nUser: Check repository status",
          reply_text: "Everything is clean.",
          tool_calls: [{ id: "toolu_1", name: "bash", input: { cmd: "git status" } }],
          stop_reason: "end_turn",
          tokens_est: { input: 80, output: 20 },
          latency_ms: 350,
          status: "done",
          error: null,
        })
      );
      return;
    }

    if (url.startsWith("/admin/requests")) {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          items: [
            {
              id: "req_001",
              ts: "2026-11-24T12:00:00Z",
              client_ip_hash: "abc123",
              model: "web-bridge",
              request: {
                system_chars: 120,
                n_messages: 1,
                n_tools: 1,
                last_user_text: "Check repository status",
              },
              prompt_chars: 320,
              reply_text: "Everything is clean.",
              tool_calls: [{ id: "toolu_1", name: "bash", input: { cmd: "git status" } }],
              stop_reason: "end_turn",
              tokens_est: { input: 80, output: 20 },
              latency_ms: 350,
              status: "done",
              error: null,
            },
          ],
          next_cursor: null,
          total: 1,
        })
      );
      return;
    }

    if (url.startsWith("/admin/connection")) {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          base_url: `http://127.0.0.1:${MOCK_BACKEND_PORT}`,
          model: "web-bridge",
          env_lines: `ANTHROPIC_BASE_URL=http://127.0.0.1:${MOCK_BACKEND_PORT}\nANTHROPIC_AUTH_TOKEN=sk-bridge-mock-agent-key\nANTHROPIC_MODEL=web-bridge\nANTHROPIC_SMALL_FAST_MODEL=web-bridge`,
          curl_example: "curl -sS http://127.0.0.1:18999/v1/messages",
        })
      );
      return;
    }

    if (url.startsWith("/admin/config")) {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          reply_timeout_seconds: 180,
          reply_stable_seconds: 1.5,
          conversation_mode: "new_chat",
          log_full_prompts: false,
          max_tool_result_chars: 12000,
        })
      );
      return;
    }

    if (url.startsWith("/admin/events")) {
      res.writeHead(200, {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        Connection: "keep-alive",
      });
      res.write(
        `event: bridge_event\ndata: ${JSON.stringify({
          id: "evt_1",
          ts: "2026-11-24T12:00:00Z",
          type: "job_finished",
          data: { job_id: "req_001", latency_ms: 350 },
        })}\n\n`
      );
      const timer = setInterval(() => {
        res.write(": keepalive\n\n");
      }, 15_000);
      req.on("close", () => clearInterval(timer));
      return;
    }

    if (url.startsWith("/v1/messages") && req.method === "POST") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          id: "msg_test",
          type: "message",
          role: "assistant",
          model: "web-bridge",
          content: [{ type: "text", text: "OK" }],
          stop_reason: "end_turn",
        })
      );
      return;
    }

    res.writeHead(404, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ error: "Not found" }));
  });

  return new Promise((resolve) => {
    server.listen(MOCK_BACKEND_PORT, "127.0.0.1", () => {
      resolve({ server, receivedAdminKeys });
    });
  });
}

test.describe("WebChat Bridge Dashboard Smoke Tests", () => {
  test("redirects unauthenticated users to /login and protects proxy", async ({
    page,
    request,
  }) => {
    await page.goto("/");
    await expect(page).toHaveURL(/\/login$/);
    await expect(
      page.getByRole("heading", { name: "WebChat Bridge" })
    ).toBeVisible();

    const proxyRes = await request.get("/api/bridge/status");
    expect(proxyRes.status()).toBe(401);
    const body = await proxyRes.text();
    expect(body).not.toContain(SECRET_ADMIN_KEY);
  });

  test("rejects wrong password, logs in with valid password, shows offline banner when backend is down", async ({
    page,
  }) => {
    await page.goto("/login");
    await page.getByLabel("Dashboard Password").fill("wrong-password");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(
      page.getByRole("alert").filter({ hasText: "Invalid password" })
    ).toBeVisible();

    await page.getByLabel("Dashboard Password").fill(DASHBOARD_PASSWORD);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page).toHaveURL(/\/$/);

    // Backend port 18999 is not listening yet -> offline banner must appear
    await expect(
      page.getByRole("alert").filter({ hasText: "Backend offline" })
    ).toBeVisible();
  });

  test("renders all tabs, toggles dark mode, proxies requests, and never exposes BACKEND_ADMIN_KEY", async ({
    page,
  }) => {
    const { server, receivedAdminKeys } = await startMockBackend();
    const leakedBodies: string[] = [];

    page.on("response", async (res) => {
      const ct = res.headers()["content-type"] || "";
      if (ct.includes("json") || ct.includes("html") || ct.includes("javascript")) {
        const txt = await res.text().catch(() => "");
        if (txt.includes(SECRET_ADMIN_KEY)) {
          leakedBodies.push(`${res.url()} leaked admin key`);
        }
      }
    });

    try {
      await page.goto("/login");
      await page.getByLabel("Dashboard Password").fill(DASHBOARD_PASSWORD);
      await page.getByRole("button", { name: "Sign in" }).click();
      await expect(page).toHaveURL(/\/$/);

      // Overview renders Ready status from mocked backend
      await expect(page.getByLabel("Bridge status: Ready").first()).toBeVisible();
      expect(receivedAdminKeys).toContain(SECRET_ADMIN_KEY);

      // Dark/Light mode toggle persists in localStorage
      const html = page.locator("html");
      const toggle = page.getByRole("button", { name: /Switch to (dark|light) mode/i });
      const wasDark = await html.evaluate((el) => el.classList.contains("dark"));
      await toggle.click();
      await expect(html).toHaveClass(wasDark ? /^(?!.*\bdark\b).*$/ : /\bdark\b/);

      // Live feed tab
      await page.getByRole("tab", { name: "Live feed" }).click();
      await expect(page.getByText("job_finished")).toBeVisible();

      // Requests tab & detail drawer (including close-while-loading race guard)
      await page.getByRole("tab", { name: "Requests" }).click();
      const requestCell = page.getByRole("cell", {
        name: "Check repository status",
      });
      await expect(requestCell).toBeVisible();
      await requestCell.click();
      await expect(page.getByRole("dialog")).toContainText("Everything is clean.");
      await page.getByRole("button", { name: "Close request drawer" }).click();
      await expect(page.getByRole("dialog")).toBeHidden();

      // Close drawer while detail request is delayed -> must stay closed
      await page.route("**/api/bridge/requests/req_001", async (route) => {
        await new Promise((r) => setTimeout(r, 350));
        await route.continue();
      });
      await requestCell.click();
      await expect(page.getByRole("dialog")).toBeVisible();
      await page.getByRole("button", { name: "Close request drawer" }).click();
      await expect(page.getByRole("dialog")).toBeHidden();
      await page.waitForTimeout(450);
      await expect(page.getByRole("dialog")).toBeHidden();
      await page.unroute("**/api/bridge/requests/req_001");

      // Stats tab
      await page.getByRole("tab", { name: "Stats" }).click();
      await expect(page.getByText("P95 Latency")).toBeVisible();

      // Connect tab & end-to-end test button
      await page.getByRole("tab", { name: "Connect" }).click();
      await expect(page.getByText("Claude Code Environment Lines")).toBeVisible();
      await page.getByRole("button", { name: "Test Connection" }).click();
      await expect(page.getByText("End-to-end test succeeded")).toBeVisible();

      // Controls tab
      await page.getByRole("tab", { name: "Controls" }).click();
      await expect(page.getByText("Runtime Configuration")).toBeVisible();

      // Settings tab + Google Drive link
      await page.getByRole("tab", { name: "Settings" }).click();
      await expect(
        page.getByRole("link", { name: /Open in Google Drive/i })
      ).toHaveAttribute(
        "href",
        "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUvWxYz/view"
      );

      // Verify path traversal & non-allowlisted bridge endpoints are blocked (400)
      const traversalRes = await page.request.get(
        "/api/bridge/status%2f..%2fv1%2fmessages"
      );
      expect(traversalRes.status()).toBe(400);
      const unknownSegRes = await page.request.get("/api/bridge/v1/messages");
      expect(unknownSegRes.status()).toBe(400);

      // Verify mobile viewport (375x812) has no horizontal overflow on Requests tab
      await page.setViewportSize({ width: 375, height: 812 });
      await page.getByRole("tab", { name: "Requests" }).click();
      await expect(
        page.locator("p").filter({ hasText: "Check repository status" })
      ).toBeVisible();
      const hasOverflow = await page.evaluate(
        () => document.documentElement.scrollWidth > window.innerWidth
      );
      expect(hasOverflow).toBe(false);

      // Verify secret never leaked to browser
      const pageContent = await page.content();
      expect(pageContent).not.toContain(SECRET_ADMIN_KEY);
      expect(leakedBodies).toEqual([]);
    } finally {
      await new Promise<void>((resolve) => server.close(() => resolve()));
    }
  });
});
