import OrbitingSpheres from "./OrbitingSpheres";
import { useEffect, useRef, useState } from "react";
import { ExternalLink } from "lucide-react";
import { getApiBaseUrl } from "./HeroSection/viewModel";
import { apiAuthHeaders } from "../src/apiAuth";
import { StyledSelect } from "./StyledSelect";

type Store = "mercado_livre" | "shopee";
type Location = "server" | "deusm2";
type AccountStatus = { status: string; message: string; enabled?: boolean; location?: Location; intervention?: { sku: string; reason: string } | null };

export default function BrowserAccountConnection({ store, active }: { store: Store; active: boolean }) {
  const [account, setAccount] = useState<AccountStatus>({ status: "loading", message: "" });
  const [busy, setBusy] = useState(false);
  const [requestError, setRequestError] = useState("");
  const visible = useRef(active);
  const changing = useRef(false);
  const version = useRef(0);
  useEffect(() => { visible.current = active; }, [active]);
  const label = store === "shopee" ? "Shopee" : "Mercado Livre";
  useEffect(() => {
    const controller = new AbortController();
    let timer: number | undefined;
    const load = async (initial = false) => {
      const observedVersion = version.current;
      try {
        if ((!initial && !visible.current) || changing.current) return;
        const response = await fetch(`${getApiBaseUrl()}/integrations/accounts/${store}`, { headers: apiAuthHeaders(), signal: controller.signal });
        const data = await response.json() as AccountStatus;
        if (!response.ok) throw new Error("Não foi possível consultar a conta.");
        if (!controller.signal.aborted && observedVersion === version.current) setAccount(data);
      } catch {
        if (!controller.signal.aborted && observedVersion === version.current) setAccount((current) => ({ ...current, status: "error", message: "Não foi possível consultar a conta. Tente novamente." }));
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(() => void load(), 2000);
      }
    };
    void load(true);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [store]);
  const action = async (type: "connect" | "confirm") => {
    version.current++;
    changing.current = true;
    setRequestError("");
    setBusy(true);
    try {
      const response = await fetch(`${getApiBaseUrl()}/integrations/accounts/${store}/${type}`, { method: "POST", headers: apiAuthHeaders() });
      const data = await response.json() as AccountStatus & { detail?: string };
      if (!response.ok) throw new Error(data.detail || "Não foi possível conectar a conta.");
      setAccount((current) => ({ ...current, ...data }));
    } catch (reason) { setRequestError(reason instanceof Error ? reason.message : "Falha ao conectar a conta."); }
    finally { changing.current = false; setBusy(false); }
  };
  const configure = async (change: { enabled: boolean } | { location: Location }) => {
    version.current++;
    changing.current = true;
    setRequestError("");
    setBusy(true);
    try {
      const suffix = "location" in change ? "/location" : "";
      const response = await fetch(`${getApiBaseUrl()}/integrations/accounts/${store}${suffix}`, { method: "PUT", headers: apiAuthHeaders({ "Content-Type": "application/json" }), body: JSON.stringify(change) });
      const data = await response.json() as AccountStatus & { detail?: string };
      if (!response.ok) throw new Error(data.detail || "Não foi possível alterar o uso da conta.");
      setAccount(data);
    } catch (reason) { setRequestError(reason instanceof Error ? reason.message : "Falha ao salvar."); }
    finally { changing.current = false; setBusy(false); }
  };
  const waiting = account.status === "opening" || account.status === "waiting";
  return <div hidden={!active} className="integration-provider integration-provider--store integration-provider--browser">
    <div className="integration-provider__head"><div><div className="integration-provider__title"><strong>{label}</strong></div><span>Conta do navegador para coleta de anúncios e cotações.</span></div>
      {account.enabled === undefined ? (
        account.status === "loading" && <span role="status" aria-label="Carregando estado da conta"><OrbitingSpheres size={17} /></span>
      ) : (
        <label className="schedule-toggle">
          <input type="checkbox" aria-label={`Usar conta do ${label}`} checked={account.enabled} disabled={busy} onChange={(event) => void configure({ enabled: event.target.checked })} />
          <span className="schedule-toggle__track" aria-hidden="true"><span className="schedule-toggle__thumb" /></span>
        </label>
      )}
    </div>
    <div className="integration-config"><section className="integration-config-section">
    <div className="integration-config-section__head"><strong>Local de execução do navegador</strong></div>
    <StyledSelect<Location> ariaLabel="Local de execução do navegador" value={account.location || "server"} disabled={busy || waiting || !account.location}
      options={[{ value: "server", label: "Sessão do servidor (padrão)" }, { value: "deusm2", label: "Sessão de DEUSM2 na VM" }]}
      onChange={(location) => void configure({ location })} />
    <div className="integration-account-actions">
      <button type="button" className="button-secondary" onClick={() => void action("connect")} disabled={busy || waiting || !account.enabled}>
        {account.status === "opening" ? <OrbitingSpheres size={15} className="animate-spin" /> : <ExternalLink size={15} />}
        {account.intervention ? "Abrir loja" : account.status === "saved" || account.status === "connected" ? "Entrar novamente" : "Conectar conta"}
      </button>
      {(waiting || account.intervention) && <button type="button" className="button-primary" onClick={() => void action("confirm")} disabled={busy || !account.enabled || account.status === "opening"}>Já corrigi</button>}
    </div>
    </section></div>
    {(requestError || account.message) && <p className="integration-browser-status" role="status">{requestError || account.message}</p>}
  </div>;
}
