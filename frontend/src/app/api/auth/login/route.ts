import { NextRequest, NextResponse } from "next/server";
import {
  buildSessionCookieConfig,
  createSessionToken,
  isAuthConfigured,
  verifyDashboardPassword,
} from "@/lib/auth";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const WINDOW_MS = 60_000;
const MAX_FAILURES_PER_WINDOW = 8;
const MAX_GLOBAL_FAILURES_PER_WINDOW = 25;
const MAX_TRACKED_IPS = 2000;

interface FailureRecord {
  count: number;
  windowStart: number;
  blockedUntil: number;
}

const failedLogins = new Map<string, FailureRecord>();
const globalFailures: FailureRecord = {
  count: 0,
  windowStart: 0,
  blockedUntil: 0,
};

function getClientIp(request: NextRequest): string {
  if (process.env.TRUST_PROXY === "true") {
    const forwarded = request.headers.get("x-forwarded-for");
    if (forwarded) {
      const first = forwarded.split(",")[0]?.trim();
      if (first) return first;
    }
    const realIp = request.headers.get("x-real-ip")?.trim();
    if (realIp) return realIp;
  }
  return "direct";
}

function pruneStaleEntries(now: number): void {
  if (failedLogins.size <= MAX_TRACKED_IPS) return;
  for (const [ip, rec] of failedLogins.entries()) {
    if (now - rec.windowStart > WINDOW_MS && rec.blockedUntil <= now) {
      failedLogins.delete(ip);
    }
  }
}

function rateLimitResponse(blockedUntil: number, now: number): NextResponse {
  const retryAfterSec = Math.max(1, Math.ceil((blockedUntil - now) / 1000));
  return NextResponse.json(
    { error: "Too many failed login attempts. Please wait and try again." },
    {
      status: 429,
      headers: { "Retry-After": String(retryAfterSec) },
    }
  );
}

export async function POST(request: NextRequest) {
  if (!isAuthConfigured()) {
    return NextResponse.json(
      {
        error:
          "Server authentication is not configured (DASHBOARD_PASSWORD / SESSION_SECRET missing).",
      },
      { status: 500 }
    );
  }

  const now = Date.now();
  const ip = getClientIp(request);
  const existing = failedLogins.get(ip);

  if (globalFailures.blockedUntil > now) {
    return rateLimitResponse(globalFailures.blockedUntil, now);
  }

  if (existing && existing.blockedUntil > now) {
    return rateLimitResponse(existing.blockedUntil, now);
  }

  let body: { password?: unknown } | null = null;
  try {
    body = (await request.json()) as { password?: unknown };
  } catch {
    return NextResponse.json({ error: "Invalid JSON payload" }, { status: 400 });
  }

  const password = typeof body?.password === "string" ? body.password : "";
  if (!verifyDashboardPassword(password)) {
    pruneStaleEntries(now);

    if (now - globalFailures.windowStart > WINDOW_MS) {
      globalFailures.count = 1;
      globalFailures.windowStart = now;
      globalFailures.blockedUntil = 0;
    } else {
      globalFailures.count += 1;
    }

    if (globalFailures.count > MAX_GLOBAL_FAILURES_PER_WINDOW) {
      const exp = globalFailures.count - MAX_GLOBAL_FAILURES_PER_WINDOW - 1;
      const backoffMs = Math.min(300_000, 15_000 * 2 ** exp);
      globalFailures.blockedUntil = now + backoffMs;
      return rateLimitResponse(globalFailures.blockedUntil, now);
    }

    const record: FailureRecord =
      existing && now - existing.windowStart <= WINDOW_MS
        ? { ...existing, count: existing.count + 1 }
        : { count: 1, windowStart: now, blockedUntil: 0 };

    if (record.count > MAX_FAILURES_PER_WINDOW) {
      const exponent = record.count - MAX_FAILURES_PER_WINDOW - 1;
      const backoffMs = Math.min(300_000, 15_000 * 2 ** exponent);
      record.blockedUntil = now + backoffMs;
      failedLogins.set(ip, record);
      return rateLimitResponse(record.blockedUntil, now);
    }

    failedLogins.set(ip, record);
    return NextResponse.json({ error: "Invalid password" }, { status: 401 });
  }

  failedLogins.delete(ip);
  const token = await createSessionToken();
  const response = NextResponse.json({ authenticated: true }, { status: 200 });
  response.cookies.set(buildSessionCookieConfig(token, undefined, request));
  return response;
}
