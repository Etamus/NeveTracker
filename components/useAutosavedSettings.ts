import { useRef, useState } from "react";

/** Keep edits responsive while writing complete settings snapshots in order. */
export function useAutosavedSettings<T>(initial: T | (() => T), onError: (message: string) => void) {
  const [value, setValue] = useState<T>(initial);
  const [ready, setReady] = useState(false);
  const draft = useRef(value);
  const confirmed = useRef(value);
  const generation = useRef(0);
  const writes = useRef(Promise.resolve());
  const commit = (settings: T) => {
    draft.current = settings;
    setValue(settings);
  };

  const load = (read: () => Promise<T>) => {
    const revision = ++generation.current;
    setReady(false);
    writes.current = writes.current.then(async () => {
      if (revision !== generation.current) return;
      try {
        const settings = await read();
        if (revision !== generation.current) return;
        confirmed.current = settings;
        commit(settings);
        setReady(true);
      } catch (error) {
        if (revision === generation.current) onError(error instanceof Error ? error.message : "Não foi possível carregar as configurações.");
      }
    });
    return writes.current;
  };

  const change = (update: (previous: T) => T, persist: (settings: T) => Promise<T>) => {
    if (!ready) return;
    const settings = update(draft.current);
    const revision = ++generation.current;
    commit(settings);
    onError("");
    writes.current = writes.current.then(async () => {
      try {
        const saved = await persist(settings);
        confirmed.current = saved;
        if (revision === generation.current) commit(saved);
      } catch (error) {
        if (revision === generation.current) {
          commit(confirmed.current);
          onError(error instanceof Error ? error.message : "Não foi possível aplicar a alteração.");
        }
      }
    });
  };
  const saved = async () => { await writes.current; return confirmed.current; };
  return { value, ready, load, change, saved };
}
