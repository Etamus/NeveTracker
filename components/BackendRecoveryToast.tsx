import { useEffect, useRef, useState } from "react";
import { CircleAlert, X } from "lucide-react";
import { apiAuthHeaders } from "../src/apiAuth";
import { getApiBaseUrl } from "./HeroSection/viewModel";

export default function BackendRecoveryToast({ canReconnect }: { canReconnect: boolean }) {
  const [offline, setOffline] = useState(false);
  const [dismissed, setDismissed] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [message, setMessage] = useState("");
  const lifetime = useRef<AbortController | null>(null);
  const requestedAt = useRef(0);

  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    let failures = 0;
    let timer: number;
    async function probe() {
      let online = false;
      try {
        const response = await fetch(`${getApiBaseUrl()}/`, {
          cache: "no-store", signal: AbortSignal.any([controller.signal, AbortSignal.timeout(4500)]),
        });
        online = response.ok && (await response.json()).status === "API Online";
      } catch { /* A failed probe is confirmed by the next one. */ }
      if (controller.signal.aborted) return;
      failures = online ? 0 : failures + 1;
      if (online) { requestedAt.current = 0; setOffline(false); setDismissed(false); setMessage(""); }
      else if (failures >= 2) {
        setOffline(true);
        if (requestedAt.current && Date.now() - requestedAt.current > 30_000) {
          requestedAt.current = 0;
          setMessage("A API ainda não respondeu. Verifique os logs backend.recovery no servidor.");
        }
      }
      timer = window.setTimeout(probe, online ? 10_000 : 2500);
    }
    void probe();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, []);

  async function reconnect() {
    const controller = lifetime.current;
    if (!canReconnect || !controller || retrying) return;
    setRetrying(true);
    try {
      const response = await fetch("/server-recovery", {
        method: "POST", headers: apiAuthHeaders(), redirect: "error",
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(12_000)]),
      });
      if (controller.signal.aborted) return;
      if (response.status === 401 || response.status === 403) {
        setMessage("É necessário entrar novamente como administrador.");
      } else {
        requestedAt.current = response.status === 202 ? Date.now() : 0;
        setMessage(response.status === 202 ? "Recuperação solicitada. Aguardando o backend responder."
          : "Verifique se o inicializador do NeveTracker está aberto no servidor.");
      }
    } catch {
      if (!controller.signal.aborted) setMessage("Verifique a conexão com o servidor e tente novamente.");
    } finally {
      if (!controller.signal.aborted) setRetrying(false);
    }
  }

  if (!offline || (!canReconnect && dismissed)) return null;
  return <aside className="extraction-job-card backend-recovery-toast" role="status" aria-live="polite">
    <strong className="backend-recovery-toast__title"><CircleAlert size={16} aria-hidden="true" />Backend indisponível</strong>
    {canReconnect ? <button type="button" className="button-secondary" disabled={retrying} onClick={reconnect}>
      {retrying ? "Reconectando…" : "Reconectar"}
    </button> : <button type="button" className="icon-only-button icon-button" aria-label="Fechar aviso" data-tooltip="Fechar aviso" onClick={() => setDismissed(true)}>
      <X size={16} aria-hidden="true" />
    </button>}
    {canReconnect && message && <p className="extraction-job-card__message">{message}</p>}
  </aside>;
}
