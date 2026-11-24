import { NextRequest, NextResponse } from "next/server";
import {
  buildSessionCookieConfig,
  createSessionToken,
  isAuthConfigured,
  verifyDashboardPassword,
} from "@/lib/auth";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function POST(request: NextRequest) {
  if (!isAuthConfigured()) {
    return NextResponse.json(
      { error: "Server authentication is not configured (DASHBOARD_PASSWORD / SESSION_SECRET missing)." },
      { status: 500 }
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
    return NextResponse.json({ error: "Invalid password" }, { status: 401 });
  }

  const token = await createSessionToken();
  const response = NextResponse.json({ authenticated: true }, { status: 200 });
  response.cookies.set(buildSessionCookieConfig(token));
  return response;
}
