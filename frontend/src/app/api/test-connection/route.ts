import { NextResponse } from "next/server";
import { isAuthenticated } from "@/lib/auth";
import { getBackendConfig } from "@/lib/server-config";
import type { ConnectionInfo } from "@/lib/types";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

function extractAgentKey(info: ConnectionInfo): string | null {
  if (info.agent_api_key && info.agent_api_key.trim().length > 0) {
    return info.agent_api_key.trim();
  }
  if (info.env_lines) {
    const match = info.env_lines.match(/ANTHROPIC_AUTH_TOKEN=([^\s\r\n"']+)/);
    if (match?.[1]) {
      return match[1].trim();
    }
  }
  return null;
}

export async function POST() {
  const authenticated = await isAuthenticated();
  if (!authenticated) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }

  const { backendUrl, adminKey } = getBackendConfig();
  if (!adminKey) {
    return NextResponse.json(
      { ok: false, error: "BACKEND_ADMIN_KEY is not configured on the server" },
      { status: 500 }
    );
  }

  let connectionInfo: ConnectionInfo;
  try {
    const connRes = await fetch(`${backendUrl}/admin/connection`, {
      method: "GET",
      headers: { "x-api-key": adminKey },
      cache: "no-store",
    });
    if (!connRes.ok) {
      const errText = await connRes.text().catch(() => "Failed to read connection info");
      return NextResponse.json(
        { ok: false, error: errText || `Backend returned ${connRes.status}` },
        { status: connRes.status }
      );
    }
    connectionInfo = (await connRes.json()) as ConnectionInfo;
  } catch {
    return NextResponse.json(
      { ok: false, error: "Backend offline", offline: true },
      { status: 502 }
    );
  }

  const agentKey = extractAgentKey(connectionInfo);
  if (!agentKey) {
    return NextResponse.json(
      {
        ok: false,
        error:
          "Active agent API key was not exposed by /admin/connection. Rotate the agent key to get an active token.",
      },
      { status: 400 }
    );
  }

  const startedAt = Date.now();
  try {
    const msgRes = await fetch(`${backendUrl}/v1/messages`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "x-api-key": agentKey,
      },
      body: JSON.stringify({
        model: connectionInfo.model || "web-bridge",
        max_tokens: 64,
        messages: [{ role: "user", content: "Reply with just OK" }],
      }),
      cache: "no-store",
    });

    const latency_ms = Date.now() - startedAt;
    const payload = (await msgRes.json().catch(() => null)) as {
      content?: Array<{ type?: string; text?: string }>;
      model?: string;
      stop_reason?: string;
      error?: { message?: string; type?: string };
    } | null;

    if (!msgRes.ok) {
      return NextResponse.json(
        {
          ok: false,
          latency_ms,
          error:
            payload?.error?.message ||
            `Agent endpoint returned HTTP ${msgRes.status}`,
        },
        { status: msgRes.status }
      );
    }

    const replyText =
      payload?.content
        ?.filter((b) => b.type === "text" && typeof b.text === "string")
        .map((b) => b.text)
        .join("\n") || "(empty reply)";

    return NextResponse.json({
      ok: true,
      latency_ms,
      reply: replyText,
      model: payload?.model || connectionInfo.model || "web-bridge",
      stop_reason: payload?.stop_reason || "end_turn",
    });
  } catch {
    return NextResponse.json(
      {
        ok: false,
        latency_ms: Date.now() - startedAt,
        error: "Backend offline during test request",
        offline: true,
      },
      { status: 502 }
    );
  }
}
