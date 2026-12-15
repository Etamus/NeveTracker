import { useCallback, useEffect, useRef, useState } from "react";
import type {
  ComparisonRow,
  Product,
  SearchResponse,
} from "../../models/product.model";
import { LOCAL_DATA_CHANGED } from "../../src/localData";
import { apiAuthHeaders } from "../../src/apiAuth";

export const getApiBaseUrl = () => {
  const configuredApiUrl =
    import.meta.env.VITE_API_URL || "http://127.0.0.1:8000";
  if (configuredApiUrl.startsWith("/") && !configuredApiUrl.startsWith("//")) {
    return configuredApiUrl.replace(/\/+$/, "");
  }
  const apiUrlWithProtocol = /^https?:\/\//i.test(configuredApiUrl)
    ? configuredApiUrl
    : `http://${configuredApiUrl}`;

  return apiUrlWithProtocol.replace(/\/+$/, "");
};

const useHeroSection = (postalCodes: string[], sessionKey: string) => {
  const [productName, setProductName] = useState("");
  const [products, setProducts] = useState<Product[]>([]);
  const [comparisonRows, setComparisonRows] = useState<ComparisonRow[]>([]);
  const [loading, setLoading] = useState(false);
  const [searchError, setSearchError] = useState("");
  const [databaseSearch, setDatabaseSearch] = useState<{ text: string; skus: string[] }>({ text: "", skus: [] });
  const [lastQuery, setLastQuery] = useState("");
  const [searchCleared, setSearchCleared] = useState(false);
  const request = useRef<AbortController | null>(null);
  const previousInput = useRef("");
  const clearSearch = useCallback(() => {
    request.current?.abort();
    request.current = null;
    setProducts([]); setComparisonRows([]);
    setDatabaseSearch(current => current.text || current.skus.length ? { text: "", skus: [] } : current);
    setLastQuery(""); setSearchError(""); setLoading(false);
  }, []);
  useEffect(() => { clearSearch(); }, [sessionKey, clearSearch]);
  useEffect(() => {
    if (!productName.trim()) {
      if (previousInput.current.trim()) setSearchCleared(true);
      clearSearch();
    } else setSearchCleared(false);
    previousInput.current = productName;
  }, [productName, clearSearch]);
  useEffect(() => () => request.current?.abort(), []);
  useEffect(()=>{
    const update=(event:Event)=>{const sku=(event as CustomEvent<{sku:string}>).detail?.sku;setProducts(rows=>rows.filter(row=>row.sku!==sku));setComparisonRows([]);};
    window.addEventListener(LOCAL_DATA_CHANGED,update);return()=>window.removeEventListener(LOCAL_DATA_CHANGED,update);
  },[]);

  const handleSearch = useCallback(async (selectedSkus: string[] = [], queryLabel?: string) => {
    const query = productName.trim();
    if (!query && !selectedSkus.length) return;

    setLoading(true);
    setSearchCleared(false);
    setSearchError("");
    setProducts([]);
    setComparisonRows([]);
    setLastQuery(queryLabel || query);

    const apiBase = getApiBaseUrl();
    const skus = [...new Set(selectedSkus.map((sku) => sku.trim().toUpperCase()).filter(Boolean))];
    setDatabaseSearch({ text: skus.length ? "" : query, skus });
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const requestSignal = () => AbortSignal.any([controller.signal, AbortSignal.timeout(45_000)]);

    try {
      const searchUrl = `${apiBase}/products/search?${new URLSearchParams([['q',query],['include_stores','false'],...postalCodes.map(code=>['postal_codes',code])])}`;
      let response = skus.length
        ? await fetch(`${apiBase}/products/search/batch?include_stores=false&navbar=true`, {
            signal: requestSignal(),
            method: "POST",
            headers: apiAuthHeaders({ "Content-Type": "application/json" }),
            body: JSON.stringify({
              skus,
              force_refresh: false,
              refresh_if_stale: false,
              local_only: true,
              postal_code: postalCodes[0] || '01001000',
              postal_codes: postalCodes,
              scope: "all",
            }),
          })
        : await fetch(searchUrl, { method: "POST", cache: "no-store", headers: apiAuthHeaders(), signal: requestSignal() });
      if (!skus.length && response.status === 405) {
        // A still-running older backend queues every authenticated admin GET.
        response = await fetch(searchUrl, { credentials: "omit", cache: "no-store", signal: requestSignal() });
        if (response.ok && !(await response.clone().json()).results?.length && apiAuthHeaders().has("Authorization")) {
          throw new Error("Nenhum resultado salvo. Reinicie o backend para habilitar a pesquisa rápida desta versão.");
        }
      }
      if (!response.ok) {
        const detail = await response.json().catch(() => null);
        throw new Error(response.status < 500 && typeof detail?.detail === "string"
          ? detail.detail : "Não foi possível carregar as ofertas. Tente novamente.");
      }

      let data = (await response.json()) as SearchResponse;
      if (controller.signal.aborted || request.current !== controller) return;
      const queued = data.lookup_ids || (data.lookup_id ? [data.lookup_id] : []);
      if (queued.length) {
        setProducts(data.results || []);
        setComparisonRows(data.comparison || []);
        setLastQuery(`${queryLabel || query} · Pesquisa rápida na fila`);
        const deadline = Date.now() + 120_000;
        while (Date.now() < deadline) {
          await new Promise(resolve => window.setTimeout(resolve, 1800));
          if (controller.signal.aborted) return;
          const poll = await fetch(`${apiBase}/products/search/lookups/poll`, {
            method: "POST", body: JSON.stringify(queued), signal: requestSignal(),
            headers: apiAuthHeaders({ "Content-Type": "application/json" }),
          });
          if (!poll.ok) {
            const detail = await poll.json().catch(() => null);
            throw new Error(detail?.detail || "Não foi possível acompanhar a pesquisa na fila.");
          }
          const result = await poll.json() as SearchResponse;
          if (!result.ready) continue;
          if (controller.signal.aborted) return;
          const useSaved = !result.results?.length && !!data.results?.length;
          data = useSaved ? { ...data, ready: true } : result;
          setLastQuery(useSaved ? `${queryLabel || query} · Últimos dados salvos` : queryLabel || query);
          break;
        }
        if (!data.ready) throw new Error("A coleta continua na fila. Você já pode fazer outra busca.");
      }
      const receivedProducts = data.results || [];
      const receivedComparison = data.comparison || [];

      setProducts(receivedProducts);
      setComparisonRows(receivedComparison);
    } catch (e) {
      if (controller.signal.aborted || request.current !== controller) return;
      console.error("Erro ao buscar dados:", e);
      setLastQuery(queryLabel || query);
      if (e instanceof DOMException && e.name === "TimeoutError") {
        setSearchError("O servidor demorou para responder. Tente a busca novamente.");
        return;
      }
      setSearchError(e instanceof Error && !(e instanceof TypeError) && !(e instanceof SyntaxError)
        ? e.message : "Não foi possível carregar as ofertas. Verifique a conexão e tente novamente.");
    } finally {
      if (request.current === controller) { request.current = null; setLoading(false); }
    }
  }, [productName, postalCodes]);

  return {
    productName,
    products,
    comparisonRows,
    loading,
    searchError,
    lastQuery,
    databaseSearch,
    searchCleared,
    setProductName,
    handleSearch,
  };
};

export default useHeroSection;
