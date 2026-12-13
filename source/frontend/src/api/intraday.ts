import { onUnmounted, shallowRef, ref, watch, type Ref } from "vue";
import { request } from "./processes";
import type { Bar, Quote } from "./stocks";

export interface Snapshot {
  time: string;
  bar: Bar & {
    prev_close: number;
    limit_up?: number | null;
    limit_down?: number | null;
  };
  points: {
    time: string;
    price: number;
    average: number | null;
    volume: number;
  }[];
}

export interface NodeStatus {
  name: string;
  state: "ok" | "cooldown";
  cooldown: number;
  error: string;
}

export interface FeedStatus {
  state: "connecting" | "ok" | "retrying" | "backoff" | "paused";
  node: string;
  healthy_nodes: number;
  total_nodes: number;
  failures: number;
  retry_in: number;
  last_error: string;
  updated_at: number | null;
  nodes: NodeStatus[];
}

export function useIntraday(quote: Ref<Quote | undefined>) {
  const snapshot = shallowRef<Snapshot>();
  const source = ref<"tencent" | "local" | "retained" | null>(null);
  const feed = shallowRef<FeedStatus>();
  let timer: number,
    generation = 0,
    activeSymbol = "";
  function resume() {
    const id = ++generation;
    clearTimeout(timer);
    const stock = quote.value;
    if ((stock?.symbol ?? "") !== activeSymbol) {
      activeSymbol = stock?.symbol ?? "";
      snapshot.value = undefined;
      source.value = null;
      feed.value = undefined;
    }
    if (!stock || stock.status !== "LISTED" || document.hidden) return;
    const path = "intraday/" + encodeURIComponent(stock.symbol) + "/heartbeat";
    let version = "";
    async function beat() {
      const start = performance.now();
      try {
        const data = await request<{
          snapshot: Snapshot | null;
          error: boolean;
          source?: "tencent" | "local" | null;
          version: string;
          status?: FeedStatus;
        }>(path + "?version=" + version, "POST");
        if (id !== generation) return;
        version = data.version;
        if (data.snapshot) snapshot.value = data.snapshot;
        source.value =
          data.source ??
          (snapshot.value
            ? data.error || data.status?.state !== "ok"
              ? "retained"
              : "tencent"
            : null);
        feed.value = data.status;
      } catch {
        if (id === generation) {
          if (source.value === "tencent") source.value = "retained";
          feed.value = undefined;
        }
      }
      if (id === generation)
        timer = window.setTimeout(
          beat,
          Math.max(0, 1000 - (performance.now() - start)),
        );
    }
    void beat();
  }
  watch(() => quote.value?.symbol, resume);
  document.addEventListener("visibilitychange", resume);
  onUnmounted(() => {
    generation++;
    clearTimeout(timer);
    document.removeEventListener("visibilitychange", resume);
  });
  return { snapshot, source, feed };
}
