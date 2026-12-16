export class ApiError extends Error {
  detail: { message?: string; start?: number; end?: number; code?: string } | null;
  constructor(message: string, detail: ApiError["detail"] = null) {
    super(message);
    this.name = "ApiError";
    this.detail = detail;
  }
}

export async function jsonRequest<T>(url: string, init: RequestInit = {}, timeout = 5000): Promise<T> {
  const response = await fetch(url, { ...init, signal: init.signal ?? AbortSignal.timeout(timeout) });
  const text = await response.text();
  let data;
  try {
    data = text ? JSON.parse(text) : undefined;
  } catch {
    throw new Error(response.ok ? "服务响应格式异常" : `服务请求失败（HTTP ${response.status}）`);
  }
  if (!response.ok) {
    const detail = data?.detail;
    const message = typeof detail === "string" ? detail
      : detail?.message ? detail.message + (detail.end ? `（第 ${detail.start + 1} 字符）` : "")
      : detail?.[0]?.msg ?? `服务请求失败（HTTP ${response.status}）`;
    throw new ApiError(message, detail && typeof detail === "object" && !Array.isArray(detail) ? detail : null);
  }
  return data as T;
}

export function requestKey(crypto: Crypto = globalThis.crypto): string {
  if (crypto.randomUUID) return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
