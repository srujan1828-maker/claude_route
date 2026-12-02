import { NextRequest, NextResponse } from "next/server";
import { buildSessionCookieConfig } from "@/lib/auth";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function POST(request: NextRequest) {
  const response = NextResponse.json({ authenticated: false }, { status: 200 });
  response.cookies.set(buildSessionCookieConfig("", 0, request));
  return response;
}
