import { jsonRequest } from "./http";
export interface Version {
  id: string;
  key: string;
  name: string;
  revision: number;
  formula: string;
  default_version_id: string | null;
  current_release: string | null;
  bindings: Record<string, string>;
  auto_update: number;
  archived: number;
  state: string;
  stale: boolean;
  last_date: number | null;
  error: string | null;
  job_id: string;
  run_id: string | null;
  coverage?: { valid: number; expected: number };
}
export interface CacheWarming {
  done: number;
  total: number;
  month: number | null;
  percent: number;
}
export interface Readiness {
  ready: boolean;
  busy: boolean;
  auto: boolean;
  latest_available: number | null;
  complete_through: number | null;
  ready_start: number | null;
  gaps: number[];
  message: string;
  cache_warming?: CacheWarming | null;
}
export interface Validation {
  bindings: Record<string, string>;
  history: number;
  cross: boolean;
}
export interface FactorResult {
  release_id?: string;
  total?: number;
  read_start?: number;
  coverage: { day: number; valid: number; expected: number }[];
  items: {
    day: number;
    symbol: string;
    security_id: string;
    value: number | null;
    reason: string | null;
  }[];
}
export async function factors<T>(
  path = "",
  method = "GET",
  body?: unknown,
  token?: string,
): Promise<T> {
  return jsonRequest<T>("/api/factors" + path, {
    method,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { "Idempotency-Key": token } : {}),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  }, method === "POST" && path.startsWith("/diagnosis/stock/") ? 600_000 : 30_000);
}

export interface TopologyNode {
  id: string;
  type: "factor" | "field" | "operator" | "constant";
  label: string;
  key?: string;
  operator?: string;
  version_id?: string;
  revision?: number | null;
  status?: "normal" | "stale" | "unavailable";
}
export interface Topology {
  root: TopologyNode;
  nodes: TopologyNode[];
  edges: { source: string; target: string }[];
}
export function topology(key: string, versionId?: string) {
  return factors<Topology>(
    `/${encodeURIComponent(key)}/topology${versionId ? `?version_id=${encodeURIComponent(versionId)}` : ""}`,
  );
}
export interface FactorDetail {
  versions: Version[];
  dependents: Version[];
  references: Version[];
}
export interface FactorCatalog {
  references: Record<string, string[]>;
  operator_references: Record<string, string[]>;
}

export interface BenchmarkTemplate {
  id: "light" | "medium" | "heavy";
  level: string;
  name: string;
  formula: string;
  description: string;
  history: number;
  fields: string[];
  cross: boolean;
}

export interface WorkerSlotStatus {
  slot: number;
  pid: number | null;
  alive: boolean;
  state: "busy" | "benchmark" | "idle" | "stopped";
  job_id: string | null;
  factor_key: string | null;
  run_id: string | null;
  stage: string | null;
  percent: number | null;
  message: string | null;
  cpu_percent: number | null;
  rss: number | null;
  threads: number | null;
}

export interface BenchmarkWorkerProgress {
  index: number;
  pid: number | null;
  state: string;
  done: number;
  total: number;
  percent: number;
  month: number | null;
  phase: string;
  cpu_percent: number | null;
  rss: number | null;
}

export interface ActiveBenchmark {
  id: string;
  state: string;
  template_id: "light" | "medium" | "heavy";
  template_name: string;
  level: string;
  formula: string;
  months: number;
  concurrency: number;
  include_write: boolean;
  started_at: number;
  elapsed_ms: number;
  overall_percent: number;
  peak_rss: number;
  peak_cpu: number;
  workers: BenchmarkWorkerProgress[];
}

export interface BenchmarkRecord {
  id: string;
  state: "succeeded" | "cancelled" | "failed";
  template_id: "light" | "medium" | "heavy";
  template_name: string;
  level: string;
  formula: string;
  months: number;
  actual_months: number;
  days: number;
  stocks: number;
  concurrency: number;
  include_write: boolean;
  cache_hit: boolean;
  started_at: number;
  finished_at: number;
  duration_ms: number;
  read_ms: number;
  eval_ms: number;
  write_ms: number;
  months_per_sec: number;
  kcells_per_sec: number;
  peak_rss: number;
  peak_cpu: number;
  error: string | null;
}

export interface BenchmarkSnapshot {
  system: {
    cpu_count: number;
    cpu: number | null;
    memory: number | null;
    memory_total: number | null;
    service_cpu: number | null;
    service_rss: number | null;
  };
  pool: {
    pool_size: number;
    idle_timeout: number;
    auto: boolean;
    busy: boolean;
    slots: WorkerSlotStatus[];
  };
  queue: {
    running: number;
    queued: number;
    blocked: number;
    committing: number;
    failed: number;
  };
  cache: {
    exists: boolean;
    bytes: number;
    fresh: boolean;
    months: number;
    mult_ready_months: number;
    fields: string[];
    common_fields: string[];
    missing_common_fields: string[];
    common_ready: boolean;
    warming: CacheWarming | null;
    width: number;
  };
  templates: BenchmarkTemplate[];
  active: ActiveBenchmark | null;
  history: BenchmarkRecord[];
}
