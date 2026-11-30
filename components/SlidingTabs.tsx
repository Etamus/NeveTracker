import { scrollbarInset } from "./scrollbarInset";
import { useFilterExpansion } from "../src/useFilterExpansion";
import { lazy, Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { LOCAL_DATA_CHANGED } from "../src/localData";
import { createPortal } from "react-dom";
import type { ReactNode } from "react";
import {
  ArrowLeft,
  ArrowUpDown,
  BarChart3,
  Boxes,
  Building2,
  Check,
  CheckCircle2,
  ChevronDown,
  ExternalLink,
  Funnel,
  ImageIcon,
  PackageOpen,
  Search,
  Store,
  TrendingDown,
  RefreshCw,
  FileSpreadsheet,
  X,
} from "lucide-react";
import type { ComparisonRow, Product } from "../models/product.model";
import PaginationFooter from "./PaginationFooter";
import DatePeriodSelect from "./DatePeriodSelect";
import OrbitingSpheres from "./OrbitingSpheres";
import { useAnchoredPopover } from "./useAnchoredPopover";
import { downloadExcel } from "../src/download";
import { apiAuthHeaders } from "../src/apiAuth";
import { getApiBaseUrl } from "./HeroSection/viewModel";
import { canonicalStoreLabel, offerIsAvailable, offerSellerKey } from "../src/offerAvailability";
import { formatDeliveryRange } from "../src/deliveryRange";
import {
  createCompactFormatter,
  createCurrencyFormatter,
  getInterfacePreferences,
  INTERFACE_PREFERENCES_EVENT,
  STORE_OPTIONS,
  type InterfacePreferences,
} from "../src/preferences";

interface SlidingTabsProps {
  isAuthenticated?: boolean;
  activeTab: number;
  onTabChange: (tab: number) => void;
  analyticsMode: AnalyticsView;
  selectedRow: ComparisonRow | null;
  setSelectedRow: (row: ComparisonRow | null) => void;
  loading: boolean;
  products: Product[];
  comparisonRows: ComparisonRow[];
  lastQuery: string;
  databaseSearch: { text: string; skus: string[] };
  searchCleared?: boolean;
  searchPostals?: string[];
  searchFailure?: ReactNode;
  analyticsMap?: (stores: string[]) => ReactNode;
  analyticsReport?: (mode: "comparison" | "history", stores: string[], brands: string[], controls: {dateFrom:string;dateTo:string;search:string;actionsContainer:HTMLElement|null}) => ReactNode;
  onRefresh?: () => void;
}

type SortOrder = "stores_desc" | "price_asc" | "price_desc";
type DateRange = "all" | { from: string; to: string };
type StoreRankingState = { row: ComparisonRow; anchor: HTMLElement };

export type AnalyticsView = "overview" | "comparison" | "history";

const PriceChart = lazy(() => import("./PriceChart").then((module) => ({ default: module.PriceChart })));
const AnalyticsSpreadsheet = lazy(() => import("./AnalyticsSpreadsheet"));
const OFFER_PAGE_SIZE = 5;
const CATALOG_PAGE_SIZE = 12;
const BRAND_FILTERS = ["Consul", "Brastemp", "Whirlpool", "Electrolux", "Midea"];
const STORE_FILTERS = STORE_OPTIONS;
const PRODUCT_STOP_WORDS = new Set([
  "a", "as", "com", "da", "de", "do", "dos", "e", "em", "na", "no", "os", "para", "por",
]);
const STORE_WORDS = new Set([
  "amazon", "click", "comclick", "dufrio", "duofrio", "friolar", "gold", "leroy", "magalu",
  "magazine", "mercado", "livre", "meli", "mg", "mota", "parts", "refrigeracao", "service", "shopee",
]);
const ACCESSORY_TERMS = new Set([
  "adaptador", "adesivo", "borracha", "bolsa", "cabo", "capa", "carregador", "case", "capacitor",
  "componentes", "controle", "estojo", "filtro", "fonte", "gaveta", "grade", "kit", "lampada",
  "mangueira", "motor", "painel", "pelicula", "peca", "pecas", "placa", "prateleira", "refil",
  "resistencia", "sensor", "suporte", "tampa", "termostato", "ventilador", "ventoinha", "vidro",
]);
const KNOWN_BRANDS = new Set([
  "apple", "brastemp", "consul", "continental", "electrolux", "elgin", "fast", "fischer", "hisense",
  "hq", "lg", "midea", "panasonic", "philco", "samsung", "shop", "whirlpool",
]);

const sortOptions: Array<{ value: SortOrder; label: string }> = [
  { value: "stores_desc", label: "Mais lojas" },
  { value: "price_asc", label: "Menor preço" },
  { value: "price_desc", label: "Maior preço" },
];

const offerDataOptions = [
  "Frete grátis",
  "Frete informado",
  "Lead time informado",
  "Pagamento a prazo",
];

type CurrencyLabel = (value: number | null | undefined) => string;

const truncateText = (value: string, maxLength = 28) =>
  value.length > maxLength ? `${value.slice(0, maxLength - 3).trimEnd()}...` : value;

const normalize = (value?: string | null) =>
  (value || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/\bbrastem\b/g, "brastemp");

const normalizeProductUnits = (name: string) =>
  normalize(name)
    .replace(/frostfree/g, "frost free")
    .replace(/(\d+)\s*(btus?|btu)\b/g, "$1btu")
    .replace(/(\d+)\s*(litros?|lts?|lt|l)\b/g, "$1l")
    .replace(/(\d+)\s*(volts?|volt|v)\b/g, "$1v")
    .replace(/(\d+)\s*(polegadas?|pol)\b/g, "$1pol")
    .replace(/(\d+)\s*(quilos?|kg)\b/g, "$1kg")
    .replace(/(\d+)\s*(gb|tb|ml|w)\b/g, "$1$2");

const productTokens = (name: string) => {
  const tokens = new Set(
    normalizeProductUnits(name)
      .match(/[a-z0-9]+/g)
      ?.filter(
        (token) =>
          token.length > 1 &&
          !PRODUCT_STOP_WORDS.has(token) &&
          !STORE_WORDS.has(token),
      ) || [],
  );

  if (tokens.has("geladeira") || tokens.has("geladeiras")) {
    tokens.add("geladeira");
    tokens.add("refrigerador");
  }
  if (tokens.has("refrigerador") || tokens.has("refrigeradores")) {
    tokens.add("geladeira");
    tokens.add("refrigerador");
  }
  return tokens;
};

const specTokens = (tokens: Set<string>) =>
  new Set([...tokens].filter((token) => /\d/.test(token)));
const brandTokens = (tokens: Set<string>) =>
  new Set([...tokens].filter((token) => KNOWN_BRANDS.has(token)));
const modelTokens = (tokens: Set<string>) =>
  new Set([...tokens].filter((token) => /[a-z]+\d|\d+[a-z]+/.test(token)));
const hasAccessoryToken = (tokens: Set<string>) =>
  [...tokens].some((token) => ACCESSORY_TERMS.has(token));

const sameProduct = (clusterTokens: Set<string>, itemTokens: Set<string>) => {
  if (!clusterTokens.size || !itemTokens.size) return false;
  if (hasAccessoryToken(clusterTokens) !== hasAccessoryToken(itemTokens)) return false;

  const clusterBrands = brandTokens(clusterTokens);
  const itemBrands = brandTokens(itemTokens);
  if (
    clusterBrands.size > 0 &&
    itemBrands.size > 0 &&
    ![...clusterBrands].some((token) => itemBrands.has(token))
  ) return false;

  const clusterModels = modelTokens(clusterTokens);
  const itemModels = modelTokens(itemTokens);
  if (
    clusterModels.size > 0 &&
    itemModels.size > 0 &&
    ![...clusterModels].some((token) => itemModels.has(token))
  ) return false;

  const clusterSpecs = specTokens(clusterTokens);
  const itemSpecs = specTokens(itemTokens);
  const bothHaveSpecs = clusterSpecs.size > 0 && itemSpecs.size > 0;
  if (bothHaveSpecs && ![...clusterSpecs].some((token) => itemSpecs.has(token))) return false;

  const shared = [...clusterTokens].filter((token) => itemTokens.has(token));
  const sharedNumbers = shared.filter((token) => /\d/.test(token));
  const unionScore = shared.length / Math.max(1, Math.max(clusterTokens.size, itemTokens.size));
  const containmentScore = shared.length / Math.max(1, Math.min(clusterTokens.size, itemTokens.size));

  return shared.length >= 3 && (
    unionScore >= 0.52 ||
    containmentScore >= 0.66 ||
    (sharedNumbers.length > 0 && containmentScore >= 0.55) ||
    (bothHaveSpecs && sharedNumbers.length > 0 && unionScore >= 0.42)
  );
};

const escapeRegExp = (value: string) =>
  value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

const detectBrandInText = (value?: string | null) => {
  if (/\bbrastem\b/i.test(value || "")) return "Brastemp";
  const text = normalize(value);
  const match = brandPattern.exec(text);
  return match ? brandLabels.get(match[0]) || null : null;
};

const brandLabels = new Map(BRAND_FILTERS.map((brand) => [normalize(brand), brand]));
const brandPattern = new RegExp(`\\b(?:${[...brandLabels.keys()].map(escapeRegExp).join("|")})\\b`);
export const detectProductBrand = (product: Pick<Product, "name" | "brand">) =>
  detectBrandInText(product.name) || detectBrandInText(product.brand);

const getRowBrand = (row: ComparisonRow) => {
  for (const offer of row.offers) {
    const brand = detectProductBrand(offer);
    if (brand) return brand;
  }
  return detectBrandInText(row.name) || "—";
};

const productMatchesBrand = (product: Product, selectedBrands: string[]) =>
  selectedBrands.length === 0 || selectedBrands.includes(detectProductBrand(product) || "");

const productMatchesStore = (product: Product, selectedStores: string[]) => {
  if (selectedStores.length === 0) return true;
  const canonical = canonicalStoreLabel(product.source || "");
  if (canonical) return selectedStores.includes(canonical);
  let host = "";
  try { host = new URL(product.url).hostname.toLowerCase().replace(/[^a-z0-9]/g, ""); } catch { /* Legacy offers can lack a valid URL. */ }
  return selectedStores.some((store) => {
    const filter = STORE_FILTERS.find((item) => item.label === store);
    return (filter?.aliases || [store]).some((alias) => {
      const token = normalize(alias).replace(/[^a-z0-9]/g, "");
      return token.length >= 4 && host.includes(token) || !host && normalize(product.store) === normalize(alias);
    });
  });
};

const getRowImage = (row: ComparisonRow) =>
  row.offers.find((offer) => offer.image_url)?.image_url || null;

const bestOffersByStore = (offers: Product[]) => {
  const stores = new Map<string, Product>();

  offers.forEach((offer) => {
    const key = offerSellerKey(offer);
    const current = stores.get(key);
    if (!current || (offer.current_price ?? Infinity) < (current.current_price ?? Infinity)) {
      stores.set(key, offer);
    }
  });

  return [...stores.values()].sort((a, b) => (a.current_price ?? Infinity) - (b.current_price ?? Infinity));
};

const roundCurrency = (value: number) => Math.round(value * 100) / 100;

const rebuildRowWithOffers = (
  row: ComparisonRow,
  offers: Product[],
): ComparisonRow | null => {
  const validOffers = offers
    .filter((offer) => offerIsAvailable(offer) && Number.isFinite(Number(offer.current_price)) && Number(offer.current_price) > 0);

  if (!validOffers.length) return null;

  const storeOffers = bestOffersByStore(validOffers);
  const cheapest = storeOffers[0];
  const pma = storeOffers.reduce((total, offer) => total + Number(offer.current_price), 0) / storeOffers.length;
  const differenceValue = Number(cheapest.current_price) - pma;
  const differencePercent = pma > 0 ? Math.abs(differenceValue) / pma * 100 : 0;

  return {
    ...row,
    name: cheapest.name,
    sku: row.sku || cheapest.sku,
    description: row.description || cheapest.description,
    subfamily: row.subfamily || cheapest.subfamily,
    sku_category: row.sku_category || cheapest.sku_category,
    cluster: row.cluster || cheapest.cluster,
    market_type: row.market_type || cheapest.market_type,
    store_count: storeOffers.length,
    offer_count: validOffers.length,
    pma: roundCurrency(pma),
    cheapest_price: Number(cheapest.current_price),
    cheapest_store: cheapest.store,
    cheapest_url: cheapest.url,
    difference_value: roundCurrency(differenceValue),
    difference_percent: roundCurrency(differencePercent),
    offers: [...storeOffers, ...offers.filter((offer) => !offerIsAvailable(offer))],
  };
};

const splitRowsByBrand = (rows: ComparisonRow[]) =>
  rows.flatMap((row) => {
    const offers = row.offers || [];
    if (!offers.length) return [row];

    const offersByBrand = new Map<string, Product[]>();
    offers.forEach((offer) => {
      const brand = detectProductBrand(offer) || "Sem marca";
      const group = offersByBrand.get(brand);
      if (group) group.push(offer);
      else offersByBrand.set(brand, [offer]);
    });

    if (offersByBrand.size <= 1) return [row];

    return [...offersByBrand.values()]
      .map((brandOffers, index) =>
        rebuildRowWithOffers({ ...row, id: row.id * 100 + index + 1 }, brandOffers),
      )
      .filter((brandRow): brandRow is ComparisonRow => Boolean(brandRow));
  });

const buildRowFromOffers = (offers: Product[], id: number): ComparisonRow | null => {
  const first = offers[0];
  if (!first) return null;
  return rebuildRowWithOffers(
    {
      id,
      name: first.name,
      sku: first.sku,
      store_count: 0,
      offer_count: 0,
      pma: 0,
      cheapest_price: 0,
      cheapest_store: "",
      cheapest_url: "",
      difference_value: 0,
      difference_percent: 0,
      offers: [],
    },
    offers,
  );
};

const buildComparisonRows = (products: Product[]) => {
  const clusters: Array<{ tokens: Set<string>; offers: Product[] }> = [];

  products.forEach((product) => {
    const itemTokens = productTokens(product.name);
    const targetCluster = clusters.find((cluster) => sameProduct(cluster.tokens, itemTokens));

    if (targetCluster) {
      itemTokens.forEach((token) => targetCluster.tokens.add(token));
      targetCluster.offers.push(product);
      return;
    }

    clusters.push({ tokens: itemTokens, offers: [product] });
  });

  return clusters
    .map((cluster, index) => buildRowFromOffers(cluster.offers, index + 1))
    .filter((row): row is ComparisonRow => Boolean(row))
    .sort(
      (a, b) =>
        b.store_count - a.store_count ||
        b.offer_count - a.offer_count ||
        a.cheapest_price - b.cheapest_price,
    );
};

const displayDate = new Intl.DateTimeFormat("pt-BR", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
const localDay = new Intl.DateTimeFormat("en-CA", { timeZone: "America/Sao_Paulo", year: "numeric", month: "2-digit", day: "2-digit" });
const formatDate = (value?: string) => {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return displayDate.format(date);
};

const productMatchesDate = (product: Product, dateRange: DateRange) => {
  if (dateRange === "all") return true;
  const updatedAt = new Date(/Z|[+-]\d\d:\d\d$/.test(product.last_update) ? product.last_update : `${product.last_update}Z`);
  if (Number.isNaN(updatedAt.getTime())) return false;

  const day = localDay.format(updatedAt);
  return (!dateRange.from || day >= dateRange.from) && (!dateRange.to || day <= dateRange.to);
};

const productMatchesMetadata = (
  product: Product,
  selectedSubfamilies: string[],
  selectedCategories: string[],
  selectedClusters: string[],
  selectedMarkets: string[],
) => (
  (selectedSubfamilies.length === 0 || selectedSubfamilies.includes(product.subfamily || "")) &&
  (selectedCategories.length === 0 || selectedCategories.includes(product.sku_category || "")) &&
  (selectedClusters.length === 0 || selectedClusters.includes(product.cluster || "")) &&
  (selectedMarkets.length === 0 || selectedMarkets.includes(product.market_type || ""))
);

const productMatchesOfferData = (product: Product, selectedData: string[]) =>
  selectedData.every((filter) => {
    if (filter === "Frete grátis") return product.shipping_cost === 0;
    if (filter === "Frete informado") return product.shipping_cost !== null && product.shipping_cost !== undefined;
    if (filter === "Lead time informado") {
      return (
        (product.delivery_min_days !== null && product.delivery_min_days !== undefined) ||
        (product.delivery_max_days !== null && product.delivery_max_days !== undefined)
      );
    }
    if (filter === "Pagamento a prazo") return Number(product.installment_price) > 0;
    return true;
  });

const paymentLabel = (offer: Product, formatCurrency: CurrencyLabel) => {
  if (offer.current_price == null) return "Preço não informado";
  const cash = offer.cash_price ?? offer.current_price ?? 0;
  if (offer.installment_price && offer.installment_price > cash) {
    return `À vista · +${formatCurrency(offer.installment_price - cash)} a prazo`;
  }
  return "À vista";
};

const shippingLabel = (offer: Product, formatCurrency: CurrencyLabel) =>
  offer.shipping_cost === 0
    ? "Frete grátis"
    : offer.shipping_cost != null
      ? `Frete ${formatCurrency(offer.shipping_cost)}`
      : "Frete não informado";

const leadTimeLabel = (offer: Product) => {
  return formatDeliveryRange(offer, "Prazo não informado");
};

const analyticsShippingLabel = (offer: Product, formatCurrency: CurrencyLabel) => {
  if (offer.shipping_cost == null) return "";
  return `Frete: ${formatCurrency(offer.shipping_cost)}`;
};

const analyticsLeadTimeLabel = (offer: Product) =>
  offer.delivery_min_days == null && offer.delivery_max_days == null ? "" : leadTimeLabel(offer);

const tableShippingLabel = (offer: Product | undefined, formatCurrency: CurrencyLabel) => {
  if (offer?.shipping_cost == null) return "Não informado";
  return offer.shipping_cost === 0 ? "Grátis" : formatCurrency(offer.shipping_cost);
};

const tableLeadTimeLabel = (offer?: Product) => {
  const label = offer ? formatDeliveryRange(offer) : "Não informado";
  const note = " (tipo não informado)";
  return label.endsWith(note) ? <>{label.slice(0, -note.length)}<br />{note.trim()}</> : label;
};

const installmentDetails = (offers: Product[]) => {
  const offer = offers
    .filter((item) => Number(item.installment_price) > 0)
    .sort((left, right) => Number(left.installment_price) - Number(right.installment_price))[0];
  if (!offer?.installment_price) return null;
  const cashPrice = offer.cash_price ?? offer.current_price ?? 0;
  const difference = offer.payment_difference ?? Math.max(0, offer.installment_price - cashPrice);
  return { price: offer.installment_price, difference };
};

const initials = (name: string) =>
  name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((word) => word[0])
    .join("")
    .toUpperCase();

const StoreMarks = ({ offers }: { offers: Product[] }) => {
  const ranked = bestOffersByStore(offers);
  const stores = ranked.slice(0, 4);
  const remaining = ranked.length - stores.length;

  return (
    <div className="store-marks flex items-center justify-center">
      {stores.map((offer, index) => (
        <span
          key={offer.store}
          data-tooltip={offer.store}
          className="store-mark"
          style={{ zIndex: stores.length - index }}
        >
          {initials(offer.store)}
        </span>
      ))}
      {remaining > 0 && <span className="store-mark store-mark--more">+{remaining}</span>}
    </div>
  );
};

const StoreRankingPreview = ({
  row,
  anchor,
  formatCurrency,
}: StoreRankingState & { formatCurrency: CurrencyLabel }) => {
  const panelRef = useRef<HTMLDivElement>(null);
  const offers = bestOffersByStore(row.offers || []).slice(0, 10);

  useLayoutEffect(() => {
    const panel = panelRef.current;
    if (!panel) return;
    const scrollRegion = anchor.closest(".paginated-list");
    const position = () => {
      const rect = anchor.getBoundingClientRect();
      const region = scrollRegion?.getBoundingClientRect();
      if (!anchor.isConnected || (region && (rect.bottom <= region.top || rect.top >= region.bottom))) {
        panel.style.visibility = "hidden";
        return;
      }
      const zoom = panel.currentCSSZoom || 1;
      const gap = 6;
      const margin = 8;
      const below = window.innerHeight - rect.bottom - gap - margin;
      const above = rect.top - gap - margin;
      const naturalHeight = panel.scrollHeight * zoom + 2;
      const openBelow = below >= naturalHeight || below >= above;
      panel.style.maxHeight = `${Math.max(0, openBelow ? below : above) / zoom}px`;
      const panelBox = panel.getBoundingClientRect();
      const left = Math.min(window.innerWidth - margin - panelBox.width,
        Math.max(margin, rect.left + (rect.width - panelBox.width) / 2));
      panel.style.left = `${left / zoom}px`;
      panel.style.top = `${(openBelow ? rect.bottom + gap : rect.top - gap - panelBox.height) / zoom}px`;
      panel.style.visibility = "visible";
    };
    position();
    window.addEventListener("resize", position);
    window.addEventListener("scroll", position, true);
    return () => {
      window.removeEventListener("resize", position);
      window.removeEventListener("scroll", position, true);
    };
  }, [anchor, row]);

  if (!offers.length) return null;

  return (
    <div ref={panelRef} className="store-ranking-popover">
      <div className="store-ranking-popover__header">
        <span>Ranking</span>
        <span>{offers.length} resultados</span>
      </div>
      {offers.map((offer, index) => (
        <div key={`${offer.store}-${offer.url}`} className="store-ranking-popover__row">
          <span className="store-ranking-popover__position">{String(index + 1).padStart(2, "0")}</span>
          <span className="min-w-0 flex-1 truncate" data-tooltip={`${offer.store} · ${offer.source || offer.store}`}>{offer.store}{offer.source && offer.source !== offer.store ? ` · ${offer.source}` : ""}</span>
          <strong>{(offerIsAvailable(offer) ? formatCurrency(offer.current_price) : "Sem estoque")}</strong>{!offerIsAvailable(offer) && <small>Sem estoque</small>}
        </div>
      ))}
    </div>
  );
};

const EmptyState = ({ searched, fillPanel = false }: { searched: boolean; fillPanel?: boolean }) => (
  <div className={`flex flex-col items-center px-6 text-center ${fillPanel ? "min-h-0 flex-1 justify-center-safe overflow-y-auto py-4" : "min-h-[410px] justify-center"}`}>
    <span className="flex h-12 w-12 items-center justify-center rounded-lg border border-[var(--border)] bg-[var(--surface-subtle)] text-[var(--muted)]">
      <PackageOpen size={22} />
    </span>
    <h3 className="mt-4 text-sm font-semibold text-[var(--foreground)]">
      {searched ? "Nenhum resultado encontrado" : "Nenhum SKU pesquisado"}
    </h3>
    <p className="mt-1 max-w-sm text-xs leading-5 text-[var(--muted)]">
      {searched
        ? "Revise os filtros aplicados ou faça uma nova busca no campo superior."
        : "Pesquise um produto, modelo ou SKU para comparar ofertas entre as lojas monitoradas."}
    </p>
  </div>
);

const LoadingState = () => (
  <div className="overflow-hidden rounded-lg border border-[var(--border)] bg-[var(--surface)]">
    <div className="flex h-16 items-center gap-3 border-b border-[var(--border)] px-5">
      <div className="skeleton h-9 w-64" />
      <div className="ml-auto skeleton h-9 w-28" />
      <div className="skeleton h-9 w-32" />
    </div>
    <div className="divide-y divide-[var(--border)]">
      {Array.from({ length: 8 }, (_, index) => (
        <div key={index} className="flex h-[74px] items-center gap-4 px-5">
          <div className="skeleton h-10 w-10 shrink-0" />
          <div className="min-w-0 flex-1">
            <div className="skeleton h-3.5 w-[min(360px,70%)]" />
            <div className="mt-2 skeleton h-3 w-28" />
          </div>
          <div className="skeleton hidden h-4 w-20 md:block" />
          <div className="skeleton hidden h-8 w-28 lg:block" />
        </div>
      ))}
    </div>
  </div>
);

export default function SlidingTabs({
  activeTab,
  analyticsMode,
  selectedRow,
  setSelectedRow,
  onTabChange,
  loading,
  products,
  comparisonRows,
  lastQuery,
  databaseSearch,
  searchCleared = false,
  searchPostals,
  searchFailure,
  analyticsMap,
  analyticsReport,
  onRefresh,
  isAuthenticated = true,
}: SlidingTabsProps) {
  const [resultSearch, setResultSearch] = useState("");
  const [sortOrder, setSortOrder] = useState<SortOrder>("stores_desc");
  const [selectedBrands, setSelectedBrands] = useState<string[]>([]);
  const [selectedStores, setSelectedStores] = useState<string[]>([]);
  const showingReport = activeTab === 2 && analyticsMode !== "overview";
  const [reportActions,setReportActions]=useState<HTMLDivElement|null>(null);
  const [exportingOverview,setExportingOverview]=useState(false);
  const [overviewExportError,setOverviewExportError]=useState("");
  const [selectedSubfamilies, setSelectedSubfamilies] = useState<string[]>([]);
  const [selectedCategories, setSelectedCategories] = useState<string[]>([]);
  const [selectedClusters, setSelectedClusters] = useState<string[]>([]);
  const [selectedMarkets, setSelectedMarkets] = useState<string[]>([]);
  const [selectedOfferData, setSelectedOfferData] = useState<string[]>([]);
  const [dateRange, setDateRange] = useState<DateRange>("all");
  const [priceRange, setPriceRange] = useState<[number, number]>([0, 0]);
  const [filterOpen, setFilterOpen] = useState(false);
  const [sortOpen, setSortOpen] = useState(false);
  const [openFilterGroups, setOpenFilterGroups] = useFilterExpansion("pesquisa", {
    price: false,
    brands: false,
    stores: false,
    subfamilies: false,
    categories: false,
    clusters: false,
    markets: false,
    offerData: false,
  });
  const [offerPage, setOfferPage] = useState(1);
  const [catalogPage, setCatalogPage] = useState(1);
  useEffect(()=>{const update=()=>setSelectedRow(null);window.addEventListener(LOCAL_DATA_CHANGED,update);return()=>window.removeEventListener(LOCAL_DATA_CHANGED,update);},[setSelectedRow]);
  const [hoveredStoreRanking, setHoveredStoreRanking] = useState<StoreRankingState | null>(null);
  const [interfacePreferences, setInterfacePreferences] = useState<InterfacePreferences>(getInterfacePreferences);
  const filterControlRef = useRef<HTMLDivElement>(null);
  const filterButton = useRef<HTMLButtonElement>(null);
  const filterMenu = useRef<HTMLDivElement>(null);
  const showSelectedAnalytics = selectedRow && (activeTab === 2 || (!isAuthenticated && activeTab === 0));
  const showToolbar = activeTab !== 3 && (!loading || activeTab === 2) && !showSelectedAnalytics;
  useAnchoredPopover(filterOpen && showToolbar, filterButton, filterMenu);
  const sortControlRef = useRef<HTMLDivElement>(null);
  const sortButton = useRef<HTMLButtonElement>(null);
  const sortMenu = useRef<HTMLDivElement>(null);
  useAnchoredPopover(sortOpen && showToolbar && !showingReport, sortButton, sortMenu);

  const rows = useMemo(() => {
    const sourceRows = comparisonRows.length
      ? comparisonRows
      : buildComparisonRows(products);
    return splitRowsByBrand(sourceRows);
  }, [comparisonRows, products]);

  const marketProducts = useMemo(() => {
    if (products.length) return products;
    const byUrl = new Map<string, Product>();
    rows.flatMap((row) => row.offers).forEach((product) => byUrl.set(product.url, product));
    return [...byUrl.values()];
  }, [products, rows]);

  const brands = BRAND_FILTERS;
  const stores = useMemo(() => {
    const labels = new Set(STORE_FILTERS.map((store) => store.label));
    marketProducts.forEach((product) => labels.add(product.source || product.store));
    return [...labels];
  }, [marketProducts]);
  const metadataOptions = useMemo(() => {
    const unique = (field: keyof Product) => [...new Set(
      marketProducts
        .map((product) => product[field])
        .filter((value): value is string => typeof value === "string" && Boolean(value.trim())),
    )].sort((left, right) => left.localeCompare(right, "pt-BR"));

    return {
      subfamilies: unique("subfamily"),
      categories: unique("sku_category"),
      clusters: unique("cluster"),
      markets: ["Cativo", "Competitivo"],
    };
  }, [marketProducts]);
  const priceBounds = useMemo(() => {
    let min = Infinity, max = 0;
    for (const product of marketProducts) {
      const price = Number(product.current_price);
      if (!Number.isFinite(price) || price <= 0) continue;
      min = Math.min(min, price);
      max = Math.max(max, price);
    }
    return { min: max ? Math.floor(min) : 0, max: Math.ceil(max) };
  }, [marketProducts]);
  const compactFormatter = useMemo(() => createCompactFormatter(interfacePreferences), [interfacePreferences]);
  const formatCurrency = useMemo<CurrencyLabel>(() => {
    const formatter = createCurrencyFormatter(interfacePreferences);
    return value => value == null || !Number.isFinite(value) ? "—" : formatter.format(value);
  }, [interfacePreferences]);
  const defaultStoreSelection = useMemo(
    () =>
      STORE_FILTERS.every((store) => interfacePreferences.defaultStores.includes(store.label))
        ? []
        : interfacePreferences.defaultStores,
    [interfacePreferences.defaultStores],
  );

  useEffect(() => {
    const closeControls = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!filterControlRef.current?.contains(target)) setFilterOpen(false);
      if (!sortControlRef.current?.contains(target)) setSortOpen(false);
    };

    document.addEventListener("pointerdown", closeControls, true);
    return () => document.removeEventListener("pointerdown", closeControls, true);
  }, []);

  useEffect(() => {
    const syncPreferences = (event: Event) => {
      const next = (event as CustomEvent<InterfacePreferences>).detail ?? getInterfacePreferences();
      setInterfacePreferences(previous => {
        const sameStores = next.defaultStores.length === previous.defaultStores.length &&
          next.defaultStores.every((store, index) => store === previous.defaultStores[index]);
        return sameStores ? { ...next, defaultStores: previous.defaultStores } : next;
      });
    };

    window.addEventListener(INTERFACE_PREFERENCES_EVENT, syncPreferences);
    return () => window.removeEventListener(INTERFACE_PREFERENCES_EVENT, syncPreferences);
  }, []);

  useEffect(() => {
    setPriceRange([priceBounds.min, priceBounds.max]);
  }, [lastQuery, priceBounds.min, priceBounds.max]);
  useEffect(() => { if (searchCleared || loading) setSelectedRow(null); }, [searchCleared, loading, setSelectedRow]);

  useEffect(() => {
    setOfferPage(1);
    setCatalogPage(1);
  }, [
    resultSearch,
    selectedBrands,
    selectedStores,
    selectedSubfamilies,
    selectedCategories,
    selectedClusters,
    selectedMarkets,
    selectedOfferData,
    dateRange,
    priceRange,
    sortOrder,
    lastQuery,
  ]);

  useEffect(() => {
    setResultSearch("");
    setSelectedBrands([]);
    setSelectedStores(defaultStoreSelection);
    setSelectedSubfamilies([]);
    setSelectedCategories([]);
    setSelectedClusters([]);
    setSelectedMarkets([]);
    setSelectedOfferData([]);
    setDateRange("all");
    setSortOrder("stores_desc");
    setHoveredStoreRanking(null);
  }, [defaultStoreSelection, lastQuery]);

  useEffect(() => {
    if (isAuthenticated ? activeTab !== 2 : activeTab !== 0) setSelectedRow(null);
    setHoveredStoreRanking(null);
  }, [activeTab, isAuthenticated, setSelectedRow]);

  const filteredRows = useMemo(() => {
    if (showingReport) return [];
    const query = normalize(resultSearch);
    const rowsWithOfferFilters = rows
      .map((row) => {
        const offers = (row.offers || [])
          .filter((offer) => productMatchesBrand(offer, selectedBrands))
          .filter((offer) => productMatchesStore(offer, selectedStores))
          .filter((offer) => productMatchesMetadata(
            offer,
            selectedSubfamilies,
            selectedCategories,
            selectedClusters,
            selectedMarkets,
          ))
          .filter((offer) => productMatchesDate(offer, dateRange))
          .filter((offer) => productMatchesOfferData(offer, selectedOfferData))
          .filter((offer) => {
            const price = Number(offer.current_price);
            return price >= priceRange[0] && price <= priceRange[1];
          });
        return offers.length ? rebuildRowWithOffers(row, offers) : null;
      })
      .filter((row): row is ComparisonRow => Boolean(row));

    const filtered = query
      ? rowsWithOfferFilters.filter((row) =>
          normalize(
            `${row.name} ${row.sku || ""} ${getRowBrand(row)} ${row.offers.map((offer) => offer.store).join(" ")}`,
          ).includes(query),
        )
      : rowsWithOfferFilters;

    return [...filtered].sort((a, b) => {
      if (sortOrder === "price_asc") return a.cheapest_price - b.cheapest_price;
      if (sortOrder === "price_desc") return b.cheapest_price - a.cheapest_price;
      return (
        b.store_count - a.store_count ||
        b.offer_count - a.offer_count ||
        a.cheapest_price - b.cheapest_price ||
        a.name.localeCompare(b.name, "pt-BR")
      );
    });
  }, [
    showingReport,
    rows,
    resultSearch,
    selectedBrands,
    selectedStores,
    selectedSubfamilies,
    selectedCategories,
    selectedClusters,
    selectedMarkets,
    selectedOfferData,
    dateRange,
    priceRange,
    sortOrder,
  ]);

  const filteredProducts = useMemo(() => {
    if (showingReport) return [];
    const query = normalize(resultSearch);
    const filtered = marketProducts.filter((product) => {
      const matchesQuery =
        !query ||
        normalize(`${product.name} ${product.brand} ${product.sku || ""} ${product.store}`).includes(query);
      const matchesBrand = productMatchesBrand(product, selectedBrands);
      const matchesStore = productMatchesStore(product, selectedStores);
      const matchesMetadata = productMatchesMetadata(
        product,
        selectedSubfamilies,
        selectedCategories,
        selectedClusters,
        selectedMarkets,
      );
      const matchesDate = productMatchesDate(product, dateRange);
      const matchesOfferData = productMatchesOfferData(product, selectedOfferData);
      const price = Number(product.current_price);
      const matchesPrice = product.current_price == null || (price >= priceRange[0] && price <= priceRange[1]);
      return matchesQuery && matchesBrand && matchesStore && matchesMetadata && matchesDate && matchesOfferData && matchesPrice;
    });

    return [...filtered].sort((a, b) => {
      if (sortOrder === "price_desc") return (b.current_price ?? -Infinity) - (a.current_price ?? -Infinity);
      if (sortOrder === "stores_desc") return a.store.localeCompare(b.store, "pt-BR");
      return (a.current_price ?? Infinity) - (b.current_price ?? Infinity);
    });
  }, [
    showingReport,
    marketProducts,
    resultSearch,
    selectedBrands,
    selectedStores,
    selectedSubfamilies,
    selectedCategories,
    selectedClusters,
    selectedMarkets,
    selectedOfferData,
    dateRange,
    priceRange,
    sortOrder,
  ]);

  useEffect(() => {
    if (showingReport) return;
    const totalPages = Math.max(1, Math.ceil(filteredRows.length / OFFER_PAGE_SIZE));
    setOfferPage((currentPage) => Math.min(currentPage, totalPages));
  }, [filteredRows.length, showingReport]);

  useEffect(() => {
    if (showingReport) return;
    const totalPages = Math.max(1, Math.ceil(filteredProducts.length / CATALOG_PAGE_SIZE));
    setCatalogPage((currentPage) => Math.min(currentPage, totalPages));
  }, [filteredProducts.length, showingReport]);

  const { priceCount, lowestPrice, averagePrice, availableStores } = useMemo(() => {
    let count = 0, total = 0, minimum = Infinity;
    const sellers = new Set<string>();
    for (const product of filteredProducts) {
      sellers.add(product.store);
      const price = Number(product.current_price);
      if (!Number.isFinite(price) || price <= 0) continue;
      minimum = Math.min(minimum, price);
      total += price;
      count++;
    }
    return { priceCount: count, lowestPrice: count ? minimum : 0, averagePrice: count ? total / count : 0, availableStores: sellers.size };
  }, [filteredProducts]);
  const priceFilterActive = priceRange[0] > priceBounds.min || priceRange[1] < priceBounds.max;
  const overviewFilterCount = selectedSubfamilies.length + selectedCategories.length + selectedClusters.length +
    selectedMarkets.length + selectedOfferData.length + Number(priceFilterActive);
  const activeFilterCount = selectedBrands.length + selectedStores.length +
    (showingReport ? 0 : overviewFilterCount);
  const sortLabel = sortOptions.find((option) => option.value === sortOrder)?.label;

  const marketStoreRanking = useMemo(() => {
    const ranked = new Map<string, { name: string; offers: number; lowest: number }>();
    filteredProducts.forEach((product) => {
      const current = ranked.get(product.store);
      ranked.set(product.store, {
        name: product.store,
        offers: (current?.offers || 0) + 1,
        lowest: Math.min(current?.lowest ?? Number.POSITIVE_INFINITY, (offerIsAvailable(product) ? product.current_price ?? Infinity : Infinity)),
      });
    });
    return [...ranked.values()].sort((a, b) => b.offers - a.offers || a.lowest - b.lowest);
  }, [filteredProducts]);

  const toggleFilter = (
    value: string,
    selected: string[],
    setter: React.Dispatch<React.SetStateAction<string[]>>,
  ) => {
    setter(selected.includes(value) ? selected.filter((item) => item !== value) : [...selected, value]);
  };

  const openAnalytics = (row: ComparisonRow) => {
    setSelectedRow(row);
    onTabChange(isAuthenticated ? 2 : 0);
  };

  const clearFilters = () => {
    setSelectedBrands([]);
    setSelectedStores(defaultStoreSelection);
    if (showingReport) return;
    setSelectedSubfamilies([]);
    setSelectedCategories([]);
    setSelectedClusters([]);
    setSelectedMarkets([]);
    setSelectedOfferData([]);
    setPriceRange([priceBounds.min, priceBounds.max]);
  };

  const metricCards = [
    {
      label: "Ofertas",
      value: compactFormatter.format(filteredProducts.length),
      helper: `${filteredRows.length} produtos comparáveis`,
      icon: Boxes,
      tone: "blue",
    },
    {
      label: "Lojas ativas",
      value: compactFormatter.format(availableStores),
      helper: availableStores ? `${availableStores} fontes encontradas` : "Aguardando pesquisa",
      icon: Building2,
      tone: "violet",
    },
    {
      label: "Menor preço",
      value: priceCount ? formatCurrency(lowestPrice) : "0",
      helper: "Melhor preço disponível",
      icon: TrendingDown,
      tone: "green",
    },
    {
      label: "Preço médio",
      value: priceCount ? formatCurrency(averagePrice) : "0",
      helper: priceCount ? `${priceCount} preços analisados` : "Sem dados ainda",
      icon: BarChart3,
      tone: "amber",
    },
  ];

  const selectedDates = dateRange === "all" ? { from: "", to: "" } : dateRange;
  const renderAnalyticsPanel = () => {
    if (analyticsMode !== "overview") {
      if (searchCleared) return <EmptyState searched={false} />;
      return analyticsReport?.(analyticsMode, selectedStores, selectedBrands, {
        dateFrom: selectedDates.from, dateTo: selectedDates.to, search: resultSearch, actionsContainer: reportActions,
      });
    }
    if (loading) return <LoadingState />;
    if (searchFailure) return searchFailure;
    return <MarketAnalytics formatCurrency={formatCurrency} freightMap={analyticsMap?.(selectedStores)} products={filteredProducts} rows={filteredRows}
      stores={marketStoreRanking} searched={Boolean(lastQuery)} onOpenProduct={openAnalytics} />;
  };
  const exportOverview = async () => {
    if(exportingOverview)return;
    setExportingOverview(true);setOverviewExportError("");
    try {await downloadExcel(`${getApiBaseUrl()}/products/export/analytics`,"nevetracker-analytics.xlsx",apiAuthHeaders({"Content-Type":"application/json"}),180_000,{method:"POST",body:JSON.stringify({query:lastQuery,rows:filteredRows})});}
    catch(reason){setOverviewExportError(reason instanceof Error ? reason.message : "Falha ao exportar.");}
    finally{setExportingOverview(false);}
  };

  return (
    <div className="sliding-tabs mx-auto w-full max-w-[1600px] sliding-tabs--fixed">
      {!selectedRow && activeTab !== 1 && activeTab !== 2 && activeTab !== 3 && (
        <section className="metrics-grid" aria-label="Resumo da pesquisa">
          {metricCards.map((metric) => {
            const Icon = metric.icon;
            return (
              <article key={metric.label} className="metric-card">
                <div>
                  <p className="metric-card__label">{metric.label}</p>
                  <p className="metric-card__value">{metric.value}</p>
                  <p className="metric-card__helper">{metric.helper}</p>
                </div>
                <span className="metric-card__icon metric-card__icon--plain">
                  <Icon size={23} />
                </span>
              </article>
            );
          })}
        </section>
      )}

      {activeTab === 3 ? (
        <Suspense fallback={<LoadingState />}><AnalyticsSpreadsheet navbarSearch={databaseSearch} navbarLoading={loading} postalCodes={searchPostals} /></Suspense>
      ) : loading && activeTab !== 2 ? (
        <div className="mt-5"><LoadingState /></div>
      ) : showSelectedAnalytics ? (
        <div className="tab-scroll-region"><ProductAnalytics row={selectedRow} formatCurrency={formatCurrency} backLabel="Voltar para ofertas" onBack={() => { setSelectedRow(null); onTabChange(0); }} />{isAuthenticated && analyticsMap?.(selectedStores)}</div>
      ) : (
        <>
          <div className="workspace-toolbar">
            <div className="analytics-search-controls">
              <div className="result-search">
                <Search size={16} />
                <input
                  type="search"
                  value={resultSearch}
                  maxLength={250}
                  onChange={(event) => setResultSearch(event.target.value)}
                  placeholder="Buscar"
                  aria-label="Filtrar resultados"
                />
                {resultSearch && (
                  <button className="icon-only-button" type="button" onClick={() => setResultSearch("")} aria-label="Limpar filtro textual">
                    <X size={14} />
                  </button>
                )}
              </div>
              <DatePeriodSelect
                from={selectedDates.from}
                to={selectedDates.to}
                ariaLabel={activeTab !== 2 ? "Data de atualização" : analyticsMode === "history" ? "Período do histórico" : "Período do Analytics"}
                maxDays={activeTab === 2 && analyticsMode === "history" ? 366 : undefined}
                onChange={(from, to) => setDateRange(from || to ? { from, to } : "all")}
              />
            </div>

            <div ref={filterControlRef} className="relative ml-auto">
              <button
                ref={filterButton}
                type="button"
                className={`toolbar-button workspace-dropdown-trigger ${filterOpen ? "toolbar-button--active" : ""}`}
                aria-expanded={filterOpen}
                onClick={() => {
                  setFilterOpen((open) => !open);
                  setSortOpen(false);
                }}
              >
                <Funnel size={15} />
                Filtros
                {activeFilterCount > 0 && <span className="filter-count">{activeFilterCount}</span>}
              </button>

              {filterOpen && (
                <div ref={filterMenu} popover="manual" className="filter-popover workspace-filter-popover">
                  <div className="workspace-filter-popover__header flex items-center justify-between border-b border-[var(--border)] px-4 py-3">
                    <div>
                      <p className="text-xs font-semibold text-[var(--foreground)]">Filtrar resultados</p>
                    </div>
                    {activeFilterCount > 0 && (
                      <button type="button" className="text-xs font-semibold text-[var(--accent)]" onClick={clearFilters}>
                        Limpar
                      </button>
                    )}
                  </div>
                  <div className="filter-sections">
                    {!showingReport && <PriceRangeFilter
                      formatCurrency={formatCurrency}
                      min={priceBounds.min}
                      max={priceBounds.max}
                      value={priceRange}
                      open={openFilterGroups.price}
                      onOpenChange={() =>
                        setOpenFilterGroups((groups) => ({ ...groups, price: !groups.price }))
                      }
                      onChange={setPriceRange}
                    />}
                    {!showingReport && <FilterColumn
                      title="Dados da oferta"
                      items={offerDataOptions}
                      selected={selectedOfferData}
                      open={openFilterGroups.offerData}
                      onOpenChange={() =>
                        setOpenFilterGroups((groups) => ({ ...groups, offerData: !groups.offerData }))
                      }
                      onToggle={(value) => toggleFilter(value, selectedOfferData, setSelectedOfferData)}
                    />}
                    <FilterColumn
                      title="Marcas"
                      items={brands}
                      selected={selectedBrands}
                      open={openFilterGroups.brands}
                      onOpenChange={() =>
                        setOpenFilterGroups((groups) => ({ ...groups, brands: !groups.brands }))
                      }
                      onToggle={(value) => toggleFilter(value, selectedBrands, setSelectedBrands)}
                    />
                    <FilterColumn
                      title="Lojas"
                      items={stores}
                      selected={selectedStores}
                      open={openFilterGroups.stores}
                      onOpenChange={() =>
                        setOpenFilterGroups((groups) => ({ ...groups, stores: !groups.stores }))
                      }
                      onToggle={(value) => toggleFilter(value, selectedStores, setSelectedStores)}
                    />
                    {!showingReport && <><FilterColumn
                      title="Subfamília"
                      items={metadataOptions.subfamilies}
                      selected={selectedSubfamilies}
                      open={openFilterGroups.subfamilies}
                      onOpenChange={() =>
                        setOpenFilterGroups((groups) => ({ ...groups, subfamilies: !groups.subfamilies }))
                      }
                      onToggle={(value) => toggleFilter(value, selectedSubfamilies, setSelectedSubfamilies)}
                    />
                    <FilterColumn
                      title="Categoria"
                      items={metadataOptions.categories}
                      selected={selectedCategories}
                      open={openFilterGroups.categories}
                      onOpenChange={() =>
                        setOpenFilterGroups((groups) => ({ ...groups, categories: !groups.categories }))
                      }
                      onToggle={(value) => toggleFilter(value, selectedCategories, setSelectedCategories)}
                    />
                    <FilterColumn
                      title="Cluster"
                      items={metadataOptions.clusters}
                      selected={selectedClusters}
                      open={openFilterGroups.clusters}
                      onOpenChange={() =>
                        setOpenFilterGroups((groups) => ({ ...groups, clusters: !groups.clusters }))
                      }
                      onToggle={(value) => toggleFilter(value, selectedClusters, setSelectedClusters)}
                    />
                    <FilterColumn
                      title="Mercado"
                      items={metadataOptions.markets}
                      selected={selectedMarkets}
                      open={openFilterGroups.markets}
                      onOpenChange={() =>
                        setOpenFilterGroups((groups) => ({ ...groups, markets: !groups.markets }))
                      }
                      onToggle={(value) => toggleFilter(value, selectedMarkets, setSelectedMarkets)}
                    /></>}
                  </div>
                </div>
              )}
            </div>

            <div className="toolbar-sort-actions">
            {activeTab !== 2 && <div ref={sortControlRef} className="relative">
              <button
                ref={sortButton}
                type="button"
                className={`toolbar-button workspace-dropdown-trigger min-w-[138px] justify-between ${sortOpen ? "toolbar-button--active" : ""}`}
                aria-expanded={sortOpen}
                onClick={() => {
                  setSortOpen((open) => !open);
                  setFilterOpen(false);
                }}
              >
                <span className="flex items-center gap-2">
                  <ArrowUpDown size={15} />
                  {sortLabel}
                </span>
                <ChevronDown size={14} className={`transition-transform duration-200 ${sortOpen ? "rotate-180" : ""}`} />
              </button>
              {sortOpen && (
                <div ref={sortMenu} popover="manual" className="sort-menu">
                  {sortOptions.map((option) => (
                    <button
                      key={option.value}
                      type="button"
                      onClick={() => {
                        setSortOrder(option.value);
                        setSortOpen(false);
                      }}
                      className={sortOrder === option.value ? "sort-menu__item--active" : ""}
                    >
                      <span>{option.label}</span>
                      {sortOrder === option.value && <CheckCircle2 size={14} />}
                    </button>
                  ))}
                </div>
              )}
            </div>}
            {activeTab === 2 && <div className="analytics-toolbar-actions" ref={setReportActions}>
              {(analyticsMode === "overview" || searchCleared || !analyticsReport) && <>
                <button type="button" className="icon-only-button icon-button" aria-label="Atualizar" data-tooltip="Atualizar" disabled={!onRefresh || !lastQuery || loading || analyticsMode !== "overview"} onClick={onRefresh}><RefreshCw size={17}/></button>
                <button type="button" className="icon-only-button icon-button" aria-label="Exportar para Excel" data-tooltip="Exportar para Excel" disabled={!filteredRows.length || exportingOverview || loading || analyticsMode !== "overview"} onClick={()=>void exportOverview()}>{exportingOverview ? <OrbitingSpheres size={17}/> : <FileSpreadsheet size={17}/>}</button>
              </>}
            </div>}
            </div>
          </div>

          {activeTab === 2 && !showingReport && overviewExportError && <p role="alert" className="analytics-sheet__error">{overviewExportError}</p>}
          {activeTab === 0 && (
            <OffersTable
              formatCurrency={formatCurrency}
              rows={filteredRows.slice(
                (offerPage - 1) * OFFER_PAGE_SIZE,
                offerPage * OFFER_PAGE_SIZE,
              )}
              total={filteredRows.length}
              page={offerPage}
              pageSize={OFFER_PAGE_SIZE}
              searched={Boolean(lastQuery)}
              onAnalytics={openAnalytics}
              onStoreEnter={(row, anchor) => setHoveredStoreRanking({ row, anchor })}
              onStoreLeave={() => setHoveredStoreRanking(null)}
              onPageChange={setOfferPage}
            />
          )}

          {activeTab === 1 && (
            <div className="tab-scroll-region paginated-region">
              <CatalogGrid
                formatCurrency={formatCurrency}
                products={filteredProducts.slice(
                  (catalogPage - 1) * CATALOG_PAGE_SIZE,
                  catalogPage * CATALOG_PAGE_SIZE,
                )}
                total={filteredProducts.length}
                page={catalogPage}
                pageSize={CATALOG_PAGE_SIZE}
                searched={Boolean(lastQuery)}
                onPageChange={setCatalogPage}
              />
            </div>
          )}

          {activeTab === 2 && (
            <div className="tab-scroll-region" role="region" aria-labelledby={`analytics-sidebar-${analyticsMode}`} tabIndex={0}>
              {renderAnalyticsPanel()}
            </div>
          )}
        </>
      )}
      {hoveredStoreRanking &&
        createPortal(<StoreRankingPreview {...hoveredStoreRanking} formatCurrency={formatCurrency} />, document.body)}
    </div>
  );
}

const PriceRangeFilter = ({
  formatCurrency,
  min,
  max,
  value,
  open,
  onOpenChange,
  onChange,
}: {
  formatCurrency: CurrencyLabel;
  min: number;
  max: number;
  value: [number, number];
  open: boolean;
  onOpenChange: () => void;
  onChange: React.Dispatch<React.SetStateAction<[number, number]>>;
}) => {
  const active = value[0] > min || value[1] < max;

  return (
    <div className="filter-section">
      <button type="button" className="filter-section__trigger" onClick={onOpenChange}>
        <span>Faixa de preço</span>
        <span className="flex items-center gap-2">
          {active && <span className="filter-section__count">1</span>}
          <ChevronDown size={15} className={`transition-transform duration-200 ${open ? "rotate-180" : ""}`} />
        </span>
      </button>
      {open && (
        <div className="price-range-filter">
          <div className="price-range-filter__values">
            <span>{formatCurrency(value[0])}</span>
            <span>{formatCurrency(value[1])}</span>
          </div>
          <div className="price-range-filter__sliders">
            <input
              type="range"
              min={min}
              max={Math.max(min, max)}
              step="1"
              value={value[0]}
              disabled={max <= min}
              aria-label="Preço mínimo"
              onChange={(event) => {
                const next = Math.min(Number(event.target.value), value[1]);
                onChange([next, value[1]]);
              }}
            />
            <input
              type="range"
              min={min}
              max={Math.max(min, max)}
              step="1"
              value={value[1]}
              disabled={max <= min}
              aria-label="Preço máximo"
              onChange={(event) => {
                const next = Math.max(Number(event.target.value), value[0]);
                onChange([value[0], next]);
              }}
            />
          </div>
        </div>
      )}
    </div>
  );
};

const FilterColumn = ({
  title,
  items,
  selected,
  open,
  onOpenChange,
  onToggle,
}: {
  title: string;
  items: string[];
  selected: string[];
  open: boolean;
  onOpenChange: () => void;
  onToggle: (value: string) => void;
}) => items.length > 0 ? (
  <div className="filter-section">
    <button type="button" className="filter-section__trigger" onClick={onOpenChange}>
      <span>{title}</span>
      <span className="flex items-center gap-2">
        {selected.length > 0 && <span className="filter-section__count">{selected.length}</span>}
        <ChevronDown size={15} className={`transition-transform duration-200 ${open ? "rotate-180" : ""}`} />
      </span>
    </button>

    {open && (
      <div className="filter-section__content">
        {items.map((item) => {
            const active = selected.includes(item);
            return (
              <button key={item} type="button" onClick={() => onToggle(item)} className="filter-option">
                <span className={`filter-checkbox ${active ? "filter-checkbox--active" : ""}`}>
                  {active && <Check size={11} strokeWidth={3} />}
                </span>
                <span className="truncate">{item}</span>
              </button>
            );
          })}
      </div>
    )}
  </div>
): null;

const offerColumnNames = ["Produto", "Marca / SKU", "Lojas", "Preço médio", "Melhor preço", "Á PRAZO", "Frete", "Lead time", "Atualização", ""];

const OfferColumns = () => (
  <colgroup>
    <col className="w-[30%]" />
    {offerColumnNames.slice(1, -1).map((name) => <col key={name} />)}
    <col className="w-14" />
  </colgroup>
);

const OfferColumnHeaders = ({ hidden = false }: { hidden?: boolean }) => (
  <thead className={hidden ? "sr-only" : undefined}>
    <tr>{offerColumnNames.map((name) => <th key={name} scope="col">{name}</th>)}</tr>
  </thead>
);

const OffersTable = ({
  formatCurrency,
  rows,
  total,
  searched,
  onAnalytics,
  onStoreEnter,
  onStoreLeave,
  page,
  pageSize,
  onPageChange,
}: {
  formatCurrency: CurrencyLabel;
  rows: ComparisonRow[];
  total: number;
  page: number;
  pageSize: number;
  searched: boolean;
  onAnalytics: (row: ComparisonRow) => void;
  onStoreEnter: (row: ComparisonRow, anchor: HTMLElement) => void;
  onStoreLeave: () => void;
  onPageChange: (page: number) => void;
}) => {
  const header = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const hasRows = rows.length > 0;

  useLayoutEffect(() => {
    const body = list.current;
    const columns = header.current;
    if (!body || !columns) return;
    const align = () => {
      columns.style.maxWidth = `${body.clientWidth}px`;
      columns.scrollLeft = body.scrollLeft;
    };
    align();
    const releaseInset = scrollbarInset(body);
    const observer = new ResizeObserver(align);
    observer.observe(body);
    return () => { observer.disconnect(); releaseInset?.(); };
  }, [hasRows]);

  return (
  <div className={hasRows ? "offer-list-space" : "contents"}>
  <section className={`data-panel paginated-panel ${!rows.length && !searched ? "flex-[0_1_420px]" : ""}`}>
    <div className="data-panel__header">
      <div>
        <h2>Lista de produtos</h2>

      </div>
    </div>

    {rows.length ? (
      <>
        <div className="offer-columns" aria-hidden="true">
          <div ref={header} className="offer-columns__viewport">
            <table className="offer-table"><OfferColumns /><OfferColumnHeaders /></table>
          </div>
        </div>
        <div ref={list} className="paginated-list" role="region" aria-label="Linhas da lista de produtos" tabIndex={0}
          onScroll={(event) => { if (header.current) header.current.scrollLeft = event.currentTarget.scrollLeft; }}>
          <table className="offer-table" aria-label="Ofertas por produto">
            <OfferColumns />
            <OfferColumnHeaders hidden />
            <tbody>
              {rows.map((row) => {
                const image = getRowImage(row);
                const cheapestOffer = bestOffersByStore(row.offers)[0];
                const installment = installmentDetails(row.offers);
                return (
                  <tr key={`${row.id}-${row.name}`}>
                    <td>
                      <div className="flex min-w-0 items-center gap-3">
                        <div className="product-thumb">
                          {image ? <img src={image} alt="" loading="lazy" /> : <ImageIcon size={18} />}
                        </div>
                        <div className="min-w-0">
                          <p className="line-clamp-2 text-sm font-semibold leading-[1.35rem] text-[var(--foreground)]">
                            {row.name}
                          </p>
                          <p className="mt-0.5 text-[13px] text-[var(--muted)]">
                            {row.offer_count} {row.offer_count === 1 ? "oferta analisada" : "ofertas analisadas"}
                          </p>
                        </div>
                      </div>
                    </td>
                    <td>
                      <p className="text-sm font-medium text-[var(--foreground)]">{getRowBrand(row)}</p>
                      <p className="mt-1 font-mono text-[13px] text-[var(--muted)]">{row.sku || "SKU não informado"}</p>
                    </td>
                    <td className="text-center">
                      <div
                        className="inline-flex cursor-help flex-col items-center"
                        onMouseEnter={(event) => {
                          const anchor = event.currentTarget.querySelector<HTMLElement>(".store-marks");
                          if (anchor) onStoreEnter(row, anchor);
                        }}
                        onMouseLeave={onStoreLeave}
                      >
                        <StoreMarks offers={row.offers} />
                        <p className="mt-1 text-[13px] text-[var(--muted)]">{row.store_count} lojas</p>
                      </div>
                    </td>
                    <td className="text-center">
                      <span className="text-sm font-medium tabular-nums text-[var(--muted-strong)]">{formatCurrency(row.pma)}</span>
                    </td>
                    <td className="text-center">
                      <a href={row.cheapest_url} target="_blank" rel="noreferrer" className="best-price-link">
                        <span>
                          <span className="best-price-link__value">
                            <strong>{formatCurrency(row.cheapest_price)}</strong>
                            <ExternalLink size={13} />
                          </span>
                          <small data-tooltip={row.cheapest_store}>{truncateText(row.cheapest_store)}</small>
                        </span>
                      </a>
                    </td>
                    <td className="text-center">
                      {installment ? (
                        <span className="offer-data-cell">
                          <strong>{formatCurrency(installment.price)}</strong>
                          <small>+{formatCurrency(installment.difference)} vs. à vista</small>
                        </span>
                      ) : (
                        <span className="offer-data-cell offer-data-cell--empty">Não informado</span>
                      )}
                    </td>
                    <td className="text-center">
                      <span className="offer-data-cell">
                        <strong>{tableShippingLabel(cheapestOffer, formatCurrency)}</strong>
                      </span>
                    </td>
                    <td className="text-center">
                      <span className="offer-data-cell">
                        <strong>{tableLeadTimeLabel(cheapestOffer)}</strong>
                      </span>
                    </td>
                    <td>
                      <span className="text-[13px] text-[var(--muted)]">{formatDate(row.offers[0]?.last_update)}</span>
                    </td>
                    <td>
                      <button type="button" className="icon-only-button table-action" onClick={() => onAnalytics(row)} aria-label="Abrir analytics" data-tooltip="Abrir analytics">
                        <BarChart3 size={17} />
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <PaginationFooter
          page={page}
          pageSize={pageSize}
          total={total}
          onPageChange={onPageChange}
        />
      </>
    ) : (
      <EmptyState searched={searched} fillPanel={!searched} />
    )}
  </section>
  </div>
  );
};

const CatalogGrid = ({
  formatCurrency,
  products,
  total,
  page,
  pageSize,
  searched,
  onPageChange,
}: {
  formatCurrency: CurrencyLabel;
  products: Product[];
  total: number;
  page: number;
  pageSize: number;
  searched: boolean;
  onPageChange: (page: number) => void;
}) => (
  <section className="data-panel paginated-panel">
    <div className="data-panel__header">
      <div>
        <h2>Todos os itens</h2>

      </div>
    </div>
    {products.length ? (
      <>
        <div className="catalog-grid paginated-list">
          {products.map((product) => (
            <article key={`${product.id}-${product.url}-${product.destination_zip || ''}`} className="catalog-card">
              <div className="catalog-card__media">
                {product.image_url ? (
                  <img src={product.image_url} alt={product.name} loading="lazy" />
                ) : (
                  <ImageIcon size={28} />
                )}
                <span className="catalog-card__store">{product.store}</span>
              </div>
              <div className="flex flex-1 flex-col p-4">
                <div className="flex items-center gap-2 text-xs font-semibold uppercase text-[var(--muted)]">
                  <span>{detectProductBrand(product) || product.brand || "Sem marca"}</span>
                  {!offerIsAvailable(product) && <span className="text-[var(--danger)]">Sem estoque</span>}
                </div>
                <h3 className="mt-2 line-clamp-2 min-h-[42px] text-[13px] font-semibold leading-[1.35rem] text-[var(--foreground)]">
                  {product.name}
                </h3>
                <div className="mt-auto flex items-end justify-between gap-3 pt-5">
                  <div>
                    <p className="text-xs font-medium text-[var(--muted)]">Preço atual</p>
                    <p className="mt-0.5 text-lg font-semibold tracking-tight text-[var(--foreground)]">{(offerIsAvailable(product) ? formatCurrency(product.current_price) : "Sem estoque")}</p>
                    {offerIsAvailable(product) && <>
                      <p className="mt-1 text-xs font-medium text-[var(--muted)]">{paymentLabel(product, formatCurrency)}</p>
                      <p className="mt-0.5 text-xs text-[var(--muted)]">
                        {shippingLabel(product, formatCurrency)}{analyticsLeadTimeLabel(product) && ` · ${analyticsLeadTimeLabel(product)}`}
                      </p>
                    </>}
                  </div>
                  <a href={product.url} target="_blank" rel="noreferrer" className="icon-only-button catalog-link" aria-label={`Abrir ${product.name}`} data-tooltip="Abrir oferta">
                    <ExternalLink size={15} />
                  </a>
                </div>
              </div>
            </article>
          ))}
        </div>
        <PaginationFooter
          page={page}
          pageSize={pageSize}
          total={total}
          onPageChange={onPageChange}
        />
      </>
    ) : (
      <EmptyState searched={searched} />
    )}
  </section>
);

const MarketAnalytics = ({
  formatCurrency,
  freightMap,
  products,
  rows,
  stores,
  searched,
  onOpenProduct,
}: {
  formatCurrency: CurrencyLabel;
  freightMap?: ReactNode;
  products: Product[];
  rows: ComparisonRow[];
  stores: Array<{ name: string; offers: number; lowest: number }>;
  searched: boolean;
  onOpenProduct: (row: ComparisonRow) => void;
}) => {

  const maxOffers = Math.max(...stores.map((store) => store.offers), 1);


  return (
    <div className="analytics-view">
      <div className="analytics-layout">
        <section className="data-panel analytics-chart-panel">
          <div className="data-panel__header">
            <div><h2>Preço mínimo por loja</h2></div>
          </div>
          <div className="p-4 sm:p-5">{products.length ? <Suspense fallback={<LoadingState />}><PriceChart products={products} /></Suspense> : <EmptyState searched={searched} />}</div>
        </section>

        <section className="data-panel">
          <div className="data-panel__header">
            <div><h2>Cobertura das lojas</h2></div>
          </div>
          <div className="store-ranking-list">
            {stores.slice(0, 8).map((store, index) => (
              <div key={store.name} className="store-ranking-row">
                <span className="store-ranking-index">{String(index + 1).padStart(2, "0")}</span>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center justify-between gap-3">
                    <span className="truncate text-xs font-semibold text-[var(--foreground)]">{store.name}</span>
                    <span className="text-xs font-medium text-[var(--muted)]">{store.offers} ofertas</span>
                  </div>
                  <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-[var(--surface-muted)]">
                    <div className="h-full rounded-full bg-[var(--accent)]" style={{ width: `${Math.max(8, store.offers / maxOffers * 100)}%` }} />
                  </div>
                </div>
              </div>
            ))}
          </div>
        </section>

        <div className="analytics-freight-panel">{freightMap}</div>
        <section className="data-panel analytics-products-panel">
          <div className="data-panel__header">
            <div><h2>Produtos em destaque</h2></div>
          </div>
          <div className="divide-y divide-[var(--border)]">
            {rows.slice(0, 6).map((row) => (
              <button key={`${row.id}-${row.name}`} type="button" className="analytics-product-row" onClick={() => onOpenProduct(row)}>
                <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-[var(--surface-muted)] text-[var(--muted)]">
                  <Store size={16} />
                </span>
                <span className="min-w-0 flex-1 text-left">
                  <strong className="block truncate text-xs font-semibold text-[var(--foreground)]">{row.name}</strong>
                  <small className="mt-0.5 block text-xs text-[var(--muted)]">{row.store_count} lojas · {row.offer_count} ofertas</small>
                </span>
                <span className="text-right">
                  <strong className="block text-xs font-semibold text-[var(--success)]">{formatCurrency(row.cheapest_price)}</strong>
                  <small className="mt-0.5 block text-xs text-[var(--muted)]">Melhor preço</small>
                </span>
                <ChevronDown size={15} className="-rotate-90 text-[var(--muted)]" />
              </button>
            ))}
          </div>
        </section>
      </div>
    </div>
  );
};

const ProductAnalytics = ({ row, onBack, backLabel, formatCurrency }: { row: ComparisonRow; onBack: () => void; backLabel: string; formatCurrency: CurrencyLabel }) => {
  const offers = bestOffersByStore(row.offers);
  const pricedOffers = offers.filter((offer) => offerIsAvailable(offer) && offer.current_price != null);
  const spread = pricedOffers.length > 1 ? Number(pricedOffers[pricedOffers.length - 1].current_price) - Number(pricedOffers[0].current_price) : 0;

  return (
    <div className="mt-5 animate-enter">
      <button type="button" onClick={onBack} className="back-button"><ArrowLeft size={15} />{backLabel}</button>
      <div className="mt-4 grid gap-3 sm:grid-cols-3">
        <article className="detail-stat"><span>Melhor preço</span><strong className="text-[var(--success)]">{formatCurrency(row.cheapest_price)}</strong><small>{row.cheapest_store}</small></article>
        <article className="detail-stat"><span>Preço médio</span><strong>{formatCurrency(row.pma)}</strong><small>{row.offer_count} ofertas analisadas</small></article>
        <article className="detail-stat"><span>Amplitude</span><strong>{formatCurrency(spread)}</strong><small>Entre menor e maior preço</small></article>
      </div>
      <div className="mt-4 grid items-start gap-4 xl:grid-cols-[minmax(0,1.45fr)_minmax(360px,0.85fr)]">
        <section className="data-panel">
          <div className="data-panel__header"><div><h2>Distribuição de preços</h2><p>{row.name}</p></div></div>
          <div className="p-4 sm:p-5"><Suspense fallback={<LoadingState />}><PriceChart products={offers} /></Suspense></div>
        </section>
        <section className="data-panel">
          <div className="data-panel__header"><div><h2>Ofertas por loja</h2><p>{offers.length} fontes encontradas</p></div></div>
          <div className="product-analytics-offers divide-y divide-[var(--border)]">
            {offers.map((offer, index) => (
              <a key={`${offer.store}-${offer.url}`} href={offer.url} target="_blank" rel="noreferrer" className="detail-offer-row">
                <span className="store-ranking-index">{String(index + 1).padStart(2, "0")}</span>
                <span className="min-w-0 flex-1"><strong>{offer.store}</strong><small>{offer.source && offer.source !== offer.store ? `${offer.source} · ` : ""}{formatDate(offer.last_update)}</small></span>
                <span className="detail-offer-logistics"><strong>{analyticsShippingLabel(offer, formatCurrency)}</strong><small>{analyticsLeadTimeLabel(offer)}</small></span>
                <span className="text-right"><strong className={index === 0 && offerIsAvailable(offer) ? "!text-[var(--success)]" : ""}>{(offerIsAvailable(offer) ? formatCurrency(offer.current_price) : "Sem estoque")}</strong><small>{offerIsAvailable(offer) ? "Ver produto" : "Sem estoque"}</small></span>
                <ExternalLink size={14} />
              </a>
            ))}
          </div>
        </section>
      </div>
    </div>
  );
};
