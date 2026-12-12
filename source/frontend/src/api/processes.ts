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
  state: keyof typeof states;
  step: number;
  stages: string[];
  last: string;
  started_at: number;
  finished_at: number | null;
}
export interface Detail extends Run {
  logs: { time: number; level: string; message: string }[];
}
export async function request<T>(url: string, method = "GET"): Promise<T> {
  const response = await fetch("/api/" + url, {
    method,
    signal: AbortSignal.timeout(5000),
  });
  const data = await response.json();
  if (!response.ok) throw Error(data.detail || "请求失败");
  return data;
}
