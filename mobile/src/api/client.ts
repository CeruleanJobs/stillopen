import * as SecureStore from "expo-secure-store";

// Which StillOpen server this phone talks to. It opens on the default below; a person who runs their own server taps "Change" on the sign-in
// screen (or opens a stillopen://connect?server=... link from their server's "Get the app" page) and that address is remembered. `API_BASE` is a live binding: it changes when `setApiBase` runs.
const SERVER_KEY = "stillopen_server";
// The server the app opens with. Set EXPO_PUBLIC_API_BASE when building to point your own build at your own server; the sign-in screen's
// "Change" link still lets anyone use a different one.
export const DEFAULT_SERVER = process.env.EXPO_PUBLIC_API_BASE ?? "https://stillopen.rnd.place";
export let API_BASE = DEFAULT_SERVER;

/** An address as people type it ("jobs.example.com", "https://jobs.example.com/") -> "https://jobs.example.com", or null if it is not usable. */
export function normalizeServer(input: string): string | null {
  let text = input.trim();
  if (!text) return null;
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(text)) text = `https://${text}`;
  try {
    const url = new URL(text);
    if (url.protocol !== "https:" && !(url.protocol === "http:" && __DEV__)) return null; // a release build only talks over HTTPS
    if (!url.hostname || url.username || url.password) return null;
    return `${url.protocol}//${url.host}`;
  } catch {
    return null;
  }
}

export async function loadApiBase(): Promise<string> {
  const saved = await SecureStore.getItemAsync(SERVER_KEY);
  if (saved) API_BASE = saved;
  return API_BASE;
}

export async function setApiBase(address: string): Promise<boolean> {
  const clean = normalizeServer(address);
  if (!clean) return false;
  if (clean !== API_BASE) await setToken(null); // a token belongs to one server
  API_BASE = clean;
  await SecureStore.setItemAsync(SERVER_KEY, clean);
  return true;
}

const TOKEN_KEY = "stillopen_token";

let cachedToken: string | null | undefined;

export async function getToken(): Promise<string | null> {
  if (cachedToken !== undefined) return cachedToken;
  cachedToken = await SecureStore.getItemAsync(TOKEN_KEY);
  return cachedToken;
}

export async function setToken(token: string | null) {
  cachedToken = token;
  if (token) await SecureStore.setItemAsync(TOKEN_KEY, token);
  else await SecureStore.deleteItemAsync(TOKEN_KEY);
}

/** AuthContext registers itself here so a 401 anywhere (not just the initial app-load check) signs the person
 * out of the UI immediately, instead of leaving stale screens up with a token that no longer works. */
let onUnauthorized: (() => void) | null = null;
export function setUnauthorizedHandler(handler: (() => void) | null) {
  onUnauthorized = handler;
}

export class ApiError extends Error {
  status: number;
  fields?: Record<string, string>;
  constructor(status: number, message: string, fields?: Record<string, string>) {
    super(message);
    this.status = status;
    this.fields = fields;
  }
}

const REQUEST_TIMEOUT_MS = 15000;
const UPLOAD_TIMEOUT_MS = 60000; // a file upload can legitimately take longer than a plain JSON call

/** fetch(), but a dropped connection or a timeout becomes a plain, readable ApiError instead of a raw
 * TypeError/AbortError the caller has to know to catch specially. */
async function safeFetch(url: string, options: RequestInit, timeoutMs: number): Promise<Response> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } catch (err: any) {
    const timedOut = err?.name === "AbortError";
    throw new ApiError(0, timedOut ? "The request took too long. Check your connection and try again." : "Couldn't reach the server. Check your connection and try again.");
  } finally {
    clearTimeout(timeout);
  }
}

/** A response body that should be JSON, parsed defensively -- a proxy error page or an unexpected 500 can send
 * back HTML instead, which must not throw an unhandled SyntaxError. */
function safeJsonParse(text: string): any {
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

function handleUnauthorized(status: number) {
  if (status === 401) {
    setToken(null); // the token is gone or revoked -- send the person back to sign in
    onUnauthorized?.();
  }
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const token = await getToken();
  const headers: Record<string, string> = { "Content-Type": "application/json", ...(options.headers as Record<string, string>) };
  if (token) headers.Authorization = `Bearer ${token}`;

  const response = await safeFetch(`${API_BASE}${path}`, { ...options, headers }, REQUEST_TIMEOUT_MS);

  if (response.status === 204) return undefined as T;

  const text = await response.text();
  const data = safeJsonParse(text);

  if (!response.ok) {
    handleUnauthorized(response.status);
    throw new ApiError(response.status, (data && data.error) || `Request failed (${response.status})`, data && data.fields);
  }
  return data as T;
}

/** Send files and fields as multipart form data (no JSON Content-Type: fetch sets the boundary itself). */
async function upload<T>(path: string, form: FormData, method: "POST" | "PUT" | "PATCH" = "POST"): Promise<T> {
  const token = await getToken();
  const headers: Record<string, string> = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await safeFetch(`${API_BASE}${path}`, { method, headers, body: form }, UPLOAD_TIMEOUT_MS);
  const text = await response.text();
  const data = safeJsonParse(text);
  if (!response.ok) {
    handleUnauthorized(response.status);
    throw new ApiError(response.status, (data && data.error) || `Request failed (${response.status})`, data && data.fields);
  }
  return data as T;
}

export const api = {
  upload,
  get: <T>(path: string) => request<T>(path, { method: "GET" }),
  post: <T>(path: string, body?: unknown) => request<T>(path, { method: "POST", body: body !== undefined ? JSON.stringify(body) : undefined }),
  patch: <T>(path: string, body?: unknown) => request<T>(path, { method: "PATCH", body: body !== undefined ? JSON.stringify(body) : undefined }),
  put: <T>(path: string, body?: unknown) => request<T>(path, { method: "PUT", body: body !== undefined ? JSON.stringify(body) : undefined }),
  delete: <T>(path: string) => request<T>(path, { method: "DELETE" }),
};
