import { NextResponse, type NextRequest } from "next/server";
import {
  API_BASE_URL,
  getBackendHeaders,
  requireAuthSession,
} from "@/lib/backend-server";

const ALLOWED_TARGETS = new Set(["items", "customers", "invoices"]);

export async function POST(
  request: NextRequest,
  context: { params: Promise<{ target: string }> }
) {
  const { target } = await context.params;
  if (!ALLOWED_TARGETS.has(target)) {
    return NextResponse.json({ error: "Unsupported import target" }, { status: 400 });
  }

  const authorized = await requireAuthSession();
  if (!authorized) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }

  const rawBody = await request.text();
  const upstream = await fetch(`${API_BASE_URL}/${target}/import?stream=1`, {
    method: "POST",
    headers: getBackendHeaders({ "Content-Type": "application/json" }),
    body: rawBody,
    cache: "no-store",
  });

  if (!upstream.ok || !upstream.body) {
    const errText = await upstream.text().catch(() => "");
    return NextResponse.json(
      { error: errText || `Import failed with status ${upstream.status}` },
      { status: upstream.status || 500 }
    );
  }

  return new Response(upstream.body, {
    status: upstream.status,
    headers: {
      "Content-Type": "application/x-ndjson; charset=utf-8",
      "Cache-Control": "no-cache, no-transform",
      "X-Accel-Buffering": "no",
    },
  });
}
