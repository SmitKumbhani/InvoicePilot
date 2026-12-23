import { auth0 } from "./auth0";

const resolveApiBaseUrl = (): string => {
  const raw =
    process.env.BACKEND_API_URL?.trim() ||
    process.env.NEXT_PUBLIC_API_URL?.trim() ||
    "http://backend:5001/api";
  const normalized = raw.replace(/\/+$/, "");
  return normalized.endsWith("/api") ? normalized : `${normalized}/api`;
};

export const API_BASE_URL = resolveApiBaseUrl();

export const getBackendHeaders = (extraHeaders?: HeadersInit): Headers => {
  const headers = new Headers(extraHeaders);
  const apiSecret = process.env.BACKEND_API_SECRET?.trim();
  if (apiSecret) {
    headers.set("X-API-Key", apiSecret);
  }
  return headers;
};

export async function requireAuthSession(): Promise<boolean> {
  if (!auth0) {
    return true;
  }
  const session = await auth0.getSession();
  return Boolean(session);
}

export async function backendFetch(
  targetUrl: string,
  init: RequestInit = {}
): Promise<Response> {
  const authorized = await requireAuthSession();
  if (!authorized) {
    throw new Error("Unauthorized");
  }
  return fetch(targetUrl, {
    ...init,
    headers: getBackendHeaders(init.headers),
  });
}
