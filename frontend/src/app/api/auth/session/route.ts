import { NextResponse } from "next/server";
import { isAuthenticated } from "@/lib/auth";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET() {
  const authenticated = await isAuthenticated();
  return NextResponse.json(
    { authenticated },
    {
      status: 200,
      headers: {
        "Cache-Control": "no-store",
      },
    }
  );
}
