import { redirect } from "next/navigation";
import { DashboardShell } from "@/components/DashboardShell";
import { isAuthenticated } from "@/lib/auth";

export const dynamic = "force-dynamic";

export default async function HomePage() {
  const authenticated = await isAuthenticated();
  if (!authenticated) {
    redirect("/login");
  }
  return <DashboardShell />;
}
