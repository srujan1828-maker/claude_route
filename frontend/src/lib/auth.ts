import crypto from "crypto";
import { cookies } from "next/headers";
import { SignJWT, jwtVerify } from "jose";

export const SESSION_COOKIE_NAME = "webchat_bridge_session";
export const SESSION_MAX_AGE_SECONDS = 60 * 60 * 24; // 24 hours

function getSessionSecretBytes(): Uint8Array {
  const secret = process.env.SESSION_SECRET;
  if (!secret || secret.length < 16) {
    throw new Error("SESSION_SECRET must be set (recommended 32+ characters)");
  }
  return new TextEncoder().encode(secret);
}

export function isAuthConfigured(): boolean {
  const password = process.env.DASHBOARD_PASSWORD;
  const secret = process.env.SESSION_SECRET;
  return Boolean(password && password.length > 0 && secret && secret.length >= 16);
}

export function verifyDashboardPassword(candidate: string): boolean {
  const expected = process.env.DASHBOARD_PASSWORD;
  if (!expected || expected.length === 0 || typeof candidate !== "string") {
    return false;
  }
  // Hash both values to fixed-length 32-byte digests before timingSafeEqual
  // so length differences cannot leak via timing or throw RangeError.
  const candidateDigest = crypto.createHash("sha256").update(candidate, "utf8").digest();
  const expectedDigest = crypto.createHash("sha256").update(expected, "utf8").digest();
  return crypto.timingSafeEqual(candidateDigest, expectedDigest);
}

export async function createSessionToken(): Promise<string> {
  const secretBytes = getSessionSecretBytes();
  return new SignJWT({ sub: "dashboard-admin", role: "admin" })
    .setProtectedHeader({ alg: "HS256" })
    .setIssuedAt()
    .setExpirationTime("24h")
    .sign(secretBytes);
}

export async function verifySessionToken(token: string): Promise<boolean> {
  if (!token) return false;
  try {
    const secretBytes = getSessionSecretBytes();
    await jwtVerify(token, secretBytes, { algorithms: ["HS256"] });
    return true;
  } catch {
    return false;
  }
}

export async function isAuthenticated(): Promise<boolean> {
  try {
    const cookieStore = await cookies();
    const token = cookieStore.get(SESSION_COOKIE_NAME)?.value;
    if (!token) return false;
    return await verifySessionToken(token);
  } catch {
    return false;
  }
}

export interface CookieRequestContext {
  headers?: { get(name: string): string | null };
  nextUrl?: { protocol?: string };
  url?: string;
}

export function shouldUseSecureCookie(request?: CookieRequestContext): boolean {
  const envFlag = (process.env.COOKIE_SECURE || "").trim().toLowerCase();
  if (envFlag === "true" || envFlag === "1") return true;
  if (envFlag === "false" || envFlag === "0") return false;

  if (request) {
    if (process.env.TRUST_PROXY === "true") {
      const forwardedProto = request.headers
        ?.get("x-forwarded-proto")
        ?.split(",")[0]
        ?.trim()
        .toLowerCase();
      if (forwardedProto === "https") return true;
      if (forwardedProto === "http") return false;
    }
    if (request.nextUrl?.protocol === "https:") return true;
    if (request.nextUrl?.protocol === "http:") return false;
    if (request.url?.startsWith("https://")) return true;
    if (request.url?.startsWith("http://")) return false;
  }

  return false;
}

export function buildSessionCookieConfig(
  value: string,
  maxAge = SESSION_MAX_AGE_SECONDS,
  request?: CookieRequestContext
) {
  return {
    name: SESSION_COOKIE_NAME,
    value,
    httpOnly: true,
    sameSite: "lax" as const,
    secure: shouldUseSecureCookie(request),
    path: "/",
    maxAge,
  };
}
