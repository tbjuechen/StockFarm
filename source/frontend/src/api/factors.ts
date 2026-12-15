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
export interface Readiness {
  ready: boolean;
  busy: boolean;
  auto: boolean;
  latest_available: number | null;
  complete_through: number | null;
  ready_start: number | null;
  gaps: number[];
  message: string;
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
  const response = await fetch("/api/factors" + path, {
    method,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { "Idempotency-Key": token } : {}),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) {
    const detail = data.detail;
    throw new Error(
      typeof detail === "string"
        ? detail
        : detail?.message
          ? detail.message +
            (detail.end ? "（第 " + (detail.start + 1) + " 字符）" : "")
          : (detail?.[0]?.msg ?? "请求失败"),
    );
  }
  return data;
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
