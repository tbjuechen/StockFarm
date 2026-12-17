import { jsonRequest } from "./http";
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
    source?:
      | "tdx"
      | "baostock"
      | "qlib"
      | "bootstrap"
      | "update"
      | "offline"
      | "f10"
      | "factor";
    replace?: boolean;
    strategy?: "day" | "stock" | "archive";
    workers?: number;
    qps?: number;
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
  options: { signal?: AbortSignal; timeout?: number } = {},
): Promise<T> {
  return jsonRequest<T>("/api/" + url, {
    method,
    signal: options.signal,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  }, options.timeout ?? 30000);
}

export interface Transfer {
  rows: number;
  pages: number;
  unit?: "stock" | "bytes" | "month";
  phase?: string;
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

export function bytes(value?: number | null) {
  if (value == null) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let n = value,
    i = 0;
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024;
    i++;
  }
  return n.toFixed(i && n < 100 ? 1 : 0) + " " + units[i];
}

export interface PerformanceSample {
  factor_result_bytes?: number | null;
  database_bytes?: Record<string, number | null>;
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

// Large SFK bodies are streamed directly, outside the short JSON request timeout.
export function importDaily(
  file: File,
  replace: boolean,
  signal: AbortSignal,
  progress: (percent: number) => void,
): Promise<string> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const abort = () => xhr.abort();
    xhr.open("POST", "/api/daily/import?replace=" + replace);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.responseType = "json";
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable)
        progress(Math.floor((100 * event.loaded) / event.total));
    };
    xhr.onload = () => {
      if (xhr.status === 202 && xhr.response?.id) resolve(xhr.response.id);
      else reject(Error(xhr.response?.detail || "上传失败，请检查服务状态"));
    };
    xhr.onerror = () => reject(Error("连接中断，请先在进程管理中核对任务状态"));
    xhr.onabort = () => reject(Error("上传已停止，请核对任务列表"));
    xhr.onloadend = () => signal.removeEventListener("abort", abort);
    signal.addEventListener("abort", abort, { once: true });
    xhr.send(file);
  });
}

export interface IndexCoverage {
  first_date: number;
  last_date: number;
  interval_count: number;
  distinct_stocks: number;
  active_count: number;
  sources: string[];
}

export interface IndustrySchemeSummary {
  scheme: string;
  pit_ready: boolean;
  pit_stocks: number;
  pit_first_date: number | null;
  pit_last_date: number | null;
  snapshot_stocks: number;
  snapshot_date: number | null;
  level1_count: number;
  sources: string[];
}

export interface Capabilities {
  metadata: {
    ready: boolean;
    financial_ready: boolean;
    stocks: number;
    calendar_end: number | null;
    status_date: number | null;
    synced_at: number | null;
  };
  stock_coverage: {
    first: number | null;
    last: number | null;
    days: number;
    missing: number;
    first_missing: number | null;
    stocks: number;
    turnover_stocks: number;
  };
  daily_ready: boolean;
  daily_bars_count: number | null;
  daily_latest_bar: number | null;
  complete_through: number | null;
  ready_start: number | null;
  benchmarks: {
    ready: boolean;
    total: number;
    available: string[];
    aligned: string[];
    details: {
      name: string;
      symbol: string;
      first_date: number | null;
      last_date: number | null;
      coverage_through: number | null;
      coverage_missing: number;
    }[];
  };
  tradeability: {
    ready: boolean;
    rules_version: number;
  };
  qlib: {
    ready: boolean;
    stocks: number;
    last_date: number | null;
  };
  csi_watchlists: {
    ready: boolean;
    synced: number;
    total: number;
    last_day: number | null;
  };
  historical_industries: {
    ready: boolean;
    schemes: string[];
    snapshot_available: boolean;
    snapshot_schemes: string[];
    details: IndustrySchemeSummary[];
    disabled_reason: string | null;
  };
  historical_index_members: {
    ready: boolean;
    indices: Record<string, IndexCoverage>;
    disabled_reason: string | null;
  };
  financial_pit: {
    ready: boolean;
    report_count: number;
    latest_report_date: number | null;
    disabled_reason: string | null;
  };
}

export interface FactorStatus {
  stage: string;
  percent?: number;
  summary?: string;
}

export function factorStatus(run: Run): FactorStatus {
  if (run.state === "succeeded") {
    return { stage: states.succeeded, percent: 100 };
  }
  const active =
    run.state === "running" ||
    run.state === "starting" ||
    run.state === "committing" ||
    run.state === "cancelling";
  const stage =
    run.state === "committing"
      ? (run.stages[run.stages.length - 1] ?? "发布")
      : active
        ? (run.stages[run.step] ?? "计算与校验")
        : states[run.state];
  const transfer = run.transfers?.[run.step];
  let percent: number | undefined;
  if (run.state === "committing") {
    percent = 100;
  } else if (transfer?.total) {
    percent = Math.min(
      100,
      Math.floor((transfer.rows * 1000) / transfer.total) / 10,
    );
  } else {
    const match = run.last?.match(
      /(?:已校验|已完成|同步行情缓存[^·]*·)\s*(\d+)\/(\d+)\s*个月/,
    );
    if (match && Number(match[2])) {
      percent = Math.min(
        100,
        Math.floor((Number(match[1]) * 1000) / Number(match[2])) / 10,
      );
    }
  }
  return {
    stage,
    percent,
    summary: active ? run.last : undefined,
  };
}

export function factorProgress(run: Run) {
  return factorStatus(run).percent;
}
