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

export function useIntraday(quote: Ref<Quote | undefined>) {
  const snapshot = shallowRef<Snapshot>();
  const source = ref<"local" | "retained" | null>(null);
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
    }
    if (!stock || stock.status !== "LISTED" || document.hidden) return;
    const path = "intraday/" + encodeURIComponent(stock.symbol) + "/heartbeat";
    let version = "", failures = 0;
    async function beat() {
      const start = performance.now();
      try {
        const data = await request<{
          snapshot: Snapshot | null;
          version: string;
        }>(path + "?version=" + version, "POST", undefined, { timeout: 5000 });
        if (id !== generation) return;
        failures = 0;
        version = data.version;
        if (data.snapshot) snapshot.value = data.snapshot;
        source.value = version ? "local" : null;
        if (!version) snapshot.value = undefined;
      } catch {
        failures++;
        if (id === generation && snapshot.value) source.value = "retained";
      }
      if (id === generation)
        timer = window.setTimeout(
          beat,
          Math.max(0, Math.min(30000, 1000 * 2 ** Math.min(failures, 5)) - (performance.now() - start)),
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
  return { snapshot, source };
}
