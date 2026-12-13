export const states = {
  starting: "启动中",
  running: "运行中",
  cancelling: "停止中",
  committing: "提交中",
  cancelled: "已取消",
  succeeded: "已完成",
  failed: "失败",
  unknown: "待核对",
};
export interface Run {
  id: string;
  name: string;
  trigger: string;
  pid: number | null;
  writer_pid?: number | null;
  state: keyof typeof states;
  step: number;
  transfers: Record<number, Transfer>;
  stages: string[];
  options?: {
    start?: string;
    end?: string;
    mode?: string;
    source?: "tdx" | "baostock" | "qlib" | "bootstrap" | "update";
    strategy?: "day" | "stock" | "archive";
    workers?: number;
  };
  last: string;
  started_at: number;
  finished_at: number | null;
}
export interface Detail extends Run {
  logs: { time: number; level: string; message: string }[];
}
export async function request<T>(
  url: string,
  method = "GET",
  body?: unknown,
): Promise<T> {
  const response = await fetch("/api/" + url, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(5000),
  });
  const data = await response.json();
  if (!response.ok)
    throw Error(typeof data.detail === "string" ? data.detail : "请求参数无效");
  return data;
}

export interface Transfer {
  rows: number;
  pages: number;
  unit?: "stock" | "bytes";
  release?: string;
  missing?: number;
  active?: string[];
  requests?: number;
  download_ms?: number;
  write_ms?: number;
  reused?: number;
  range?: string;
  records?: number;
  committed?: number;
  batch_size?: number;
  bars?: number;
  factors?: number;
  suspended?: number;
  failed?: number;
  total: number | null;
  cursor?: string;
  started_at: number;
  received_at?: number;
  finished_at?: number;
}
export const count = (n: number) => n.toLocaleString("zh-CN");
export function rate(t: Transfer, now: number) {
  const elapsed = Math.max(1, (t.finished_at ?? now) - t.started_at);
  return t.rows ? count(Math.round((t.rows * 1000) / elapsed)) + " 条/s" : "—";
}

export interface PerformanceSample {
  cpu: number | null;
  memory: number;
  memory_total: number;
  service_cpu: number | null;
  rss: number;
  processes: number;
  rx: number | null;
  tx: number | null;
  reads: number | null;
  writes: number | null;
}
