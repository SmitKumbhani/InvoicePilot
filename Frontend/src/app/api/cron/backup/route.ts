import { NextResponse } from "next/server";
import { API_BASE_URL, getBackendHeaders } from "@/lib/backend-server";

export const dynamic = "force-dynamic";
export const maxDuration = 300;

/**
 * Daily auto-backup trigger, called by Vercel Cron (see vercel.json).
 * Vercel sends `Authorization: Bearer <CRON_SECRET>` when CRON_SECRET
 * is set in the frontend project's env vars. The backend does the
 * actual work: build the bundle and upload it to Google Drive.
 */
export async function GET(request: Request) {
  const cronSecret = process.env.CRON_SECRET?.trim();
  if (cronSecret) {
    const authorization = request.headers.get("authorization");
    if (authorization !== `Bearer ${cronSecret}`) {
      return NextResponse.json({ ok: false, error: "Unauthorized" }, { status: 401 });
    }
  }

  try {
    const response = await fetch(`${API_BASE_URL}/backup/run`, {
      method: "POST",
      headers: getBackendHeaders(),
      cache: "no-store",
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      console.error("[cron/backup] backend backup failed", response.status, payload);
      return NextResponse.json(
        { ok: false, error: "Backup failed", detail: payload },
        { status: 502 }
      );
    }
    return NextResponse.json(payload);
  } catch (error) {
    console.error("[cron/backup] could not reach backend", error);
    return NextResponse.json(
      { ok: false, error: "Could not reach backend" },
      { status: 502 }
    );
  }
}
