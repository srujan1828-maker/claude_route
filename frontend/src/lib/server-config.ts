export function getBackendConfig(): {
  backendUrl: string;
  adminKey: string;
} {
  const rawUrl = process.env.BACKEND_URL || "http://localhost:8000";
  const backendUrl = rawUrl.replace(/\/+$/, "");
  const adminKey = process.env.BACKEND_ADMIN_KEY || "";
  return { backendUrl, adminKey };
}
