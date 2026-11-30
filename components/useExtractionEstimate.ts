import { useEffect, useRef, useState } from "react";
import type { ExtractionJob } from "../models/product.model";

type Sample = { at: number; finished: number; checked: number };
const minute = 60_000;

function duration(ms: number) {
  const minutes = Math.max(1, ms < 10 * minute ? Math.ceil(ms / minute) : 5 * Math.round(ms / (5 * minute)));
  const hours = Math.floor(minutes / 60);
  return hours ? `${hours} h${minutes % 60 ? ` ${minutes % 60} min` : ""}` : `${minutes} min`;
}

export default function useExtractionEstimate(job: ExtractionJob, startedAt: number, disconnected: boolean) {
  const samples = useRef<Sample[]>([]);
  const [estimate, setEstimate] = useState("Tempo restante: calculando…");
  useEffect(() => {
    if (disconnected || job.status !== "running" || job.cancel_requested || job.waiting_access?.some(store => store.status === "waiting")) {
      samples.current = [];
      setEstimate("Tempo restante: indeterminado");
      return;
    }
    const now = Date.now();
    const elapsed = now - startedAt;
    const sample = { at: now, finished: job.processed_skus, checked: job.store_steps_done ?? 0 };
    const points = samples.current;
    if (!points.length || now - points[points.length - 1].at >= 20_000) points.push(sample);
    while (points.length > 1 && points[1].at < now - 20 * minute) points.shift();

    // Store visits are useful early, but may precede slow seller and delivery work.
    const useFinished = sample.finished >= 5;
    const done = useFinished ? sample.finished : sample.checked;
    const total = useFinished ? job.total_skus : job.store_steps_total ?? 0;
    if (!Number.isFinite(elapsed) || elapsed < 3 * minute || done < 5 || total <= done) {
      setEstimate("Tempo restante: calculando…");
      return;
    }
    const remaining = total - done;
    let rate = done / elapsed;
    const first = points[0];
    const window = now - first.at;
    if (window >= 5 * minute) {
      const advance = done - (useFinished ? first.finished : first.checked);
      if (advance <= 0) {
        setEstimate("Tempo restante: recalculando…");
        return;
      }
      // Blend recent and whole-run throughput for one estimate.
      rate = (rate + advance / window) / 2;
    }
    setEstimate(`Tempo restante: ${duration(remaining / rate)}`);
  }, [job, startedAt, disconnected]);
  return estimate;
}
