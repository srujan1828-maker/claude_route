import { NextRequest, NextResponse } from "next/server";
import { isAuthenticated } from "@/lib/auth";
import { getBackendConfig } from "@/lib/server-config";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const ALLOWED_FIRST_SEGMENTS = new Set([
  "status",
  "requests",
  "stats",
  "export",
  "events",
  "sync",
  "pause",
  "resume",
  "restart-browser",
  "screenshot",
  "cancel",
  "config",
  "sites",
  "connection",
  "keys",
  "providers",
  "obsidian",
]);

function hasUnsafeChars(seg: string): boolean {
  return (
    seg.length === 0 ||
    seg === "." ||
    seg === ".." ||
    seg.includes("%") ||
    seg.includes("?") ||
    seg.includes("#") ||
    seg.includes("/") ||
    seg.includes("\\") ||
    seg.includes(".")
  );
}

function isSafePath(segments: string[]): boolean {
  if (!segments || segments.length === 0) return false;
  if (!ALLOWED_FIRST_SEGMENTS.has(segments[0])) return false;
  return segments.every((seg) => {
    if (hasUnsafeChars(seg)) return false;
    try {
      const decoded = decodeURIComponent(seg);
      return !hasUnsafeChars(decoded);
    } catch {
      return false;
    }
  });
}

async function handleProxy(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  const authenticated = await isAuthenticated();
  if (!authenticated) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }

  const { path } = await context.params;
  if (!isSafePath(path)) {
    return NextResponse.json({ error: "Invalid bridge path" }, { status: 400 });
  }

  const { backendUrl, adminKey } = getBackendConfig();
  if (!adminKey) {
    return NextResponse.json(
      { error: "BACKEND_ADMIN_KEY is not configured on the server" },
      { status: 500 }
    );
  }

  const joinedPath = path.join("/");
  const search = request.nextUrl.search || "";
  const targetUrl = `${backendUrl}/admin/${joinedPath}${search}`;

  const headers = new Headers();
  headers.set("x-api-key", adminKey);

  const reqContentType = request.headers.get("content-type");
  if (reqContentType) {
    headers.set("content-type", reqContentType);
  }

  const isEventsStream = joinedPath === "events";
  if (isEventsStream) {
    headers.set("accept", "text/event-stream");
  }

  let body: ArrayBuffer | undefined;
  if (request.method !== "GET" && request.method !== "HEAD") {
    const buf = await request.arrayBuffer();
    if (buf.byteLength > 0) {
      body = buf;
    }
  }

  let backendRes: Response;
  try {
    backendRes = await fetch(targetUrl, {
      method: request.method,
      headers,
      body,
      cache: "no-store",
      signal: isEventsStream ? request.signal : undefined,
    });
  } catch {
    return NextResponse.json(
      { error: "Backend offline", offline: true },
      { status: 502 }
    );
  }

  // SSE stream pass-through with zero buffering
  if (isEventsStream) {
    if (!backendRes.ok || !backendRes.body) {
      const text = await backendRes.text().catch(() => "Stream unavailable");
      return NextResponse.json(
        { error: text || "Failed to connect to event stream" },
        { status: backendRes.status || 502 }
      );
    }

    return new NextResponse(backendRes.body, {
      status: backendRes.status,
      headers: {
        "Content-Type": "text/event-stream; charset=utf-8",
        "Cache-Control": "no-cache, no-transform",
        Connection: "keep-alive",
        "X-Accel-Buffering": "no",
      },
    });
  }

  // Screenshot binary pass-through
  if (joinedPath === "screenshot") {
    if (!backendRes.ok) {
      const rawErr = await backendRes.text().catch(() => "");
      let errorMessage = "Screenshot failed";
      if (rawErr) {
        try {
          const parsed = JSON.parse(rawErr) as {
            error?: string | { message?: string };
            message?: string;
            detail?: string;
          };
          errorMessage =
            (typeof parsed.error === "string"
              ? parsed.error
              : parsed.error?.message) ||
            parsed.message ||
            parsed.detail ||
            errorMessage;
        } catch {
          errorMessage = rawErr;
        }
      }
      return NextResponse.json(
        { error: errorMessage },
        { status: backendRes.status }
      );
    }
    const contentType = backendRes.headers.get("content-type") || "image/png";
    return new NextResponse(backendRes.body, {
      status: backendRes.status,
      headers: {
        "Content-Type": contentType,
        "Cache-Control": "no-store",
      },
    });
  }

  // Log export download pass-through preserving Content-Disposition
  if (joinedPath === "export") {
    const outHeaders = new Headers();
    outHeaders.set(
      "Content-Type",
      backendRes.headers.get("content-type") || "application/octet-stream"
    );
    const disposition = backendRes.headers.get("content-disposition");
    if (disposition) {
      outHeaders.set("Content-Disposition", disposition);
    }
    outHeaders.set("Cache-Control", "no-store");
    return new NextResponse(backendRes.body, {
      status: backendRes.status,
      headers: outHeaders,
    });
  }

  // Standard JSON / text pass-through
  const responseContentType =
    backendRes.headers.get("content-type") || "application/json";
  const rawPayload = await backendRes.text();
  return new NextResponse(rawPayload, {
    status: backendRes.status,
    headers: {
      "Content-Type": responseContentType,
      "Cache-Control": "no-store",
    },
  });
}

export async function GET(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  return handleProxy(request, context);
}

export async function POST(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  return handleProxy(request, context);
}

export async function PUT(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  return handleProxy(request, context);
}

export async function DELETE(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  return handleProxy(request, context);
}
