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
const MAX_TRACKED_IPS = 2000;

interface FailureRecord {
  count: number;
  windowStart: number;
  blockedUntil: number;
}

const failedLogins = new Map<string, FailureRecord>();

function getClientIp(request: NextRequest): string {
  const forwarded = request.headers.get("x-forwarded-for");
  if (forwarded) {
    const first = forwarded.split(",")[0]?.trim();
    if (first) return first;
  }
  const realIp = request.headers.get("x-real-ip")?.trim();
  if (realIp) return realIp;
  return "local";
}

function pruneStaleEntries(now: number): void {
  if (failedLogins.size <= MAX_TRACKED_IPS) return;
  for (const [ip, rec] of failedLogins.entries()) {
    if (now - rec.windowStart > WINDOW_MS && rec.blockedUntil <= now) {
      failedLogins.delete(ip);
    }
  }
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

  if (existing && existing.blockedUntil > now) {
    const retryAfterSec = Math.max(
      1,
      Math.ceil((existing.blockedUntil - now) / 1000)
    );
    return NextResponse.json(
      { error: "Too many failed login attempts. Please wait and try again." },
      {
        status: 429,
        headers: { "Retry-After": String(retryAfterSec) },
      }
    );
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

    const record: FailureRecord =
      existing && now - existing.windowStart <= WINDOW_MS
        ? { ...existing, count: existing.count + 1 }
        : { count: 1, windowStart: now, blockedUntil: 0 };

    if (record.count > MAX_FAILURES_PER_WINDOW) {
      const exponent = record.count - MAX_FAILURES_PER_WINDOW - 1;
      const backoffMs = Math.min(300_000, 15_000 * 2 ** exponent);
      record.blockedUntil = now + backoffMs;
      failedLogins.set(ip, record);
      const retryAfterSec = Math.max(1, Math.ceil(backoffMs / 1000));
      return NextResponse.json(
        { error: "Too many failed login attempts. Please wait and try again." },
        {
          status: 429,
          headers: { "Retry-After": String(retryAfterSec) },
        }
      );
    }

    failedLogins.set(ip, record);
    return NextResponse.json({ error: "Invalid password" }, { status: 401 });
  }

  failedLogins.delete(ip);
  const token = await createSessionToken();
  const response = NextResponse.json({ authenticated: true }, { status: 200 });
  response.cookies.set(buildSessionCookieConfig(token));
  return response;
}
