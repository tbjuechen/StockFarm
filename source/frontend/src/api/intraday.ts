import { onUnmounted, shallowRef, ref, watch, type Ref } from "vue";
import { request } from "./processes";
import type { Bar, Quote } from "./stocks";

export interface Snapshot {
  time: string;
  bar: Bar & { prev_close: number };
  points: {
    time: string;
    price: number;
    average: number | null;
    volume: number;
  }[];
}

export function useIntraday(quote: Ref<Quote | undefined>) {
  const snapshot = shallowRef<Snapshot>();
  const failed = ref(false);
  let timer: number,
    generation = 0;
  function resume() {
    const id = ++generation;
    clearTimeout(timer);
    const stock = quote.value;
    if (!stock || stock.status !== "LISTED" || document.hidden) return;
    const path = "intraday/" + encodeURIComponent(stock.symbol) + "/heartbeat";
    let version = "";
    async function beat() {
      const start = performance.now();
      try {
        const data = await request<{
          snapshot: Snapshot | null;
          error: boolean;
          version: string;
        }>(path + "?version=" + version, "POST");
        if (id !== generation) return;
        version = data.version;
        if (data.snapshot) snapshot.value = data.snapshot;
        failed.value = data.error;
      } catch {
        if (id === generation) failed.value = true;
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
  return { snapshot, failed };
}
