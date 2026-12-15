import SkuSelectionIcon from "../SkuSelectionIcon";
import { scrollbarInset } from "../scrollbarInset";
import ThemeSelector from "../ThemeSelector";
import { parseTheme, resolveTheme, THEME_STORAGE_KEY, themeMedia, type ThemeMode } from "../../src/theme";
import DialogBackdrop from "../DialogBackdrop";
import ClearIcon from "../ClearIcon";
import ExtractionSellerSelect, { type SellerSelection } from "../ExtractionSellerSelect";
import DatePeriodSelect from "../DatePeriodSelect";
import OrbitingSpheres from "../OrbitingSpheres";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ChangeEvent, FormEvent, PointerEvent as ReactPointerEvent, WheelEvent as ReactWheelEvent } from "react";
import {
  Sheet,
  BarChart3,
  Camera,
  CalendarClock,
  ChevronLeft,
  ChevronRight,
  Database,
  Download,
  Eye,
  EyeOff,
  FileSpreadsheet,
  ClipboardList,
  Grid2X2,
  Info,
  KeyRound,
  LogIn,
  LogOut,
  PackageSearch,
  PanelLeftDashed,
  PanelLeft,
  Plug,
  RefreshCw,
  Search,
  Scale,
  Settings,
  Shield,
  SlidersHorizontal,
  ShieldCheck,
  Trash2,
  Upload,
  UserPlus,
  UserRound,
  MapPin,
  Wrench,
  X,
} from "lucide-react";
import SlidingTabs, { type AnalyticsView } from "../SlidingTabs";
import { StyledSelect } from "../StyledSelect";
import SkuMetadataEditor from "../SkuMetadataEditor";
import SkuPickerDialog from "../SkuPickerDialog";
import ScheduleTimeSelect from "../ScheduleTimeSelect";
import BrowserAccountConnection from "../BrowserAccountConnection";
import BackendRecoveryToast from "../BackendRecoveryToast";
import PostalCodesDialog from "../PostalCodesDialog";
import ExtractionStoreSelect from "../ExtractionStoreSelect";
import PaginationFooter from "../PaginationFooter";
import { LOCAL_DATA_CHANGED } from "../../src/localData";
import { useAutosavedSettings } from "../useAutosavedSettings";
import ExtractionProgressToast from "../ExtractionProgressToast";
import ExtractionElapsedTime from "../ExtractionElapsedTime";
import SpreadsheetInput from "../SpreadsheetInput";
import { downloadExcel } from "../../src/download";
import type {
  ActiveExtractionJobResponse,
  AuthLoginResponse,
  AuthUser,
  AuthUsersResponse,
  ComparisonRow,
  CrawlerControlSettings,
  ExtractionJob,
  SkuStatusItem,
  SkuStatusResponse,
} from "../../models/product.model";
import useHeroSection, { getApiBaseUrl } from "./viewModel";
import logoUrl from "../../static/logo.png";
import logoWhiteUrl from "../../static/logowhite.png";
import {
  getInterfacePreferences,
  regionFormatOptions,
  saveInterfacePreferences,
  setPreferenceUser,
  type InterfacePreferences,
} from "../../src/preferences";

const FreightMap = lazy(() => import("../FreightMap"));
const AnalysisReports = lazy(() => import("../AnalysisReports"));
const viewLoading = <div className="freight-map__empty" role="status" aria-label="Carregando"><OrbitingSpheres size={24} /></div>;

const AUTH_TOKEN_STORAGE_KEY = "nevetracker-auth-token";
const SCHEDULE_STORAGE_KEY = "nevetracker-extraction-schedule";
const EXTRACTION_JOB_STORAGE_KEY = "nevetracker-active-extraction-job";
const LEGACY_STORAGE_PREFIXES = [
  ["neve", "track"].join(""),
  ["neve", "price"].join(""),
];
const legacyStorageKeys = (suffix: string) =>
  LEGACY_STORAGE_PREFIXES.map((prefix) => `${prefix}-${suffix}`);

const readMigratedStorageValue = (key: string, previousKeys: string[]) => {
  const currentValue = window.localStorage.getItem(key);
  if (currentValue !== null) return currentValue;
  for (const previousKey of previousKeys) {
    const previousValue = window.localStorage.getItem(previousKey);
    if (previousValue === null) continue;
    window.localStorage.setItem(key, previousValue);
    window.localStorage.removeItem(previousKey);
    return previousValue;
  }
  return null;
};

const navigation = [
  { tab: 0, label: "Ofertas", icon: PackageSearch },
  { tab: 1, label: "Catálogo", icon: Grid2X2 },
  { tab: 2, label: "Analytics", icon: BarChart3 },
  { tab: 3, label: "Database", icon: Sheet },
];

const analyticsViews = [
  { key: "overview", label: "Visão geral" },
  { key: "comparison", label: "Comparar lojas" },
  { key: "history", label: "Histórico de preços" },
] as const;

type UserRole = AuthUser["role"];
type ExtractionTab = "extract" | "database" | "schedule" | "control" | "metadata";
type ExtractionMode = "quick" | "precise";
type SettingsTab = "general" | "about";
type AdminEditorTab = "access" | "profile";

const defaultCrawlerControl: CrawlerControlSettings = {
  default_mode: "quick",
  priority_skus: [],
  priority_stores: [],
  api_with_scraping: true,
  external_discovery_fallback: true,
  playwright_product_fallback: true,
  playwright_shipping_fallback: true,
  concurrent_requests_per_domain: 2,
  request_timeout_seconds: 15,
  precise_sku_workers: 8,
  quick_sku_workers: 4,
  quote_workers: 12,
  quick_timeout_seconds: 5,
  discovery_stores_per_round: 3,
  adaptive_parallelism: true,
  hardware_acceleration: false,
  precise_parallel_pages: false,
  reuse_public_browser: true,
  browser_failure_cooldown_seconds: 30,
};
const ADMIN_USERS_PAGE_SIZE = 6;
const AVATAR_CROP_PREVIEW_SIZE = 320;

const resolvedUserRole = (user?: AuthUser | null): UserRole => {
  if (!user) return "viewer";
  if (user.role) return user.role;
  if (user.is_owner) return "developer";
  return user.is_admin ? "governor" : "viewer";
};

const hasFullAccess = (role: UserRole) => role === "developer" || role === "administrator";

const userRoleLabel = (user: AuthUser) => {
  const role = resolvedUserRole(user);
  if (hasFullAccess(role)) return "Administrador";
  if (role === "governor") return "Governante";
  return "Visualizador";
};

const TERMINAL_EXTRACTION_STATUSES = new Set([
  "completed",
  "completed_with_errors",
  "cancelled",
  "failed",
]);

const isExtractionJobActive = (job?: ExtractionJob | null) =>
  Boolean(job && !TERMINAL_EXTRACTION_STATUSES.has(job.status));

const extractionJobTitle = (job: ExtractionJob) => {
  if (job.cancel_requested && isExtractionJobActive(job)) return "Cancelando fila";
  if (job.status === "queued") return "Fila aguardando processamento";
  if (job.status === "running") return "Extração em andamento";
  if (job.status === "waiting_access") {
    return job.waiting_access?.some(access => access.status === "waiting")
      ? "Aguardando verificação de acesso"
      : "Aguardando resposta das lojas";
  }
  if (job.status === "paused") return "Extração pausada";
  if (job.status === "completed") return "Extração concluída";
  if (job.status === "completed_with_errors") return "Concluída com ocorrências";
  if (job.status === "cancelled") return "Fila cancelada";
  return "Falha na extração";
};

type ScheduledExtractionSettings = {
  enabled: boolean;
  onlyStale: boolean;
  followExecution?: boolean;
  time: string;
  endTime: string;
  days: number[];
  repeatEveryHours: number;
  lastRunKey?: string;
};

const weekDays = [
  { value: 1, label: "Seg" },
  { value: 2, label: "Ter" },
  { value: 3, label: "Qua" },
  { value: 4, label: "Qui" },
  { value: 5, label: "Sex" },
  { value: 6, label: "Sáb" },
  { value: 0, label: "Dom" },
];

const weekDayNames = new Map([
  [1, "segunda"],
  [2, "terça"],
  [3, "quarta"],
  [4, "quinta"],
  [5, "sexta"],
  [6, "sábado"],
  [0, "domingo"],
]);

const formatScheduleDays = (days: number[]) => {
  const orderedDays = weekDays.map((day) => day.value).filter((day) => days.includes(day));
  if (orderedDays.length === 7) return "Todos os dias";
  if ([1, 2, 3, 4, 5].every((day) => orderedDays.includes(day)) && orderedDays.length === 5) {
    return "Segunda a sexta";
  }
  if ([6, 0].every((day) => orderedDays.includes(day)) && orderedDays.length === 2) {
    return "Fins de semana";
  }

  const labels = orderedDays.map((day) => weekDayNames.get(day) || "");
  if (labels.length === 1) return `Toda ${labels[0]}`;
  const lastLabel = labels.pop();
  const joinedLabels = `${labels.join(", ")} e ${lastLabel}`;
  return joinedLabels.charAt(0).toUpperCase() + joinedLabels.slice(1);
};

const getScheduleSummary = (settings: ScheduledExtractionSettings) => {
  const repeats = settings.repeatEveryHours > 0;
  return {
    primary: repeats ? `${settings.time} às ${settings.endTime}` : `Às ${settings.time}`,
    secondary: repeats
      ? `A cada ${settings.repeatEveryHours} ${settings.repeatEveryHours === 1 ? "hora" : "horas"} · ${formatScheduleDays(settings.days)}`
      : `Uma vez ao dia · ${formatScheduleDays(settings.days)}`,
  };
};

const defaultScheduleSettings: ScheduledExtractionSettings = {
  enabled: false,
  onlyStale: false,
  time: "09:00",
  endTime: "18:00",
  days: [1],
  repeatEveryHours: 0,
};

const getInitialScheduleSettings = (): ScheduledExtractionSettings => {
  try {
    const storedSettings = readMigratedStorageValue(
      SCHEDULE_STORAGE_KEY,
      legacyStorageKeys("extraction-schedule"),
    );
    if (!storedSettings) return defaultScheduleSettings;

    const parsed = JSON.parse(storedSettings) as Partial<ScheduledExtractionSettings>;
    const storedRepeatEveryHours = Math.trunc(Number(parsed.repeatEveryHours) || 0);
    const repeatEveryHours = Math.min(12, Math.max(0, storedRepeatEveryHours));
    const days = Array.isArray(parsed.days)
      ? parsed.days.filter((day) => Number.isInteger(day) && day >= 0 && day <= 6)
      : defaultScheduleSettings.days;

    return {
      ...defaultScheduleSettings,
      ...parsed,
      enabled: Boolean(parsed.enabled),
      onlyStale: Boolean(parsed.onlyStale),
      time: typeof parsed.time === "string" && /^\d{2}:\d{2}$/.test(parsed.time) ? parsed.time : "09:00",
      endTime: typeof parsed.endTime === "string" && /^\d{2}:\d{2}$/.test(parsed.endTime) ? parsed.endTime : "18:00",
      days: days.length ? days : defaultScheduleSettings.days,
      repeatEveryHours,
    };
  } catch {
    return defaultScheduleSettings;
  }
};

const parseSkuInput = (value: string) => {
  const candidates = value
    .normalize("NFKC")
    .toUpperCase()
    .split(/[\r\n\t,;]+/)
    .map((item) => item.trim())
    .flatMap((item) => {
      const words = item.split(/\s+/);
      return words.length > 1 && words.every((word) => /\d/.test(word) && /^[A-Z0-9._/-]{2,80}$/.test(word)) ? words : [item];
    })
    .filter((item) => /^[A-Z0-9._/ -]{2,80}$/.test(item));
  return [...new Set(candidates)];
};

const parseApiDateTime = (value: string) =>
  new Date(/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value) ? value : `${value}Z`);

const dateTimeFormat = (month: "short" | "2-digit") => new Intl.DateTimeFormat("pt-BR", {
  timeZone: "Etc/GMT+3", day: "2-digit", month, year: "2-digit", hour: "2-digit", minute: "2-digit",
});
const fullDateTime = dateTimeFormat("short");
const compactDateTime = dateTimeFormat("2-digit");

const formatDateTime = (value?: string | null) => {
  if (!value) return "Nunca";
  const date = parseApiDateTime(value);
  if (Number.isNaN(date.getTime())) return "Nunca";
  return fullDateTime.format(date);
};

const formatCompactDateTime = (value?: string | null) => {
  if (!value) return "Sem execução";
  const date = parseApiDateTime(value);
  if (Number.isNaN(date.getTime())) return "Sem execução";
  return compactDateTime.format(date);
};

const getAuthToken = () =>
  readMigratedStorageValue(AUTH_TOKEN_STORAGE_KEY, legacyStorageKeys("auth-token")) || "";

const authorizedHeaders = (initial?: HeadersInit) => {
  const headers = new Headers(initial);
  const token = getAuthToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  return headers;
};

const apiErrorMessage = (data: unknown, fallback: string) => {
  if (
    data &&
    typeof data === "object" &&
    "detail" in data &&
    typeof data.detail === "string"
  ) {
    return data.detail;
  }
  return fallback;
};

export const HeroSection = () => {
  const [activeTab, setActiveTab] = useState(0);
  const [analyticsMode, setAnalyticsMode] = useState<AnalyticsView>("overview");
  const [analyticsMenuOpen, setAnalyticsMenuOpen] = useState(false);
  const [selectedAnalyticsRow, setSelectedAnalyticsRow] = useState<ComparisonRow | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [loginOpen, setLoginOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [integrationsOpen, setIntegrationsOpen] = useState(false);
  const [extractionsOpen, setExtractionsOpen] = useState(false);
  const [administrationOpen, setAdministrationOpen] = useState(false);
  const [adminEditorOpen, setAdminEditorOpen] = useState(false);
  const [skuSelectorOpen, setSkuSelectorOpen] = useState(false);
  const [skuSelectorTarget, setSkuSelectorTarget] = useState<"search" | "extraction" | "priority">("search");
  const [accountOpen, setAccountOpen] = useState(false);
  const [loginUser, setLoginUser] = useState("");
  const [loginPassword, setLoginPassword] = useState("");
  const [authError, setAuthError] = useState("");
  const [authLoading, setAuthLoading] = useState(false);
  const [showLoginPassword, setShowLoginPassword] = useState(false);
  const [currentUser, setCurrentUser] = useState<AuthUser | null>(null);
  const currentUserRole = resolvedUserRole(currentUser);
  const canManageAdvancedExtraction = hasFullAccess(currentUserRole);
  const [recoveryAdmin, setRecoveryAdmin] = useState(false);
  const extractionJobStorageKey = `${EXTRACTION_JOB_STORAGE_KEY}:${currentUser?.id ?? "guest"}`;
  const [adminUsers, setAdminUsers] = useState<AuthUser[]>([]);
  const [selectedAdminUser, setSelectedAdminUser] = useState<AuthUser | null>(null);
  const [adminUsername, setAdminUsername] = useState("");
  const [adminPassword, setAdminPassword] = useState("");
  const [adminRole, setAdminRole] = useState<UserRole>("viewer");
  const [adminLoading, setAdminLoading] = useState(false);
  const [adminSaving, setAdminSaving] = useState(false);
  const [adminError, setAdminError] = useState("");
  const userArchiveInput = useRef<HTMLInputElement>(null);
  const [transferringUsers, setTransferringUsers] = useState(false);
  const [userTransferStatus, setUserTransferStatus] = useState("");
  const [adminSearch, setAdminSearch] = useState("");
  const [adminPage, setAdminPage] = useState(1);
  const [showAdminPassword, setShowAdminPassword] = useState(false);
  const [adminDeleteTarget, setAdminDeleteTarget] = useState<AuthUser | null>(null);
  const [adminDeleteError, setAdminDeleteError] = useState("");
  const [adminAvatarDraft, setAdminAvatarDraft] = useState<string | null | undefined>(undefined);
  const [adminEditorTab, setAdminEditorTab] = useState<AdminEditorTab>("access");
  const [avatarCropOpen, setAvatarCropOpen] = useState(false);
  const [avatarCropSource, setAvatarCropSource] = useState("");
  const [avatarCropZoom, setAvatarCropZoom] = useState(1);
  const [avatarCropX, setAvatarCropX] = useState(0);
  const [avatarCropY, setAvatarCropY] = useState(0);
  const [avatarCropError, setAvatarCropError] = useState("");
  const [avatarImageSize, setAvatarImageSize] = useState({ width: 0, height: 0 });
  const [themeMode, setThemeMode] = useState<ThemeMode>(() => parseTheme(window.localStorage.getItem(THEME_STORAGE_KEY)));
  const [theme, setTheme] = useState(() => resolveTheme(themeMode));
  const [settingsTab, setSettingsTab] = useState<SettingsTab>("general");
  const [extractionTab, setExtractionTab] = useState<ExtractionTab>("extract");
  const [metadataFooter, setMetadataFooter] = useState<HTMLDivElement | null>(null);
  const [scheduleError, setScheduleError] = useState("");
  const schedule = useAutosavedSettings(getInitialScheduleSettings, setScheduleError);
  const scheduleSettings = schedule.value;
  const [interfacePreferences, setInterfacePreferences] = useState<InterfacePreferences>(getInterfacePreferences);
  const [activeIntegrationProvider, setActiveIntegrationProvider] = useState<"mercado_livre" | "shopee">("mercado_livre");
  const [skuInput, setSkuInput] = useState("");
  const [skuStatusItems, setSkuStatusItems] = useState<SkuStatusItem[]>([]);
  const skuStatusRequest = useRef<AbortController | null>(null);
  const [latestExtractionAt, setLatestExtractionAt] = useState<string | null>(null);
  const [lastStartedJob, setLastStartedJob] = useState<Pick<ExtractionJob, "started_at" | "mode" | "total_skus"> | null>(null);
  const [databaseItems,setDatabaseItems]=useState<SkuStatusItem[]>([]);
  const [databasePage,setDatabasePage]=useState(1);
  const [databaseTotal,setDatabaseTotal]=useState(0);
  const [databaseLoading,setDatabaseLoading]=useState(true);
  const [databaseRevision,setDatabaseRevision]=useState(0);
  const [databaseTransferBusy,setDatabaseTransferBusy]=useState(false);
  const databaseImportRef=useRef<HTMLInputElement>(null);
  const [extractionStores,setExtractionStores]=useState<string[]>([]);
  const [extractionSellers,setExtractionSellers]=useState<SellerSelection>({});
  const [exportFrom,setExportFrom]=useState("");
  const [exportDialog, setExportDialog] = useState(false);
  const [exportSections, setExportSections] = useState(["database", "offers", "analytics", "lead_time", "history"]);
  const [executionCluster, setExecutionCluster] = useState("");
  const [executionClusters, setExecutionClusters] = useState<string[]>([]);
  const [followExecutionSaved, setFollowExecutionSaved] = useState(false);
  const lastScheduledFilters = useRef("");
  const [scheduleFilterError, setScheduleFilterError] = useState("");
  const [exportTo,setExportTo]=useState("");
  const [searchPostals,setSearchPostals]=useState<string[]>([]);
  const [postalDialogOpen,setPostalDialogOpen]=useState(false);
  const [skuDatabaseFilter, setSkuDatabaseFilter] = useState("");
  const [databaseQuery, setDatabaseQuery] = useState("");
  const [deletingSku, setDeletingSku] = useState<string | null>(null);
  const [extractionRunning, setExtractionRunning] = useState(false);
  const [extractionProgress, setExtractionProgress] = useState("");
  const [extractionPostals, setExtractionPostals] = useState("");
  const [exportingComplete, setExportingComplete] = useState(false);
  const [activeExtractionJob, setActiveExtractionJob] = useState<ExtractionJob | null>(null);
  const latestExecution = activeExtractionJob?.started_at &&
    (!lastStartedJob?.started_at || parseApiDateTime(activeExtractionJob.started_at) >= parseApiDateTime(lastStartedJob.started_at))
    ? activeExtractionJob : lastStartedJob;
  const extractionHasActiveJob=Boolean(activeExtractionJob&&isExtractionJobActive(activeExtractionJob));

  const [accessActionBusy, setAccessActionBusy] = useState<string | null>(null);
  const [accessFeedback, setAccessFeedback] = useState<{ jobId: string; store: string; message: string } | null>(null);
  const accessActionMessage = accessFeedback?.jobId === activeExtractionJob?.id &&
    activeExtractionJob?.waiting_access?.some(entry => entry.store === accessFeedback?.store && entry.status === "waiting")
    ? accessFeedback?.message ?? "" : "";
  useEffect(() => {
    if (!accessFeedback) return;
    const timer = window.setTimeout(() => setAccessFeedback(null), 6000);
    return () => window.clearTimeout(timer);
  }, [accessFeedback]);
  const [extractionConnectionLost, setExtractionConnectionLost] = useState(false);
  const [cancelRequest, setCancelRequest] = useState<{ jobId: string; pending: boolean; error?: string } | null>(null);
  const [extractionError, setExtractionError] = useState("");
  const control = useAutosavedSettings(defaultCrawlerControl, setExtractionError);
  const crawlerControl = control.value;
  const [refreshingSku, setRefreshingSku] = useState<string | null>(null);
  const [refreshingAllSkus, setRefreshingAllSkus] = useState(false);
  const [selectedSearchSkus, setSelectedSearchSkus] = useState<string[]>([]);
  const accountRef = useRef<HTMLDivElement>(null);
  const avatarFileInputRef = useRef<HTMLInputElement>(null);
  const avatarDragRef = useRef<{ pointerId: number; clientX: number; clientY: number; x: number; y: number } | null>(null);
  const themeTransitionTimerRef = useRef<number | null>(null);
  const {
    productName,
    products,
    comparisonRows,
    loading,
    lastQuery,
    databaseSearch,
    searchCleared,
    searchError,
    setProductName,
    handleSearch,
  } = useHeroSection(searchPostals, `${currentUser?.id ?? "guest"}:${resolvedUserRole(currentUser)}`);

  useEffect(() => {
    legacyStorageKeys("auth-user").forEach((key) => window.localStorage.removeItem(key));
    const token = getAuthToken();
    if (!token) return;

    let active = true;
    let recoveryAccessChecked = false;
    let retryTimer: number | undefined;
    const restoreUser = async () => {
      if (!active || getAuthToken() !== token) return;
      try {
        const response = await fetch(`${getApiBaseUrl()}/auth/me`, { headers: authorizedHeaders(), signal: AbortSignal.timeout(6000) });
        if (!active || getAuthToken() !== token) return;
        if (response.status === 401 || response.status === 403) {
          window.localStorage.removeItem(AUTH_TOKEN_STORAGE_KEY);
          setCurrentUser(null);
          setRecoveryAdmin(false);
          return;
        }
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const user = await response.json() as AuthUser;
        if (active && getAuthToken() === token) { setCurrentUser(user); setRecoveryAdmin(false); }
      } catch {
        if (active && !recoveryAccessChecked && getAuthToken() === token) {
          try {
            const response = await fetch("/server-recovery", { headers: authorizedHeaders(), cache: "no-store",
              redirect: "error", signal: AbortSignal.timeout(6000) });
            recoveryAccessChecked = [204, 401, 403, 404, 405].includes(response.status);
            if (active && getAuthToken() === token) setRecoveryAdmin(response.status === 204);
          } catch { /* Retry session restoration after a transport failure. */ }
        }
        if (active) retryTimer = window.setTimeout(() => void restoreUser(), 3000);
      }
    };
    void restoreUser();

    return () => {
      active = false;
      window.clearTimeout(retryTimer);
    };
  }, []);

  useEffect(() => {
    const closeMenus = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented && !document.querySelector("dialog:modal")) {
        if (accountRef.current?.querySelector(".account-popover")) {
          accountRef.current.querySelector<HTMLButtonElement>("button[aria-expanded]")?.focus();
        }
        setAccountOpen(false);
        setSidebarOpen(false);
      }
    };

    window.addEventListener("keydown", closeMenus);
    return () => window.removeEventListener("keydown", closeMenus);
  }, []);

  useEffect(() => () => {
    if (themeTransitionTimerRef.current !== null) {
      window.clearTimeout(themeTransitionTimerRef.current);
    }
    document.documentElement.classList.remove("theme-transition");
  }, []);

  useEffect(() => {
    window.localStorage.setItem(SCHEDULE_STORAGE_KEY, JSON.stringify(scheduleSettings));
  }, [scheduleSettings]);

  useEffect(() => {
    const closeAccountMenu = (event: PointerEvent) => {
      if (!accountRef.current?.contains(event.target as Node)) {
        setAccountOpen(false);
      }
    };

    document.addEventListener("pointerdown", closeAccountMenu, true);
    return () => document.removeEventListener("pointerdown", closeAccountMenu, true);
  }, []);

  const submitSearch = (event?: FormEvent) => {
    event?.preventDefault();
    if (!productName.trim()) return;
    if (activeTab !== 2 && activeTab !== 3) setActiveTab(0);
    setSidebarOpen(false);
    void handleSearch(
      selectedSearchSkus,
      selectedSearchSkus.length ? `${selectedSearchSkus.length} SKUs selecionados` : undefined,
    );
  };

  const openLogin = () => {
    setAccountOpen(false);
    setSidebarOpen(false);
    setAuthError("");
    setLoginOpen(true);
  };

  const closeLogin = () => {
    setLoginOpen(false);
    setAuthError("");
    setLoginPassword("");
    setShowLoginPassword(false);
  };

  const handleLogin = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (authLoading) return;
    setAuthLoading(true);
    setAuthError("");
    try {
      const response = await fetch(`${getApiBaseUrl()}/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: loginUser.trim().toUpperCase(),
          password: loginPassword,
        }),
      });
      const data = await response.json().catch(() => null) as AuthLoginResponse | { detail?: string } | null;
      if (!response.ok || !data || !("access_token" in data)) {
        throw new Error(apiErrorMessage(data, "Login ou senha inválidos."));
      }

      window.localStorage.setItem(AUTH_TOKEN_STORAGE_KEY, data.access_token);
      setCurrentUser(data.user);
      setRecoveryAdmin(false);
      setLoginUser("");
      setLoginPassword("");
      setShowLoginPassword(false);
      setLoginOpen(false);
    } catch (error) {
      setAuthError(error instanceof Error ? error.message : "Login ou senha inválidos.");
    } finally {
      setAuthLoading(false);
    }
  };

  const handleLogout = () => {
    const token = getAuthToken();
    if (token) {
      void fetch(`${getApiBaseUrl()}/auth/logout`, {
        method: "POST",
        headers: authorizedHeaders(),
      }).catch(() => undefined);
    }
    setCurrentUser(null);
    setRecoveryAdmin(false);
    setAccountOpen(false);
    setIntegrationsOpen(false);
    setAdminEditorOpen(false);
    setAdministrationOpen(false);
    window.localStorage.removeItem(AUTH_TOKEN_STORAGE_KEY);
  };

  useEffect(() => {
    if (themeMode !== "system") return;
    const media = window.matchMedia(themeMedia);
    const sync = () => {
      const next = resolveTheme(themeMode);
      document.documentElement.dataset.theme = next;
      setTheme(next);
    };
    media.addEventListener("change", sync);
    sync();
    return () => media.removeEventListener("change", sync);
  }, [themeMode]);

  const updateTheme = (nextTheme: ThemeMode) => {
    if (nextTheme === themeMode) return;

    const root = document.documentElement;
    root.classList.add("theme-transition");
    root.dataset.theme = resolveTheme(nextTheme);
    window.localStorage.setItem(THEME_STORAGE_KEY, nextTheme);
    setThemeMode(nextTheme);
    setTheme(resolveTheme(nextTheme));

    if (themeTransitionTimerRef.current !== null) {
      window.clearTimeout(themeTransitionTimerRef.current);
    }
    themeTransitionTimerRef.current = window.setTimeout(() => {
      root.classList.remove("theme-transition");
      themeTransitionTimerRef.current = null;
    }, 220);
  };

  useEffect(() => {
    setInterfacePreferences(setPreferenceUser(currentUser?.id ?? null, currentUser?.logistics_postal_code || (currentUser ? "01001000" : undefined)));
  }, [currentUser?.id]);

  const updateInterfacePreferences = (updater: (currentPreferences: InterfacePreferences) => InterfacePreferences) => {
    const nextPreferences = updater(interfacePreferences);
    setInterfacePreferences(nextPreferences);
    saveInterfacePreferences(nextPreferences);

  };

  useEffect(() => () => skuStatusRequest.current?.abort(), []);
  const loadSkuStatus = async () => {
    skuStatusRequest.current?.abort();
    const controller = new AbortController();
    skuStatusRequest.current = controller;
    try {
      const response = await fetch(`${getApiBaseUrl()}/products/skus/status`, { signal: controller.signal });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = (await response.json()) as SkuStatusResponse;
      if (!controller.signal.aborted) setSkuStatusItems(data.items || []);
    } catch (error) {
      if (controller.signal.aborted) return;
      console.error("Erro ao carregar SKUs:", error);
      setExtractionError("Não foi possível carregar os SKUs do banco.");
    } finally {
      if (!controller.signal.aborted) {
        skuStatusRequest.current = null;
      }
    }
  };

  useEffect(()=>{
    try {setSearchPostals(JSON.parse(window.localStorage.getItem(`nevetracker-search-postals:${currentUser?.id}`)||'[]'));} catch {setSearchPostals([]);}
  },[currentUser?.id]);

  useEffect(() => {
    if (skuDatabaseFilter === databaseQuery) return;
    const apply = () => { setDatabaseQuery(skuDatabaseFilter); setDatabasePage(1); };
    if (!skuDatabaseFilter) { apply(); return; }
    const timer = window.setTimeout(apply, 250);
    return () => window.clearTimeout(timer);
  }, [skuDatabaseFilter, databaseQuery]);

  useEffect(()=>{
    if(!extractionsOpen || extractionTab!=="database")return;
    setDatabaseLoading(true);
    const controller=new AbortController();
      const params=new URLSearchParams({page:String(databasePage),page_size:'50',q:databaseQuery});
      fetch(`${getApiBaseUrl()}/products/skus/status?${params}`,{signal:controller.signal,headers:authorizedHeaders()})
        .then(async response=>{if(!response.ok)throw new Error('Falha ao carregar materiais.');return response.json();})
        .then(data=>{if(controller.signal.aborted)return;setDatabaseItems(data.items||[]);setDatabaseTotal(data.total||0);if(databasePage>Math.max(1,Math.ceil(data.total/50)))setDatabasePage(Math.max(1,Math.ceil(data.total/50)));})
        .catch(error=>{if(!controller.signal.aborted)setExtractionError(String(error));})
        .finally(()=>{if(!controller.signal.aborted)setDatabaseLoading(false);});
    return()=>controller.abort();
  },[extractionsOpen,extractionTab,databasePage,databaseQuery,databaseRevision]);

  const loadCrawlerControl = () => control.load(async () => {
    const response = await fetch(`${getApiBaseUrl()}/products/crawler-control`, { headers: authorizedHeaders() });
    if (!response.ok) throw new Error("Falha ao carregar as definições de coleta.");
    const { last_extraction_at, latest_execution, ...settings } = await response.json();
    setLatestExtractionAt(last_extraction_at ?? null);
    setLastStartedJob(latest_execution ?? null);
    return { ...defaultCrawlerControl, ...settings };
  });

  const setCrawlerControl = (update: (settings: CrawlerControlSettings) => CrawlerControlSettings) => {
    const headers = authorizedHeaders({ "Content-Type": "application/json" });
    control.change(update, async settings => {
      const response = await fetch(`${getApiBaseUrl()}/products/crawler-control`, {
        method: "PUT", headers, body: JSON.stringify(settings),
      });
      const data = await response.json().catch(() => null);
      if (!response.ok || !data?.default_mode) throw new Error(apiErrorMessage(data, "Não foi possível aplicar as definições."));
      if (settings.hardware_acceleration && !data.hardware_acceleration) throw new Error("O servidor não confirmou a aceleração.");
      if (settings.precise_parallel_pages && !data.precise_parallel_pages) throw new Error("Reinicie o backend para habilitar a descoberta paralela.");
      return { ...defaultCrawlerControl, ...data };
    });
  };

  const openSettings = () => {
    setAccountOpen(false);
    setSidebarOpen(false);
    setSettingsTab("general");
    setSettingsOpen(true);
  };

  const openIntegrations = () => {
    if (!hasFullAccess(resolvedUserRole(currentUser))) return;
    setAccountOpen(false);
    setSidebarOpen(false);
    setIntegrationsOpen(true);
  };

  const openExtractions = () => {
    if (!currentUser || resolvedUserRole(currentUser) === "viewer") return;
    setAccountOpen(false);
    setSidebarOpen(false);
    setExtractionError("");
    setSkuDatabaseFilter("");
    setExtractionTab("extract");
    setExtractionsOpen(true);
    void loadCrawlerControl();
    void fetch(`${getApiBaseUrl()}/products/extraction-clusters`, { headers: authorizedHeaders() })
      .then(response => response.ok ? response.json() : null)
      .then(data => { if (data) setExecutionClusters(data.items); }).catch(() => undefined);
    if (!canManageAdvancedExtraction) return;
    setScheduleError("");
    void schedule.load(async () => {
      const response = await fetch(`${getApiBaseUrl()}/products/schedule`, { headers: authorizedHeaders() });
      if (!response.ok) throw new Error("Não foi possível carregar o agendamento.");
      const data = await response.json();
      const currentSettings = defaultScheduleSettings;
      const filters = data.execution_filters;
      lastScheduledFilters.current = filters ? JSON.stringify({
        skus: filters.skus, postal_codes: filters.postal_codes, stores: filters.stores,
        sellers: filters.sellers, cluster: filters.cluster || null,
      }) : "";
      setScheduleFilterError("");
      setFollowExecutionSaved(Boolean(filters));
      if (filters) {
        setSkuInput(filters.skus.join("\n"));
        setExtractionPostals(filters.postal_codes.join("\n"));
        setExtractionStores(filters.stores);
        setExtractionSellers(filters.sellers);
        setExecutionCluster(filters.cluster || "");
      }
      return {
        ...currentSettings,
        enabled: Boolean(data.enabled),
        onlyStale: Boolean(data.only_stale),
        followExecution: Boolean(filters),
        time: typeof data.start_time === "string" ? data.start_time : currentSettings.time,
        endTime: typeof data.end_time === "string" ? data.end_time : currentSettings.endTime,
        days: Array.isArray(data.days) && data.days.length ? data.days : currentSettings.days,
        repeatEveryHours: Math.min(12, Math.max(0, Math.trunc(Number(data.repeat_every_hours) || 0))),
        lastRunKey: typeof data.last_run_key === "string" ? data.last_run_key : undefined,
      };
    });
  };

  const loadAdminUsers = async (preferredUserId?: number) => {
    setAdminLoading(true);
    setAdminError("");
    try {
      const response = await fetch(`${getApiBaseUrl()}/auth/users`, {
        headers: authorizedHeaders(),
      });
      const data = await response.json().catch(() => null) as AuthUsersResponse | { detail?: string } | null;
      if (!response.ok || !data || !("items" in data)) {
        throw new Error(apiErrorMessage(data, "Não foi possível carregar os usuários."));
      }
      setAdminUsers(data.items);
      if (preferredUserId) {
        setSelectedAdminUser(data.items.find((user) => user.id === preferredUserId) || null);
      }
    } catch (error) {
      setAdminError(error instanceof Error ? error.message : "Não foi possível carregar os usuários.");
    } finally {
      setAdminLoading(false);
    }
  };

  const resetAdminEditor = () => {
    setSelectedAdminUser(null);
    setAdminUsername("");
    setAdminPassword("");
    setAdminRole("viewer");
    setAdminError("");
    setShowAdminPassword(false);
    setAdminDeleteTarget(null);
    setAdminDeleteError("");
    setAdminAvatarDraft(undefined);
    setAdminEditorTab("access");
    setAvatarCropOpen(false);
    setAvatarCropSource("");
    setAvatarCropError("");
  };

  const openAdministration = () => {
    if (!currentUser || resolvedUserRole(currentUser) === "viewer") return;
    setAccountOpen(false);
    setSidebarOpen(false);
    resetAdminEditor();
    setAdminEditorOpen(false);
    setAdminSearch("");
    setAdminPage(1);
    setUserTransferStatus("");
    setAdministrationOpen(true);
    void loadAdminUsers();
  };

  const closeAdministration = () => {
    setAdminEditorOpen(false);
    setAdministrationOpen(false);
    resetAdminEditor();
  };

  const transferUsers = async (file?: File) => {
    setAdminError("");
    setUserTransferStatus("");
    setTransferringUsers(true);
    try {
      const url = `${getApiBaseUrl()}/auth/users`;
      if (!file) {
        await downloadExcel(`${url}/backup`, "nevetracker-usuarios.json", authorizedHeaders());
        return;
      }
      const body = new FormData();
      body.append("file", file);
      const response = await fetch(`${url}/restore`, { method: "POST", headers: authorizedHeaders(), body });
      const data = await response.json();
      if (!response.ok) throw new Error(apiErrorMessage(data, "Não foi possível importar os usuários."));
      if (data.relogin_required) {
        handleLogout();
        setLoginOpen(true);
        return;
      }
      setCurrentUser(data.user);
      await loadAdminUsers();
      setUserTransferStatus(`Importação concluída. Contas processadas: ${data.count}. Novas: ${data.created}.`);
    } catch (error) {
      setAdminError(error instanceof Error ? error.message : "Não foi possível transferir os usuários.");
    } finally {
      setTransferringUsers(false);
    }
  };

  const openAdminCreate = () => {
    resetAdminEditor();
    setAdminEditorOpen(true);
  };

  const closeAdminEditor = () => {
    setAdminEditorOpen(false);
    resetAdminEditor();
  };

  const selectAdminUser = (user: AuthUser) => {
    setSelectedAdminUser(user);
    setAdminUsername(user.username);
    setAdminPassword("");
    setAdminRole(resolvedUserRole(user));
    setAdminError("");
    setShowAdminPassword(false);
    setAdminDeleteTarget(null);
    setAdminDeleteError("");
    setAdminAvatarDraft(undefined);
    setAdminEditorTab("access");
    setAdminEditorOpen(true);
  };

  const selectAvatarFile = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    if (!/^image\/(jpeg|png|webp)$/.test(file.type)) {
      setAdminError("Use uma imagem JPG, PNG ou WebP.");
      return;
    }
    if (file.size > 8 * 1024 * 1024) {
      setAdminError("A imagem original deve ter no máximo 8 MB.");
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      setAvatarCropSource(String(reader.result || ""));
      setAvatarCropZoom(1);
      setAvatarCropX(0);
      setAvatarCropY(0);
      setAvatarImageSize({ width: 0, height: 0 });
      setAvatarCropError("");
      setAvatarCropOpen(true);
    };
    reader.onerror = () => setAdminError("Não foi possível ler a imagem.");
    reader.readAsDataURL(file);
  };

  const applyAvatarCrop = async () => {
    if (!avatarCropSource) return;
    try {
      const image = new Image();
      image.src = avatarCropSource;
      await image.decode();
      const size = 256;
      const canvas = document.createElement("canvas");
      canvas.width = size;
      canvas.height = size;
      const context = canvas.getContext("2d");
      if (!context) throw new Error("Canvas indisponível.");
      const scale = Math.max(size / image.naturalWidth, size / image.naturalHeight) * avatarCropZoom;
      const width = image.naturalWidth * scale;
      const height = image.naturalHeight * scale;
      const previewScale = size / AVATAR_CROP_PREVIEW_SIZE;
      const left = (size - width) / 2 + avatarCropX * previewScale;
      const top = (size - height) / 2 + avatarCropY * previewScale;
      context.drawImage(image, left, top, width, height);
      setAdminAvatarDraft(canvas.toDataURL("image/jpeg", 0.86));
      setAvatarCropOpen(false);
      setAvatarCropSource("");
      setAdminError("");
    } catch {
      setAvatarCropError("Não foi possível processar esta imagem.");
    }
  };

  const clampAvatarPosition = (x: number, y: number, zoom = avatarCropZoom) => {
    if (!avatarImageSize.width || !avatarImageSize.height) return { x, y };
    const previewSize = AVATAR_CROP_PREVIEW_SIZE;
    const baseScale = Math.max(previewSize / avatarImageSize.width, previewSize / avatarImageSize.height);
    const maxX = Math.max(0, (avatarImageSize.width * baseScale * zoom - previewSize) / 2);
    const maxY = Math.max(0, (avatarImageSize.height * baseScale * zoom - previewSize) / 2);
    return {
      x: Math.max(-maxX, Math.min(maxX, x)),
      y: Math.max(-maxY, Math.min(maxY, y)),
    };
  };

  const startAvatarDrag = (event: ReactPointerEvent<HTMLDivElement>) => {
    event.currentTarget.setPointerCapture(event.pointerId);
    avatarDragRef.current = {
      pointerId: event.pointerId,
      clientX: event.clientX,
      clientY: event.clientY,
      x: avatarCropX,
      y: avatarCropY,
    };
  };

  const moveAvatarDrag = (event: ReactPointerEvent<HTMLDivElement>) => {
    const drag = avatarDragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    const position = clampAvatarPosition(
      drag.x + event.clientX - drag.clientX,
      drag.y + event.clientY - drag.clientY,
    );
    setAvatarCropX(position.x);
    setAvatarCropY(position.y);
  };

  const stopAvatarDrag = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (avatarDragRef.current?.pointerId === event.pointerId) avatarDragRef.current = null;
  };

  const zoomAvatarCrop = (event: ReactWheelEvent<HTMLDivElement>) => {
    event.preventDefault();
    const nextZoom = Math.max(1, Math.min(3, avatarCropZoom + (event.deltaY < 0 ? 0.12 : -0.12)));
    const position = clampAvatarPosition(avatarCropX, avatarCropY, nextZoom);
    setAvatarCropZoom(nextZoom);
    setAvatarCropX(position.x);
    setAvatarCropY(position.y);
  };

  const saveAdminUser = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (adminSaving) return;

    const editingUser = selectedAdminUser;
    const payload: { username?: string; password?: string; role?: UserRole; avatar_data_url?: string | null } = {};
    if (editingUser) {
      if (adminPassword) payload.password = adminPassword;
      if (
        hasFullAccess(resolvedUserRole(currentUser)) &&
        !editingUser.is_owner &&
        adminRole !== resolvedUserRole(editingUser)
      ) {
        payload.role = adminRole;
      }
      if (!(!hasFullAccess(resolvedUserRole(currentUser)) && resolvedUserRole(editingUser) !== "viewer" && editingUser.id !== currentUser?.id) && adminAvatarDraft !== undefined) payload.avatar_data_url = adminAvatarDraft;
      if (!Object.keys(payload).length) {
        setAdminError("Altere a foto, a senha ou as permissões.");
        return;
      }
    } else {
      payload.username = adminUsername.trim().toUpperCase();
      payload.password = adminPassword;
      payload.role = hasFullAccess(resolvedUserRole(currentUser)) ? adminRole : "viewer";
      if (adminAvatarDraft !== undefined) payload.avatar_data_url = adminAvatarDraft;
    }

    setAdminSaving(true);
    setAdminError("");
    try {
      const response = await fetch(
        editingUser
          ? `${getApiBaseUrl()}/auth/users/${editingUser.id}`
          : `${getApiBaseUrl()}/auth/users`,
        {
          method: editingUser ? "PATCH" : "POST",
          headers: authorizedHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify(payload),
        },
      );
      const data = await response.json().catch(() => null) as AuthUser | { detail?: string } | null;
      if (!response.ok || !data || !("username" in data)) {
        throw new Error(apiErrorMessage(data, "Não foi possível salvar o usuário."));
      }

      if (editingUser?.id === currentUser?.id && adminPassword) {
        handleLogout();
        return;
      }
      if (editingUser?.id === currentUser?.id) setCurrentUser(data);

      setAdminPassword("");
      await loadAdminUsers();
      setSelectedAdminUser(null);
      setAdminEditorOpen(false);
    } catch (error) {
      setAdminError(error instanceof Error ? error.message : "Não foi possível salvar o usuário.");
    } finally {
      setAdminSaving(false);
    }
  };

  const deleteAdminUser = async (user: AuthUser) => {
    if (adminSaving) return;

    setAdminSaving(true);
    setAdminDeleteError("");
    try {
      const response = await fetch(`${getApiBaseUrl()}/auth/users/${user.id}`, {
        method: "DELETE",
        headers: authorizedHeaders(),
      });
      if (!response.ok) {
        const data = await response.json().catch(() => null) as { detail?: string } | null;
        throw new Error(apiErrorMessage(data, "Não foi possível remover o usuário."));
      }
      setAdminDeleteTarget(null);
      resetAdminEditor();
      setAdminEditorOpen(false);
      await loadAdminUsers();
    } catch (error) {
      setAdminDeleteError(error instanceof Error ? error.message : "Não foi possível remover o usuário.");
    } finally {
      setAdminSaving(false);
    }
  };

  const generateAdminPassword = () => {
    const characters = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#$%";
    const randomValues = new Uint32Array(14);
    window.crypto.getRandomValues(randomValues);
    setAdminPassword(
      Array.from(randomValues, (value) => characters[value % characters.length]).join(""),
    );
    setShowAdminPassword(true);
    setAdminError("");
  };

  const toggleScheduleDay = (day: number) => {
    setScheduleSettings((currentSettings) => {
      const days = currentSettings.days.includes(day)
        ? currentSettings.days.length > 1
          ? currentSettings.days.filter((selectedDay) => selectedDay !== day)
          : currentSettings.days
        : [...currentSettings.days, day];

      return { ...currentSettings, days };
    });
  };

  const executionFilters = useMemo(() => ({
    skus: parseSkuInput(skuInput),
    postal_codes: [...new Set(extractionPostals.split(/[\s,;]+/).filter(Boolean))],
    stores: extractionStores,
    sellers: Object.fromEntries(Object.entries(extractionSellers).filter(([store]) => !extractionStores.length || extractionStores.includes(store))),
    cluster: executionCluster || null,
  }), [skuInput, extractionPostals, extractionStores, extractionSellers, executionCluster]);

  useEffect(() => {
    if (!canManageAdvancedExtraction || !followExecutionSaved || !currentUser?.id) return;
    const body = JSON.stringify(executionFilters);
    if (body === lastScheduledFilters.current) { setScheduleFilterError(""); return; }
    if (executionFilters.postal_codes.some(cep => !/^\d{5}-?\d{3}$/.test(cep))) {
      setScheduleFilterError("Os filtros do agendamento só serão atualizados quando todos os CEPs tiverem oito dígitos.");
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      // An aborted request may already have committed on the server.
      lastScheduledFilters.current = "";
      void fetch(`${getApiBaseUrl()}/products/schedule/execution`, {
        method: "PUT", signal: controller.signal, headers: authorizedHeaders({ "Content-Type": "application/json" }),
        body,
      }).then(async response => {
        if (!response.ok) throw new Error();
        const { saved } = await response.json();
        if (controller.signal.aborted) return;
        if (saved) lastScheduledFilters.current = body;
        setScheduleFilterError(saved ? "" : "Os filtros não foram aplicados ao agendamento. Confira se a opção está ativa e se você é o responsável pelo agendamento.");
      }).catch(() => { if (!controller.signal.aborted) setScheduleFilterError("Não foi possível sincronizar os filtros da execução."); });
    }, 300);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [canManageAdvancedExtraction, executionFilters, currentUser?.id, followExecutionSaved]);

  const setScheduleSettings = (update: (previous: ScheduledExtractionSettings) => ScheduledExtractionSettings) => {
    const headers = authorizedHeaders({ "Content-Type": "application/json" });
    schedule.change(update, async settings => {
      const response = await fetch(`${getApiBaseUrl()}/products/schedule`, {
        method: "PUT", headers,
        body: JSON.stringify({
          enabled: settings.enabled,
          start_time: settings.time,
          end_time: settings.endTime,
          days: settings.days,
          repeat_every_hours: settings.repeatEveryHours,
          only_stale: settings.onlyStale,
          execution_filters: settings.followExecution ? executionFilters : null,
          force_refresh: true,
          postal_code: "01001000",
        }),
      });
      if (!response.ok) throw new Error(apiErrorMessage(await response.json().catch(() => null), "Não foi possível aplicar o agendamento."));
      lastScheduledFilters.current = settings.followExecution ? JSON.stringify(executionFilters) : "";
      setScheduleFilterError("");
      setFollowExecutionSaved(Boolean(settings.followExecution));
      return settings;
    });
  };

  const runExtractions = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const skus = parseSkuInput(skuInput);
    const postals = [...new Set(extractionPostals.split(/[\s,;]+/).filter(Boolean))];
    if (postals.some((value) => !/^\d{5}-?\d{3}$/.test(value))) {
      setExtractionError("Informe CEPs com oito dígitos, separados por linha, espaço ou vírgula.");
      return;
    }

    if (!skus.length && !executionCluster) {
      setExtractionError("Informe um SKU ou escolha um cluster.");
      return;
    }

    if (extractionRunning) {
      setExtractionError("Ja existe uma fila de extracao em andamento.");
      return;
    }

    setExtractionRunning(true);
    setExtractionProgress(`0 de ${skus.length}`);
    setExtractionError("");

    try {
      const response = await fetch(`${getApiBaseUrl()}/products/extraction-jobs`, {
        method: "POST",
        headers: authorizedHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          ...executionFilters,
          force_refresh: true,
          refresh_if_stale: false,
          postal_code: "01001000",
          scope: "all",
          mode: (await control.saved()).default_mode,
        }),
      });
      const data = await response.json().catch(() => null) as ExtractionJob | { detail?: string } | null;
      if (!response.ok || !data || !("id" in data)) {
        throw new Error(apiErrorMessage(data, `HTTP ${response.status}`));
      }
      setActiveExtractionJob(data);
      setExtractionProgress(`${data.processed_skus} de ${data.total_skus}`);
      window.localStorage.setItem(extractionJobStorageKey, data.id);
    } catch (error) {
      console.error("Erro ao extrair SKUs:", error);
      setExtractionError(error instanceof Error ? error.message : "Falha ao extrair SKUs.");
      setExtractionRunning(false);
      setExtractionProgress("");
    }
  };

  const refreshSingleSku = async (sku: string) => {
    if (refreshingSku || extractionRunning) return;
    setRefreshingSku(sku);
    setExtractionRunning(true);
    setExtractionProgress("0 de 1");
    setExtractionError("");
    try {
      const response = await fetch(`${getApiBaseUrl()}/products/extraction-jobs`, {
        method: "POST",
        headers: authorizedHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          skus: [sku],
          force_refresh: true,
          postal_code: "01001000",
          scope: "all",
          mode: (await control.saved()).default_mode,
        }),
      });
      const data = await response.json().catch(() => null) as ExtractionJob | { detail?: string } | null;
      if (!response.ok || !data || !("id" in data)) {
        throw new Error(apiErrorMessage(data, `HTTP ${response.status}`));
      }
      setActiveExtractionJob(data);
      window.localStorage.setItem(extractionJobStorageKey, data.id);
    } catch (error) {
      setExtractionError(error instanceof Error ? error.message : "Falha ao atualizar o SKU.");
      setRefreshingSku(null);
      setExtractionRunning(false);
      setExtractionProgress("");
    }
  };

  const deleteLocalSku = async (sku: string) => {
    if (deletingSku || extractionRunning) return;
    setDeletingSku(sku);
    setExtractionError("");
    try {
      const response = await fetch(
        `${getApiBaseUrl()}/products/skus/${encodeURIComponent(sku)}`,
        { method: "DELETE", headers: authorizedHeaders() },
      );
      const data = await response.json().catch(() => null) as { detail?: string } | null;
      if (!response.ok) {
        throw new Error(apiErrorMessage(data, "Não foi possível excluir o SKU."));
      }
      setSkuStatusItems((items) => items.filter((item) => item.sku !== sku));
      setDatabaseRevision(value=>value+1);
      window.dispatchEvent(new CustomEvent(LOCAL_DATA_CHANGED,{detail:{sku}}));
      setSelectedSearchSkus((items) => items.filter((item) => item !== sku));
    } catch (error) {
      setExtractionError(error instanceof Error ? error.message : "Não foi possível excluir o SKU.");
    } finally {
      setDeletingSku(null);
    }
  };

  const refreshAllSkus = async () => {
    if (!databaseTotal || refreshingAllSkus || extractionRunning || (activeExtractionJob && isExtractionJobActive(activeExtractionJob))) return;

    setRefreshingAllSkus(true);
    setExtractionRunning(true);
    setExtractionProgress(`0 de ${databaseTotal}`);
    setExtractionError("");

    try {
      const response = await fetch(`${getApiBaseUrl()}/products/extraction-jobs/database`, {
        method: "POST",
        headers: authorizedHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          force_refresh: true,
          refresh_if_stale: false,
          postal_code: "01001000",
          scope: "all",
          mode: (await control.saved()).default_mode,
        }),
      });
      const data = await response.json().catch(() => null) as ExtractionJob | { detail?: string } | null;
      if (!response.ok || !data || !("id" in data)) {
        throw new Error(apiErrorMessage(data, `HTTP ${response.status}`));
      }
      setActiveExtractionJob(data);
      window.localStorage.setItem(extractionJobStorageKey, data.id);
    } catch (error) {
      setExtractionError(error instanceof Error ? error.message : "Falha ao atualizar o banco local.");
      setRefreshingAllSkus(false);
      setExtractionRunning(false);
      setExtractionProgress("");
    }
  };

  const exportComplete = async () => {
    if (exportingComplete) return;
    setExportingComplete(true); setExtractionError("");
    const params = new URLSearchParams();
    if (activeExtractionJob) params.set("job_id",activeExtractionJob.id);
    if (exportFrom) params.set("date_from",exportFrom);
    if (exportTo) params.set("date_to",exportTo);
    exportSections.forEach(section => params.append("section", section));
    try { await downloadExcel(`${getApiBaseUrl()}/analysis/export/all?${params}`, "nevetracker-visoes-completas.xlsx", authorizedHeaders(), 600_000); setExportDialog(false); }
    catch (reason) { setExtractionError(reason instanceof Error ? reason.message : "Falha ao exportar."); }
    finally { setExportingComplete(false); }
  };

  const downloadDatabase = async () => {
    setDatabaseTransferBusy(true);setExtractionError("");
    try {
      const url = `${getApiBaseUrl()}/products/database/backup`;
      const response = await fetch(`${url}/ticket`, {
        method: "POST", headers: authorizedHeaders(), signal: AbortSignal.timeout(15_000),
      });
      const data = await response.json().catch(() => null);
      if (!response.ok || !data?.ticket) throw new Error(apiErrorMessage(data, "Falha ao preparar o download."));
      const link = document.createElement("a");
      link.href = `${url}/download/${encodeURIComponent(data.ticket)}`;
      link.download = "nevetracker-banco-completo.db";
      document.body.appendChild(link);
      link.click();
      link.remove();
    }
    catch(reason){setExtractionError(reason instanceof Error?reason.message:"Falha ao baixar banco.");}
    finally{setDatabaseTransferBusy(false);}
  };

  const importDatabase = async (event:ChangeEvent<HTMLInputElement>) => {
    const file=event.target.files?.[0];event.target.value="";
    if(!file)return;
    if(!window.confirm("Substituir todo o banco pelo arquivo selecionado? Uma cópia de segurança será salva antes da importação. As contas e senhas do arquivo serão usadas; entre novamente após importar."))return;
    setDatabaseTransferBusy(true);setExtractionError("");
    const controller=new AbortController();const timer=window.setTimeout(()=>controller.abort(),300_000);
    try{
      const data=new FormData();data.append("file",file);
      const response=await fetch(`${getApiBaseUrl()}/products/database/restore`,{method:"POST",headers:authorizedHeaders(),body:data,signal:controller.signal});
      const result=await response.json() as {detail?:string};
      if(!response.ok)throw new Error(result.detail||"Falha ao importar banco.");
      handleLogout();window.location.reload();
    }catch(reason){setExtractionError(reason instanceof Error?reason.message:"Falha ao importar banco.");}
    finally{window.clearTimeout(timer);setDatabaseTransferBusy(false);}
  };

  const resolveExtractionAccess = async (store: string, action: "open" | "confirm") => {
    if (!activeExtractionJob || activeExtractionJob.owner_user_id !== currentUser?.id) return;
    const jobId = activeExtractionJob.id;
    setAccessActionBusy(store); setAccessFeedback(null);
    try {
      const response = await fetch(`${getApiBaseUrl()}/products/extraction-jobs/${activeExtractionJob.id}/access/${store}/${action}`, { method: "POST", headers: authorizedHeaders() });
      const data = await response.json() as { status?: string; message?: string; detail?: string };
      if (!response.ok) throw new Error(data.detail || "Não foi possível verificar o acesso.");
      if (data.message) setAccessFeedback({ jobId, store, message: data.message });
    } catch (reason) { setAccessFeedback({ jobId, store, message: reason instanceof Error ? reason.message : "Falha ao verificar acesso." }); }
    finally { setAccessActionBusy(null); }
  };

  const canCancelActiveExtraction = Boolean(currentUser && activeExtractionJob &&
    (activeExtractionJob.owner_user_id === currentUser.id || hasFullAccess(resolvedUserRole(currentUser))));
  const currentCancelRequest = cancelRequest?.jobId === activeExtractionJob?.id ? cancelRequest : null;
  const [pauseRequest, setPauseRequest] = useState<{ jobId: string; pending: boolean; error?: string } | null>(null);
  const currentPauseRequest = pauseRequest?.jobId === activeExtractionJob?.id ? pauseRequest : null;
  const canPauseActiveExtraction = Boolean(currentUser && activeExtractionJob &&
    (activeExtractionJob.owner_user_id === currentUser.id ||
      (activeExtractionJob.owner_user_id == null && canManageAdvancedExtraction)));
  const finishedJobId = useRef<string | null>(null);

  const toggleExtractionPause = async () => {
    const job = activeExtractionJob;
    if (!job || !canPauseActiveExtraction || !isExtractionJobActive(job) ||
        job.cancel_requested || currentPauseRequest?.pending || currentCancelRequest?.pending) return;
    const { id: jobId } = job;
    const action = job.status === "paused" ? "resume" : "pause";
    setPauseRequest({ jobId, pending: true });
    try {
      const response = await fetch(`${getApiBaseUrl()}/products/extraction-jobs/${jobId}/${action}`, {
        method: "POST", headers: authorizedHeaders(), signal: AbortSignal.timeout(8000),
      });
      const result = await response.json().catch(() => null);
      if (!response.ok || !result?.id) {
        throw new Error(apiErrorMessage(result, "Não foi possível alterar a pausa da extração."));
      }
      setActiveExtractionJob(current => current?.id === jobId && isExtractionJobActive(current)
        ? { ...result, observed_skus: result.observed_skus ?? current.observed_skus } : current);
      setPauseRequest(null);
    } catch (error) {
      setPauseRequest({ jobId, pending: false, error: error instanceof Error ? error.message : "Falha ao comunicar com o backend." });
    }
  };
  const finishExtraction = useCallback((job: ExtractionJob) => {
    finishedJobId.current = job.id;
    setActiveExtractionJob(job);
    setExtractionRunning(false);
    setExtractionConnectionLost(false);
    setExtractionProgress("");
    setRefreshingAllSkus(false);
    setRefreshingSku(null);
    window.localStorage.removeItem(extractionJobStorageKey);
    setDatabaseRevision(value => value + 1);
  }, [extractionJobStorageKey]);

  const cancelActiveExtraction = async () => {
    if (!activeExtractionJob || !isExtractionJobActive(activeExtractionJob) || !canCancelActiveExtraction ||
        activeExtractionJob.cancel_requested || currentCancelRequest?.pending) return;
    const jobId = activeExtractionJob.id;
    setCancelRequest({ jobId, pending: true });
    try {
      const response = await fetch(
        `${getApiBaseUrl()}/products/extraction-jobs/${jobId}/cancel`,
        { method: "POST", headers: authorizedHeaders(), signal: AbortSignal.timeout(15_000) },
      );
      const data = await response.json().catch(() => null) as ExtractionJob | { detail?: string } | null;
      if (!response.ok || !data || !("id" in data)) {
        throw new Error(apiErrorMessage(data, `HTTP ${response.status}`));
      }
      if (isExtractionJobActive(data)) {
        setActiveExtractionJob(current => current?.id === jobId && isExtractionJobActive(current) ? data : current);
      } else {
        finishExtraction(data);
      }
      setCancelRequest(null);
    } catch (error) {
      const message = error instanceof Error && error.name === "TimeoutError"
        ? "O servidor demorou para confirmar o cancelamento. Confira o estado da extração e tente novamente."
        : error instanceof Error ? error.message : "Falha ao cancelar a fila.";
      setCancelRequest({ jobId, pending: false, error: message });
    }
  };

  useEffect(() => {
    if (!currentUser || resolvedUserRole(currentUser) === "viewer") {
      setActiveExtractionJob(null); setExtractionRunning(false); setRefreshingSku(null); setRefreshingAllSkus(false); setExtractionConnectionLost(false);
      return;
    }
    let disposed = false;
    let retryTimer: number | undefined;

    const restoreJob = async () => {
      const storedJobId = window.localStorage.getItem(extractionJobStorageKey);
      const storedUrl = storedJobId
        ? `${getApiBaseUrl()}/products/extraction-jobs/${storedJobId}`
        : null;

      try {
        let job: ExtractionJob | null = null;
        const activeResponse=await fetch(`${getApiBaseUrl()}/products/extraction-jobs/active`,{headers:authorizedHeaders()});
        if(!activeResponse.ok)throw new Error("Não foi possível consultar a extração em andamento.");
        const activeData=await activeResponse.json() as ActiveExtractionJobResponse;
        job=activeData.job||null;
        if (!job && storedUrl) {
          const storedResponse = await fetch(storedUrl, { headers: authorizedHeaders() });
          if (storedResponse.ok) job = await storedResponse.json() as ExtractionJob;
        }
        if (disposed) return;
        if (!job || (job.id === finishedJobId.current && isExtractionJobActive(job))) {
          retryTimer=window.setTimeout(()=>void restoreJob(),5000);return;
        }
        setExtractionConnectionLost(false);
        setActiveExtractionJob(job);
        if (isExtractionJobActive(job)) {
          setExtractionRunning(true);
          setExtractionProgress(job.mode === "precise"
            ? `${job.visited_skus} visitados`
            : `${job.processed_skus} de ${job.total_skus}`);
          setRefreshingAllSkus(job.kind === "database");
          window.localStorage.setItem(extractionJobStorageKey, job.id);
        } else {
          window.localStorage.removeItem(extractionJobStorageKey);
          retryTimer=window.setTimeout(()=>void restoreJob(),5000);
        }
      } catch {
        if (!disposed) retryTimer = window.setTimeout(() => void restoreJob(), 3000);
      }
    };

    void restoreJob();
    return () => {
      disposed = true;
      if (retryTimer) window.clearTimeout(retryTimer);
    };
  }, [currentUser?.id, currentUser?.role,extractionHasActiveJob]);

  useEffect(() => {
    if (!currentUser || resolvedUserRole(currentUser) === "viewer" || !activeExtractionJob || !isExtractionJobActive(activeExtractionJob)) return;
    const jobId = activeExtractionJob.id;
    let disposed = false;
    let timer: number | undefined;
    let nextResultCount = 0;

    const pollJob = async () => {
      try {
        const countResults = Date.now() >= nextResultCount;
        const response = await fetch(`${getApiBaseUrl()}/products/extraction-jobs/${jobId}?include_metrics=${countResults}`, {
          headers: authorizedHeaders(),
        });
        if (response.status === 401 || response.status === 403) {
          if (!disposed) { setActiveExtractionJob(null); setExtractionRunning(false); setCurrentUser(null); }
          return;
        }
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        let job = await response.json() as ExtractionJob;
        if (disposed || finishedJobId.current === job.id) return;
        if (countResults) nextResultCount = Date.now() + 30_000;
        setExtractionConnectionLost(false);
        setExtractionError("");

        if (!isExtractionJobActive(job)) {
          if (job.status === "cancelled") {
            finishExtraction(job);
            return;
          }
          try {
            const completedResponse = await fetch(
              `${getApiBaseUrl()}/products/extraction-jobs/${jobId}?include_items=true`,
              { headers: authorizedHeaders() },
            );
            if (completedResponse.ok) job = await completedResponse.json() as ExtractionJob;
            else setExtractionError("A extração terminou, mas os detalhes do resultado não puderam ser carregados.");
          } catch {
            setExtractionError("A extração terminou, mas os detalhes do resultado não puderam ser carregados.");
          }
          if (disposed) return;
          finishExtraction(job);
          return;
        }
        setActiveExtractionJob(previous => job.observed_skus === undefined && previous?.id === job.id
          ? { ...job, observed_skus: previous.observed_skus } : job);
        setExtractionRunning(true);
        setExtractionProgress(job.mode === "precise"
          ? `${job.visited_skus} visitados`
          : `${job.processed_skus} de ${job.total_skus}`);
        setRefreshingAllSkus(job.kind === "database");
      } catch (error) {
        if (!disposed) {
          console.error("Erro ao acompanhar fila de extracao:", error);
          setExtractionConnectionLost(true);
          setExtractionRunning(false);
          setRefreshingAllSkus(false);
          setRefreshingSku(null);
          setExtractionError("Sem conexao com o backend. Aguardando reconexao para consultar a fila.");
        }
      }
      if (!disposed) timer = window.setTimeout(pollJob, document.hidden ? 12_000 : 3_000);
    };

    timer = window.setTimeout(pollJob, 500);
    return () => {
      disposed = true;
      if (timer) window.clearTimeout(timer);
    };
  }, [activeExtractionJob?.id, activeExtractionJob?.status, activeExtractionJob?.cancel_requested, currentUser?.id, currentUser?.role, finishExtraction]);

  const openSkuSelector = (target: "search" | "extraction" | "priority" = "search") => {
    setSidebarOpen(false);
    setSkuSelectorTarget(target);
    setSkuSelectorOpen(true);
  };

  const searchSelectedSkus = (skus: string[]) => {
    if (skuSelectorTarget === "priority") {
      setCrawlerControl(current => ({ ...current, priority_skus: skus }));
      setSkuSelectorOpen(false);
      return;
    }
    if (skuSelectorTarget === "extraction") {
      setSkuInput(skus.join("\n"));
      setExtractionError("");
      setSkuSelectorOpen(false);
      return;
    }
    const label = `${skus.length} ${skus.length === 1 ? "SKU selecionado" : "SKUs selecionados"}`;
    setSelectedSearchSkus(skus);
    setProductName(label);
    setSkuSelectorOpen(false);
    if (activeTab !== 2 && activeTab !== 3) setActiveTab(0);
    setSidebarOpen(false);
    void handleSearch(skus, label);
  };

  useEffect(() => {
    if (!currentUser && [2, 3].includes(activeTab)) setActiveTab(0);
    if (!canManageAdvancedExtraction && (extractionTab === "control" || extractionTab === "schedule")) setExtractionTab("extract");
  }, [currentUser?.id, canManageAdvancedExtraction, activeTab, extractionTab]);

  const switchTab = (index: number) => {
    setSelectedAnalyticsRow(null);
    setActiveTab(!currentUser && [2, 3].includes(index) ? 0 : index);
    setSidebarOpen(false);
    if (sidebarOpen) setAnalyticsMenuOpen(false);
  };

  const toggleAnalyticsMenu = () => {
    const desktop = window.matchMedia("(min-width: 1024px)").matches;
    if (desktop ? sidebarCollapsed : !sidebarOpen) {
      if (desktop) setSidebarCollapsed(false);
      else setSidebarOpen(true);
      setAnalyticsMenuOpen(true);
      return;
    }
    setAnalyticsMenuOpen(open => !open);
  };

  const toggleSidebar = () => {
    setAnalyticsMenuOpen(false);
    if (window.matchMedia("(min-width: 1024px)").matches) {
      setSidebarCollapsed((collapsed) => !collapsed);
      return;
    }

    setSidebarOpen((open) => !open);
  };

  const normalizedSkuDatabaseFilter = skuDatabaseFilter.trim().toLowerCase();
  const visibleDatabaseSkuItems = databaseItems;
  const visibleAdminUsers = adminUsers.filter((user) => {
    const term = adminSearch.trim().toLowerCase();
    return user.username.toLowerCase().includes(term);
  });
  const adminTotalPages = Math.max(1, Math.ceil(visibleAdminUsers.length / ADMIN_USERS_PAGE_SIZE));
  const effectiveAdminPage = Math.min(adminPage, adminTotalPages);
  const adminPageStart = (effectiveAdminPage - 1) * ADMIN_USERS_PAGE_SIZE;
  const paginatedAdminUsers = visibleAdminUsers.slice(
    adminPageStart,
    adminPageStart + ADMIN_USERS_PAGE_SIZE,
  );
  const adminVisiblePageCount = Math.min(5, adminTotalPages);
  const adminFirstVisiblePage = Math.max(
    1,
    Math.min(effectiveAdminPage - 2, adminTotalPages - adminVisiblePageCount + 1),
  );
  const adminVisiblePages = Array.from(
    { length: adminVisiblePageCount },
    (_, index) => adminFirstVisiblePage + index,
  );
  const adminAvatarValue = adminAvatarDraft === undefined
    ? selectedAdminUser?.avatar_data_url
    : adminAvatarDraft;
  const adminAvatarName = selectedAdminUser?.username || adminUsername;
  const scheduleSummary = getScheduleSummary(scheduleSettings);
  const canUseExtractions = Boolean(currentUser && currentUserRole !== "viewer");
  const canManageIntegrations = hasFullAccess(currentUserRole);
  const canManageUsers = Boolean(currentUser && currentUserRole !== "viewer");
  const pendingPreciseSku = activeExtractionJob?.kind === "single" &&
    activeExtractionJob.mode === "precise" &&
    !isExtractionJobActive(activeExtractionJob) &&
    activeExtractionJob.items?.[0]?.message.includes("Cobertura parcial")
      ? activeExtractionJob.items[0].sku
      : null;
  const adminTargetLocked = Boolean(
    selectedAdminUser &&
    !hasFullAccess(currentUserRole) &&
    resolvedUserRole(selectedAdminUser) !== "viewer" &&
    selectedAdminUser.id !== currentUser?.id,
  );
  const canDeleteAdminUser = (user: AuthUser) => Boolean(
    !user.is_owner &&
    user.id !== currentUser?.id &&
    (hasFullAccess(currentUserRole) || resolvedUserRole(user) === "viewer")
  );
  // Polling the extraction queue and editing dialogs should not repaint the results underneath.
  const signedIn = Boolean(currentUser);
  const workspace = useMemo(() => {
    const refresh = () => void handleSearch(selectedSearchSkus, selectedSearchSkus.length ? `${selectedSearchSkus.length} SKUs selecionados` : undefined);
    const errorPanel = searchError && <div className="search-failure">
      <p role="alert">{searchError}</p>
      <button type="button" className="toolbar-button" onClick={refresh}><RefreshCw size={15} />Tentar novamente</button>
    </div>;
    if (errorPanel && !products.length && (activeTab === 0 || activeTab === 1)) return errorPanel;
    return <>{products.length > 0 && activeTab !== 3 && errorPanel}<SlidingTabs
      activeTab={activeTab}
      onTabChange={setActiveTab}
      analyticsMode={analyticsMode}
      searchPostals={searchPostals}
      selectedRow={selectedAnalyticsRow}
      setSelectedRow={setSelectedAnalyticsRow}
      loading={loading}
      products={products}
      comparisonRows={comparisonRows}
      lastQuery={lastQuery}
      databaseSearch={databaseSearch}
      searchCleared={searchCleared}
      searchFailure={!products.length && errorPanel}
      isAuthenticated={signedIn}
      onRefresh={refresh}
      analyticsMap={signedIn ? (stores) => <Suspense fallback={viewLoading}><FreightMap query={productName} selectedSkus={selectedSearchSkus} sources={stores} canRefresh={canUseExtractions} headers={authorizedHeaders} /></Suspense> : undefined}
      analyticsReport={(mode, stores, brands, controls) => <Suspense fallback={viewLoading}><AnalysisReports mode={mode} query={databaseSearch.text} selectedSkus={databaseSearch.skus} sources={stores} brands={brands} {...controls} /></Suspense>}
    /></>;
  }, [activeTab, analyticsMode, selectedAnalyticsRow, productName, selectedSearchSkus, canUseExtractions, handleSearch, searchError, loading, products, comparisonRows, lastQuery, databaseSearch, searchCleared, signedIn, searchPostals]);

  return (
    <div className={`app-shell ${sidebarCollapsed ? "app-shell--sidebar-collapsed" : ""}`}>
      {sidebarOpen && (
        <button
          type="button"
          className="fixed inset-0 z-40 bg-slate-950/30 backdrop-blur-[2px] lg:hidden"
          aria-label="Fechar navegação"
          onClick={() => { setSidebarOpen(false); setAnalyticsMenuOpen(false); }}
        />
      )}

      <BackendRecoveryToast canReconnect={currentUser ? hasFullAccess(currentUserRole) : recoveryAdmin} />
      <aside className={`app-sidebar ${sidebarOpen ? "app-sidebar--open" : ""}`}>
        <div className="app-sidebar__brand">
          <img src={theme === "dark" ? logoWhiteUrl : logoUrl} alt="NeveTracker" className="h-8 w-auto" />
            <button
              type="button"
              aria-label="Alternar navegação"
              className="icon-only-button icon-button sidebar-toggle"
              onClick={toggleSidebar}
            >
              <span className="flex lg:hidden">
                {sidebarOpen ? <PanelLeft size={19} /> : <PanelLeftDashed size={19} />}
              </span>
              <span className="hidden lg:flex">
                {sidebarCollapsed ? <PanelLeftDashed size={19} /> : <PanelLeft size={19} />}
              </span>
            </button>
        </div>

        <div className="app-sidebar__content flex min-h-0 flex-1 flex-col px-3 py-5">
          <p className="sidebar-label">Workspace</p>
          <nav className="sidebar-nav mt-2" aria-label="Navegação principal">
            {navigation.filter((item) => currentUser || ![2, 3].includes(item.tab)).map((item) => {
              const Icon = item.icon;
              const active = activeTab === item.tab;
              if (item.tab === 2) return (
                <div key={item.label} className="sidebar-analytics">
                  <button type="button" className={`sidebar-item ${active ? "sidebar-item--active" : ""}`}
                    aria-label={item.label} data-tooltip={item.label} aria-expanded={analyticsMenuOpen}
                    aria-controls="analytics-sidebar-views" onClick={toggleAnalyticsMenu}>
                    <span className="sidebar-item__icon"><Icon size={18} strokeWidth={2} /></span>
                    <span className="sidebar-analytics__label">
                      <span className="text-[13.5px] font-semibold leading-5">{item.label}</span>
                      <ChevronRight size={14} aria-hidden="true" />
                    </span>
                  </button>
                  <ul id="analytics-sidebar-views" className="sidebar-analytics__views" hidden={!analyticsMenuOpen}>
                    {analyticsViews.map(({ key, label }) => (
                      <li key={key}>
                        <button type="button" className="sidebar-analytics__view" id={`analytics-sidebar-${key}`}
                          aria-label={label} data-tooltip={label}
                          aria-current={active && !selectedAnalyticsRow && analyticsMode === key ? "page" : undefined}
                          onClick={() => { setAnalyticsMode(key); switchTab(2); }}>
                          {label}
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
              );

              return (
                <button
                  key={item.label}
                  type="button"
                  onClick={() => switchTab(item.tab)}
                  aria-label={item.label}
                  aria-current={active ? "page" : undefined}
                  data-tooltip={item.label}
                  className={`sidebar-item ${active ? "sidebar-item--active" : ""}`}
                >
                  <span className="sidebar-item__icon">
                    <Icon size={18} strokeWidth={2} />
                  </span>
                  <span className="min-w-0 text-left">
                    <span className="block text-[13.5px] font-semibold leading-5">{item.label}</span>
                  </span>
                </button>
              );
            })}
          </nav>

          <div ref={accountRef} className="account-menu-root mt-auto pt-4" onBlur={(event) => {
            if (event.relatedTarget instanceof Node && !event.currentTarget.contains(event.relatedTarget)) setAccountOpen(false);
          }}>
            <button
              type="button"
              onClick={() => setAccountOpen((open) => !open)}
              aria-label={currentUser ? `Conta de ${currentUser.username}` : "Entrar na conta"}
              data-tooltip={currentUser ? `Conta de ${currentUser.username}` : "Entrar na conta"}
              aria-expanded={accountOpen}
              aria-controls={accountOpen ? "account-actions" : undefined}
              className="flex w-full items-center gap-3 rounded-lg px-2 py-2 text-left transition-colors hover:bg-[var(--surface-subtle)]"
            >
              <span className="account-avatar">
                {currentUser?.avatar_data_url
                  ? <img src={currentUser.avatar_data_url} alt="" />
                  : currentUser ? currentUser.username.slice(0, 2) : <UserRound size={17} />}
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate text-xs font-semibold text-[var(--foreground)]">
                  {currentUser?.username || "Entrar na conta"}
                </span>
              </span>
            </button>
            {accountOpen && (
              <div id="account-actions" className="account-popover" onClickCapture={event => {
                // The menu item disappears when its dialog opens. Leave a persistent focus target.
                if ((event.target as Element).closest("button")) accountRef.current?.querySelector<HTMLButtonElement>("button[aria-expanded]")?.focus({ preventScroll: true });
              }}>
                {!currentUser && (
                  <button type="button" className="account-popover__item" onClick={openLogin}>
                    <LogIn size={15} />
                    Entrar
                  </button>
                )}
                {currentUser && (
                  <>
                    {canUseExtractions && (
                      <button type="button" className="account-popover__item" onClick={openExtractions}>
                        <Download size={15} />
                        Extrações
                      </button>
                    )}
                    {canManageIntegrations && (
                      <button type="button" className="account-popover__item" onClick={openIntegrations}>
                        <Plug size={15} />
                        Integrações
                      </button>
                    )}
                    {canManageUsers && (
                      <button type="button" className="account-popover__item" onClick={openAdministration}>
                        <ShieldCheck size={15} />
                        Administração
                      </button>
                    )}
                  </>
                )}
                <button type="button" className="account-popover__item" onClick={openSettings}>
                  <Settings size={15} />
                  Configurações
                </button>
                {currentUser && (
                  <button
                    type="button"
                    onClick={handleLogout}
                    className="account-popover__item"
                  >
                    <LogOut size={15} />
                    Encerrar sessão
                  </button>
                )}
              </div>
            )}
          </div>
        </div>
      </aside>

      <section className="app-main">
        <header className="app-header">
          <div className="header-search-group">
            <form onSubmit={submitSearch} className="header-search">
              <input
                type="search"
                value={productName}
                onChange={(event) => {
                  setSelectedSearchSkus([]);
                  setProductName(event.target.value);
                }}
                placeholder="Buscar produto ou modelo"
                aria-label="Buscar produtos"
              />
              {selectedSearchSkus.length > 0 && (
                <button
                  type="button"
                  className="icon-only-button header-search-clear"
                  onClick={() => {
                    setSelectedSearchSkus([]);
                    setProductName("");
                  }}
                  aria-label="Limpar SKUs selecionados"
                  data-tooltip="Limpar SKUs"
                >
                  <X size={14} />
                </button>
              )}
            </form>
            <div className="header-search-tools">
              <button
                type="button"
                className="icon-button"
                onClick={() => openSkuSelector("search")}
                aria-label="Selecionar SKUs do banco local"
                data-tooltip="Selecionar SKUs"
              >
                <SkuSelectionIcon count={selectedSearchSkus.length} />
              </button>
            {currentUser && <button type="button" className="icon-button" aria-label="Definir CEPs da pesquisa" data-tooltip="Definir CEPs" onClick={()=>setPostalDialogOpen(true)}><MapPin size={18}/>{searchPostals.length>0&&<span className="filter-count">{searchPostals.length}</span>}</button>}
            </div>
          </div>
          {canUseExtractions && activeExtractionJob && isExtractionJobActive(activeExtractionJob) && (
            <div className="header-extraction-status">
              <ExtractionProgressToast
                key={activeExtractionJob.id} job={activeExtractionJob} title={extractionJobTitle(activeExtractionJob)}
                startedAt={parseApiDateTime(activeExtractionJob.started_at || activeExtractionJob.created_at).getTime()}
                currentUserId={currentUser?.id} canCancel={canCancelActiveExtraction} cancelPending={!!currentCancelRequest?.pending}
                cancelError={currentCancelRequest?.error} connectionLost={extractionConnectionLost} accessBusy={accessActionBusy}
                canPause={canPauseActiveExtraction} pausePending={!!currentPauseRequest?.pending}
                pauseError={currentPauseRequest?.error} onTogglePause={() => void toggleExtractionPause()}
                accessMessage={accessActionMessage} onCancel={() => void cancelActiveExtraction()}
                onResolveAccess={(store, action) => void resolveExtractionAccess(store, action)}
              />
            </div>
          )}
        </header>

        <main className="app-content app-content--fixed">
          {workspace}
        </main>
      </section>

      {loginOpen && (
        <DialogBackdrop aria-label="Acesso" onDismiss={closeLogin}>
          <form
            onSubmit={handleLogin}
            className="auth-dialog"
          >
            <div className="flex items-start justify-between gap-4">
              <div>
                <h2 className="text-lg font-semibold text-[var(--foreground)]">Acesso</h2>
                <p className="mt-1 text-sm text-[var(--muted)]">Use suas credenciais para continuar.</p>
              </div>
              <button type="button" className="icon-only-button icon-button" onClick={closeLogin} aria-label="Fechar">
                <X size={17} />
              </button>
            </div>

            <label className="form-field mt-6">
              <span>Login</span>
              <input
                type="text"
                value={loginUser}
                required
                minLength={3}
                maxLength={40}
                onChange={(event) => {
                  setLoginUser(event.target.value);
                  setAuthError("");
                }}
                autoComplete="username"
                data-dialog-autofocus
              />
            </label>
            <label className="form-field mt-4">
              <span>Senha</span>
              <div className="password-input">
                <input
                  type={showLoginPassword ? "text" : "password"}
                  value={loginPassword}
                  required
                  minLength={4}
                  maxLength={200}
                  onChange={(event) => {
                    setLoginPassword(event.target.value);
                    setAuthError("");
                  }}
                  autoComplete="current-password"
                />
                <button className="icon-only-button"
                  type="button"
                  onClick={() => setShowLoginPassword((visible) => !visible)}
                  aria-label={showLoginPassword ? "Ocultar senha" : "Mostrar senha"}
                  data-tooltip={showLoginPassword ? "Ocultar senha" : "Mostrar senha"}
                >
                  {showLoginPassword ? <EyeOff size={16} /> : <Eye size={16} />}
                </button>
              </div>
            </label>

            {authError && <p className="auth-error">{authError}</p>}

            <div className="mt-6 flex justify-end gap-2">
              <button type="submit" className="button-primary async-button" disabled={authLoading}>
                <span className={authLoading ? "async-button__content async-button__content--hidden" : "async-button__content"}>
                  Entrar
                </span>
                {authLoading && (
                  <span className="async-button__loader" aria-hidden="true">
                    <OrbitingSpheres size={16} className="animate-spin" />
                  </span>
                )}
              </button>
            </div>
          </form>
        </DialogBackdrop>
      )}

      {administrationOpen && canManageUsers && (
        <DialogBackdrop aria-label="Administração de usuários" onDismiss={closeAdministration}>
          <section
            className="workspace-dialog workspace-dialog--admin-list"
          >
            <div className="dialog-header">
              <div>
                <h2>Administração</h2>
              </div>
              <button type="button" className="icon-only-button icon-button" onClick={closeAdministration} aria-label="Fechar">
                <X size={17} />
              </button>
            </div>

            <div className="admin-user-pane">
              <div className="admin-directory-toolbar">
                <div className="result-search">
                  <Search size={15} />
                  <div className="admin-search-input">
                    <input
                    type="search"
                    value={adminSearch}
                    onChange={(event) => {
                      setAdminSearch(event.target.value);
                      setAdminPage(1);
                    }}
                    aria-label="Buscar usuário"
                    />
                    {!adminSearch && <span aria-hidden="true">Buscar</span>}
                  </div>
                  {adminSearch && (
                    <button className="icon-only-button"
                      type="button"
                      onClick={() => {
                        setAdminSearch("");
                        setAdminPage(1);
                      }}
                      aria-label="Limpar busca"
                    >
                      <X size={14} />
                    </button>
                  )}
                </div>
                <div className="admin-directory-actions">
                  {hasFullAccess(currentUserRole) && <>
                    <button type="button" className="icon-only-button button-secondary" aria-label="Exportar usuários" data-tooltip="Exportar usuários" disabled={transferringUsers} onClick={() => void transferUsers()}><Download size={15}/></button>
                    <button type="button" className="icon-only-button button-secondary" aria-label="Importar usuários" data-tooltip="Importar usuários" disabled={transferringUsers} onClick={() => userArchiveInput.current?.click()}><Upload size={15}/></button>
                    <input hidden type="file" ref={userArchiveInput} accept=".json,application/json" aria-label="Arquivo de usuários" onChange={(event) => {
                      const file = event.target.files?.[0];
                      event.target.value = "";
                      if (file && window.confirm("Importar as contas deste arquivo? Contas com o mesmo login terão seus dados e senhas atualizados.")) void transferUsers(file);
                    }} />
                  </>}
                  <button type="button" className="button-primary admin-create-button" onClick={openAdminCreate}>
                    <UserPlus size={15} />
                    Criar usuário
                  </button>
                </div>
              </div>

              <div className="admin-user-list">
                {adminLoading && !adminUsers.length ? (
                  <p className="admin-empty">Carregando usuários...</p>
                ) : paginatedAdminUsers.length ? (
                  paginatedAdminUsers.map((user) => {
                    return (
                      <div
                        key={user.id}
                        className={selectedAdminUser?.id === user.id ? "admin-user-row admin-user-row--active" : "admin-user-row"}
                      >
                        <button type="button" className="admin-user-row__main" onClick={() => selectAdminUser(user)}>
                          <span className="admin-user-avatar">
                            {user.avatar_data_url
                              ? <img src={user.avatar_data_url} alt="" />
                              : user.username.slice(0, 2)}
                          </span>
                          <span className="min-w-0 flex-1">
                            <strong>{user.username}</strong>
                            <small>{userRoleLabel(user)}</small>
                          </span>
                        </button>
                        {resolvedUserRole(user) !== "viewer" && (
                          <span
                            className="admin-user-role-icon"
                            aria-label={userRoleLabel(user)}
                            data-tooltip={userRoleLabel(user)}
                          >
                            {resolvedUserRole(user) === "governor"
                              ? <Shield size={15} />
                              : <ShieldCheck size={15} />}
                          </span>
                        )}
                        {canDeleteAdminUser(user) && (
                          <button
                            type="button"
                            className="icon-only-button admin-user-delete"
                            disabled={adminSaving}
                            onClick={() => {
                              setAdminDeleteTarget(user);
                              setAdminDeleteError("");
                            }}
                            aria-label={`Remover ${user.username}`}
                            data-tooltip="Remover usuário"
                          >
                            <Trash2 size={15} />
                          </button>
                        )}
                      </div>
                    );
                  })
                ) : (
                  <p className="admin-empty">Nenhum usuário encontrado.</p>
                )}
              </div>
              {visibleAdminUsers.length > 0 && (
                <div className="panel-footer panel-footer--pagination admin-pagination">
                  <nav className="pagination" aria-label="Paginação de usuários">
                    <button className="icon-only-button"
                      type="button"
                      onClick={() => setAdminPage(effectiveAdminPage - 1)}
                      disabled={effectiveAdminPage <= 1}
                      aria-label="Página anterior"
                    >
                      <ChevronLeft size={15} />
                    </button>
                    {adminVisiblePages.map((pageNumber) => (
                      <button
                        key={pageNumber}
                        type="button"
                        className={pageNumber === effectiveAdminPage ? "pagination__page pagination__page--active" : "pagination__page"}
                        onClick={() => setAdminPage(pageNumber)}
                        aria-current={pageNumber === effectiveAdminPage ? "page" : undefined}
                      >
                        {pageNumber}
                      </button>
                    ))}
                    <button className="icon-only-button"
                      type="button"
                      onClick={() => setAdminPage(effectiveAdminPage + 1)}
                      disabled={effectiveAdminPage >= adminTotalPages}
                      aria-label="Próxima página"
                    >
                      <ChevronRight size={15} />
                    </button>
                  </nav>
                </div>
              )}
              {!adminEditorOpen && adminError && <p className="auth-error admin-directory-message">{adminError}</p>}
              {!adminEditorOpen && userTransferStatus && <p role="status" className="admin-directory-message">{userTransferStatus}</p>}
            </div>
          </section>
        </DialogBackdrop>
      )}

      {administrationOpen && adminEditorOpen && canManageUsers && (
        <DialogBackdrop aria-label={selectedAdminUser ? "Gerenciar usuário" : "Novo usuário"} className="dialog-backdrop dialog-backdrop--nested" onDismiss={closeAdminEditor}>
          <section
            className={selectedAdminUser
              ? "workspace-dialog workspace-dialog--admin-editor workspace-dialog--admin-manage"
              : "workspace-dialog workspace-dialog--admin-editor workspace-dialog--admin-create"}
          >
            <div className="dialog-header">
              <div>
                <h2>{selectedAdminUser ? "Gerenciar usuário" : "Novo usuário"}</h2>
              </div>
              <button type="button" className="icon-only-button icon-button" onClick={closeAdminEditor} aria-label="Fechar">
                <X size={17} />
              </button>
            </div>

            <form className="admin-access-form" onSubmit={saveAdminUser}>
              <div className="admin-editor__content">
              {selectedAdminUser && (
                <div className="admin-editor__head">
                  <div className="admin-editor__identity">
                    <span className="admin-editor-avatar">
                      {adminAvatarValue
                        ? <img src={adminAvatarValue} alt="Foto de perfil" />
                        : adminAvatarName.slice(0, 2)}
                      <button
                        type="button"
                        className="admin-avatar-edit-button admin-avatar-edit-button--compact"
                        disabled={adminTargetLocked}
                        onClick={() => {
                          if (adminAvatarValue) {
                            setAdminAvatarDraft(null);
                          } else {
                            avatarFileInputRef.current?.click();
                          }
                        }}
                        aria-label={adminAvatarValue ? "Remover foto de perfil" : "Trocar foto"}
                        data-tooltip={adminAvatarValue ? "Remover foto" : "Trocar foto"}
                      >
                        {adminAvatarValue ? <Trash2 size={10} /> : <Camera size={10} />}
                      </button>
                    </span>
                    <div>
                      <h3>{selectedAdminUser.username}</h3>
                      <small>Último acesso: {formatDateTime(selectedAdminUser.last_login)}</small>
                    </div>
                  </div>
                  {selectedAdminUser.is_owner && <span className="admin-role-badge">Administrador</span>}
                  <input
                    ref={avatarFileInputRef}
                    type="file"
                    className="sr-only"
                    accept="image/jpeg,image/png,image/webp"
                    onChange={selectAvatarFile}
                  />
                </div>
              )}

              {!selectedAdminUser?.is_owner && (
                <div className="admin-editor-tabs" role="tablist" aria-label="Dados do usuário">
                  <button type="button" role="tab" aria-selected={adminEditorTab === "access"} className={adminEditorTab === "access" ? "admin-editor-tab admin-editor-tab--active" : "admin-editor-tab"} onClick={() => setAdminEditorTab("access")}>
                    <KeyRound size={14} /> Acesso
                  </button>
                  <button type="button" role="tab" aria-selected={adminEditorTab === "profile"} className={adminEditorTab === "profile" ? "admin-editor-tab admin-editor-tab--active" : "admin-editor-tab"} onClick={() => setAdminEditorTab("profile")}>
                    <Shield size={14} /> Permissões
                  </button>
                </div>
              )}

              {adminEditorTab === "access" && (
                <div className="admin-editor-panel">
                  <label className="form-field">
                    <span>Login</span>
                    <input
                      type="text"
                      value={adminUsername}
                      disabled={Boolean(selectedAdminUser)}
                      minLength={3}
                      maxLength={40}
                      pattern="[A-Za-z0-9._-]+"
                      onChange={(event) => {
                        setAdminUsername(event.target.value.toUpperCase());
                        setAdminError("");
                      }}
                      autoComplete="off"
                    />
                  </label>

                  <label className="form-field">
                    <span>{selectedAdminUser ? "Nova senha" : "Senha"}</span>
                    <div className="password-input">
                  <input
                    type={showAdminPassword ? "text" : "password"}
                    value={adminPassword}
                    disabled={adminTargetLocked}
                    minLength={4}
                    maxLength={200}
                    onChange={(event) => {
                      setAdminPassword(event.target.value);
                      setAdminError("");
                    }}
                    autoComplete="new-password"
                  />
                  <button className="icon-only-button"
                    type="button"
                    disabled={adminTargetLocked}
                    onClick={() => setShowAdminPassword((visible) => !visible)}
                    aria-label={showAdminPassword ? "Ocultar senha" : "Mostrar senha"}
                    data-tooltip={showAdminPassword ? "Ocultar senha" : "Mostrar senha"}
                  >
                    {showAdminPassword ? <EyeOff size={16} /> : <Eye size={16} />}
                  </button>
                    </div>
                    {!adminTargetLocked && (
                      <span className="password-field-tools password-field-tools--end">
                        <button type="button" onClick={generateAdminPassword}>
                          <RefreshCw size={13} />
                          Gerar senha
                        </button>
                      </span>
                    )}
                  </label>
                </div>
              )}

              {adminEditorTab === "profile" && hasFullAccess(currentUserRole) && !selectedAdminUser?.is_owner && (
                <label className="settings-field admin-role-field">
                  <span>Perfil</span>
                  <StyledSelect
                    value={adminRole === "developer" ? "governor" : adminRole}
                    ariaLabel="Perfil de acesso"
                    options={[
                      { value: "administrator", label: "Administrador" },
                      { value: "governor", label: "Governante" },
                      { value: "viewer", label: "Visualizador" },
                    ]}
                    onChange={(role) => {
                      setAdminRole(role as UserRole);
                      setAdminError("");
                    }}
                  />
                </label>
              )}

              {adminEditorTab === "profile" && !hasFullAccess(currentUserRole) && !selectedAdminUser?.is_owner && (
                <div className="admin-profile-static">
                  <span>Perfil</span>
                  <strong>Visualizador</strong>
                </div>
              )}

              {adminEditorTab === "profile" && adminTargetLocked && (
                <p className="admin-notice">Governantes só podem gerenciar Visualizadores e a própria conta.</p>
              )}
              {adminError && <p className="auth-error">{adminError}</p>}
              </div>

              <div className="modal-action-footer admin-editor__actions">
                <button type="submit" className="button-primary async-button" disabled={adminSaving || adminTargetLocked}>
                  <span className={adminSaving ? "async-button__content async-button__content--hidden" : "async-button__content"}>
                    {selectedAdminUser ? "Salvar" : "Criar usuário"}
                  </span>
                  {adminSaving && (
                    <span className="async-button__loader" aria-hidden="true">
                      <OrbitingSpheres size={16} className="animate-spin" />
                    </span>
                  )}
                </button>
              </div>
            </form>
          </section>
        </DialogBackdrop>
      )}

      {administrationOpen && adminEditorOpen && avatarCropOpen && canManageUsers && (
        <DialogBackdrop aria-label="Ajustar foto de perfil" className="dialog-backdrop dialog-backdrop--nested dialog-backdrop--avatar-crop" onDismiss={() => setAvatarCropOpen(false)}>
          <section
            className="workspace-dialog workspace-dialog--avatar-crop"
          >
            <div className="dialog-header">
              <div>
                <h2>Ajustar foto</h2>
              </div>
              <button type="button" className="icon-only-button icon-button" onClick={() => setAvatarCropOpen(false)} aria-label="Fechar">
                <X size={17} />
              </button>
            </div>

            <div
              className="avatar-crop-preview"
              aria-label="Prévia do recorte"
              onPointerDown={startAvatarDrag}
              onPointerMove={moveAvatarDrag}
              onPointerUp={stopAvatarDrag}
              onPointerCancel={stopAvatarDrag}
              onWheel={zoomAvatarCrop}
            >
              <img
                src={avatarCropSource}
                alt="Prévia da foto"
                draggable={false}
                onLoad={(event) => setAvatarImageSize({ width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight })}
                style={{
                  transform: `translate(${avatarCropX}px, ${avatarCropY}px) scale(${avatarCropZoom})`,
                }}
              />
              <span className="avatar-crop-grid" aria-hidden="true" />
            </div>
            {avatarCropError && <p className="auth-error">{avatarCropError}</p>}
            <div className="modal-action-footer avatar-crop-actions">
              <button type="button" className="button-secondary" onClick={() => setAvatarCropOpen(false)}>Cancelar</button>
              <button type="button" className="button-primary" onClick={() => void applyAvatarCrop()}>Aplicar</button>
            </div>
          </section>
        </DialogBackdrop>
      )}

      {administrationOpen && adminDeleteTarget && canManageUsers && (
        <DialogBackdrop role="alertdialog" aria-labelledby="admin-delete-title" aria-describedby="admin-delete-description" className="dialog-backdrop dialog-backdrop--nested dialog-backdrop--confirmation"
          onDismiss={() => {
            if (adminSaving) return;
            setAdminDeleteTarget(null);
            setAdminDeleteError("");
          }}>
          <section
            className="workspace-dialog workspace-dialog--confirmation"
          >
            <h2 id="admin-delete-title">Excluir usuário?</h2>
            <p id="admin-delete-description">
              O acesso de <strong>{adminDeleteTarget.username}</strong> será removido permanentemente.
            </p>
            {adminDeleteError && <p className="auth-error">{adminDeleteError}</p>}
            <div className="confirmation-actions">
              <button
                type="button"
                className="button-secondary"
                disabled={adminSaving}
                onClick={() => {
                  setAdminDeleteTarget(null);
                  setAdminDeleteError("");
                }}
              >
                Cancelar
              </button>
              <button
                type="button"
                className="button-primary async-button"
                disabled={adminSaving}
                onClick={() => void deleteAdminUser(adminDeleteTarget)}
              >
                <span className={adminSaving ? "async-button__content async-button__content--hidden" : "async-button__content"}>
                  Excluir
                </span>
                {adminSaving && (
                  <span className="async-button__loader" aria-hidden="true">
                    <OrbitingSpheres size={16} className="animate-spin" />
                  </span>
                )}
              </button>
            </div>
          </section>
        </DialogBackdrop>
      )}

      {skuSelectorOpen && (
        <SkuPickerDialog
          initialSelection={skuSelectorTarget === "priority" ? crawlerControl.priority_skus : skuSelectorTarget === "extraction" ? parseSkuInput(skuInput) : selectedSearchSkus}
          action={skuSelectorTarget !== "search" ? "Usar SKUs" : "Pesquisar"}
          allowEmpty={skuSelectorTarget === "priority"}
          actionBusy={skuSelectorTarget === "search" && loading}
          onApply={searchSelectedSkus}
          onDismiss={() => setSkuSelectorOpen(false)}
        />
      )}

      {settingsOpen && (
        <DialogBackdrop aria-label="Configurações" onDismiss={() => setSettingsOpen(false)}>
          <section
            className="workspace-dialog workspace-dialog--settings"
          >
            <div className="dialog-header">
              <div>
                <h2>Configurações</h2>
              </div>
              <button type="button" className="icon-only-button icon-button" onClick={() => setSettingsOpen(false)} aria-label="Fechar">
                <X size={17} />
              </button>
            </div>

            <div className="modal-workspace settings-workspace">
              <div className="modal-sidebar settings-tabs" role="tablist" aria-label="Áreas de configurações">
                <button type="button" role="tab" aria-selected={settingsTab === "general"} className={settingsTab === "general" ? "extraction-tab extraction-tab--active" : "extraction-tab"} onClick={() => setSettingsTab("general")}>
                  <Settings size={15} />
                  Geral
                </button>
                <button type="button" role="tab" aria-selected={settingsTab === "about"} className={settingsTab === "about" ? "extraction-tab extraction-tab--active" : "extraction-tab"} onClick={() => setSettingsTab("about")}>
                  <Info size={15} />
                  Sobre
                </button>
              </div>

              <div className="modal-content-panel">
                <div className="modal-content-scroll settings-panel">
                  {settingsTab === "general" && (
                    <section className="settings-section" role="tabpanel">
                      <div className="settings-grid settings-grid--rows">
                        <div className="settings-field settings-theme">
                          <span>Tema</span>
                          <ThemeSelector value={themeMode} onChange={updateTheme} />
                        </div>
                        <label className="settings-field">
                          <span>Formato monetário</span>
                          <StyledSelect
                            value={interfacePreferences.currency}
                            ariaLabel="Formato monetário"
                            options={regionFormatOptions}
                            onChange={(currency) => updateInterfacePreferences((currentPreferences) => ({
                              ...currentPreferences,
                              currency,
                              locale: regionFormatOptions.find((option) => option.value === currency)?.locale || "pt-BR",
                            }))}
                          />
                        </label>
                      </div>
                    </section>
                  )}
                  {settingsTab === "about" && (
                    <section className="settings-about" role="tabpanel">
                      <strong className="settings-about__title">NeveTracker</strong>
                      <div className="settings-about__copyright">
                        <p>Copyright © 2026 Mateus Lopes</p>
                        <p>Todos os direitos reservados.</p>
                      </div>
                      <div className="settings-about__group">
                        <h3>Informações Legais</h3>
                        <a
                          className="settings-about__link"
                          href="https://github.com/Etamus/NeveTracker/blob/main/LICENSE.txt"
                          target="_blank"
                          rel="noreferrer"
                        >
                          <Scale size={16} aria-hidden="true" />
                          <span>Licença</span>
                        </a>
                      </div>
                    </section>
                  )}
                </div>
              </div>
            </div>
          </section>
        </DialogBackdrop>
      )}

      {canManageIntegrations && (
        <DialogBackdrop key={currentUser?.id} open={integrationsOpen} aria-label="Integrações" onDismiss={() => setIntegrationsOpen(false)}>
          <section
            className="workspace-dialog workspace-dialog--integrations"
          >
            <div className="dialog-header">
              <div>
                <h2>Integrações</h2>
              </div>
              <button type="button" className="icon-only-button icon-button" onClick={() => setIntegrationsOpen(false)} aria-label="Fechar">
                <X size={17} />
              </button>
            </div>

            <div className="modal-workspace integration-workspace">
              <nav className="modal-sidebar integration-sidebar" aria-label="Provedores de integração">
                <div className="modal-sidebar__group">
                  <span>Contas das lojas</span>
                  {(["mercado_livre", "shopee"] as const).map(store => (
                    <button key={store} type="button" aria-pressed={activeIntegrationProvider === store}
                      className={activeIntegrationProvider === store ? "modal-sidebar__item modal-sidebar__item--active" : "modal-sidebar__item"}
                      onClick={() => setActiveIntegrationProvider(store)}>
                      <span>{store === "shopee" ? "Shopee" : "Mercado Livre"}</span>
                    </button>
                  ))}
                </div>
              </nav>
              <div className="modal-content-panel">
                <div className="modal-content-scroll integration-modal-body">
                  {(["mercado_livre", "shopee"] as const).map(store =>
                    <BrowserAccountConnection key={store} store={store} active={integrationsOpen && store === activeIntegrationProvider} />
                  )}
                </div>
              </div>
            </div>
          </section>
        </DialogBackdrop>
      )}

      {postalDialogOpen && currentUser && <PostalCodesDialog values={searchPostals} onClose={()=>setPostalDialogOpen(false)} onSave={values=>{setSearchPostals(values);window.localStorage.setItem(`nevetracker-search-postals:${currentUser.id}`,JSON.stringify(values));}}/>}
      {extractionsOpen && canUseExtractions && (
        <DialogBackdrop aria-label="Extrações"
          onDismiss={() => {

          setExtractionsOpen(false);
        }}>
          <section
            className="workspace-dialog workspace-dialog--wide workspace-dialog--extractions"
          >
            <div className="dialog-header extraction-dialog-header">
              <div>
                <h2>Extrações</h2>
              </div>

              <button type="button" className="icon-only-button icon-button" onClick={() => {

                setExtractionsOpen(false);
              }} aria-label="Fechar">
                <X size={17} />
              </button>
            </div>

            <div className="modal-workspace extraction-workspace">
            <div className="modal-sidebar extraction-navigation"><div className="extraction-tabs" role="tablist" aria-label="Áreas de extração">
              <button
                type="button"
                role="tab"
                aria-selected={extractionTab === "extract"}
                className={extractionTab === "extract" ? "extraction-tab extraction-tab--active" : "extraction-tab"}
                onClick={() => setExtractionTab("extract")}
              >
                <Download size={15} />
                Execução
              </button>
              {canManageAdvancedExtraction && (
                <button
                  type="button"
                  role="tab"
                  aria-selected={extractionTab === "control"}
                  className={extractionTab === "control" ? "extraction-tab extraction-tab--active" : "extraction-tab"}
                  onClick={() => setExtractionTab("control")}
                >
                  <Wrench size={15} />
                  Definições
                </button>
              )}
              {canManageAdvancedExtraction && (
                <button
                  type="button"
                  role="tab"
                  aria-selected={extractionTab === "schedule"}
                  className={extractionTab === "schedule" ? "extraction-tab extraction-tab--active" : "extraction-tab"}
                  onClick={() => setExtractionTab("schedule")}
                >
                  <CalendarClock size={15} />
                  Agendamento
                </button>
              )}
              <button type="button" role="tab" aria-selected={extractionTab === "metadata"} className={extractionTab === "metadata" ? "extraction-tab extraction-tab--active" : "extraction-tab"} onClick={() => { setExtractionTab("metadata"); void loadSkuStatus(); }}><ClipboardList size={15} />Cadastros</button>
              <button
                type="button"
                role="tab"
                aria-selected={extractionTab === "database"}
                className={extractionTab === "database" ? "extraction-tab extraction-tab--active" : "extraction-tab"}
                onClick={() => setExtractionTab("database")}
              >
                <Database size={15} />
                Dados
              </button>
            </div>

            </div>

            <div className="modal-content-panel">
            <div className={`modal-content-scroll extraction-content-scroll extraction-content-scroll--${extractionTab}`}>

            {extractionTab === "extract" ? (
              <div className="extraction-panel" role="tabpanel">
                <form id="extraction-run-form" onSubmit={runExtractions} className="extraction-form extraction-form--fill">
                  <div className="execution-export-action">
                    <button type="button" className="icon-only-button icon-button" aria-label="Exportar dados" data-tooltip="Exportar dados" onClick={() => { setExtractionError(""); setExportDialog(true); }}><FileSpreadsheet size={17} /></button>
                  </div>
                  <div className="extraction-targets">
                    <div className="textarea-field">
                      <span className="textarea-field__head"><strong>Lojas</strong></span>
                      <ExtractionStoreSelect values={extractionStores} onChange={setExtractionStores} />
                    </div>
                    <div className="textarea-field">
                      <span className="textarea-field__head"><strong>Lojistas</strong></span>
                      <ExtractionSellerSelect stores={extractionStores} values={extractionSellers} onChange={setExtractionSellers} />
                    </div>
                    <div className="textarea-field">
                      <span className="textarea-field__head"><strong>Cluster</strong></span>
                      <StyledSelect ariaLabel="Cluster" value={executionCluster} onChange={setExecutionCluster}
                        options={[{ value: "", label: "Todos os clusters" }, ...executionClusters.map(cluster => ({ value: cluster, label: cluster }))]} />
                    </div>
                  </div>
                  <div className="extraction-input-grid">
                    <SpreadsheetInput label="Preenchimento manual" value={skuInput} onChange={(value) => { setSkuInput(value); setExtractionError(""); }} action={<div className="extraction-sheet-actions"><button type="button" className="icon-only-button icon-button" aria-label="Limpar SKUs" data-tooltip="Limpar preenchimento" onClick={() => { setSkuInput(""); setExtractionError(""); }}><ClearIcon /></button><button type="button" className="icon-only-button icon-button extraction-select-skus" aria-label="Selecionar SKUs" onClick={() => openSkuSelector("extraction")} data-tooltip="Selecionar SKUs do banco"><SkuSelectionIcon count={executionFilters.skus.length} /></button></div>} />
                    <SpreadsheetInput label="CEPs" kind="postal" value={extractionPostals} onChange={setExtractionPostals} action={<button type="button" className="icon-only-button icon-button" aria-label="Limpar CEPs" data-tooltip="Limpar CEPs" onClick={() => setExtractionPostals("")}><ClearIcon /></button>} />
                  </div>
                </form>

                {canManageAdvancedExtraction && followExecutionSaved && scheduleFilterError && <p role="alert" className="auth-error">{scheduleFilterError}</p>}
                {extractionError && <p className="auth-error">{extractionError}</p>}


              </div>
            ) : extractionTab === "metadata" ? (
              <SkuMetadataEditor items={skuStatusItems} headers={authorizedHeaders} onSaved={() => loadSkuStatus()} footerContainer={metadataFooter} readOnly={!canManageAdvancedExtraction} />
            ) : extractionTab === "schedule" && canManageAdvancedExtraction ? (
              <div className="extraction-panel" role="tabpanel">
                <fieldset className="schedule-card" disabled={!schedule.ready}>
                  <div className="schedule-grid">
                    <ScheduleTimeSelect label="Horário inicial" value={scheduleSettings.time}
                      onChange={time => setScheduleSettings(current => ({
                        ...current, time, endTime: time > current.endTime ? time : current.endTime,
                      }))} />
                    <ScheduleTimeSelect label="Horário final" value={scheduleSettings.endTime} minimum={scheduleSettings.time}
                      disabled={!scheduleSettings.repeatEveryHours}
                      onChange={endTime => setScheduleSettings(current => ({ ...current, endTime }))} />

                    <label className="schedule-field schedule-field--frequency">
                      <span>Frequência</span>
                      <span className="schedule-frequency-input">
                        <input
                          type="number"
                          min="0"
                          max="12"
                          step="1"
                          value={scheduleSettings.repeatEveryHours}
                          onChange={(event) => {
                            const value = Math.trunc(Number(event.target.value) || 0);
                            setScheduleSettings((currentSettings) => ({
                              ...currentSettings,
                              repeatEveryHours: Math.min(12, Math.max(0, value)),
                            }));
                          }}
                        />
                        <span>horas</span>
                      </span>
                      <small>{scheduleSettings.repeatEveryHours === 0 ? "Não repetir" : `Repetir a cada ${scheduleSettings.repeatEveryHours}h`}</small>
                    </label>
                  </div>

                  <div className="schedule-section">
                    <span>Dias</span>
                    <div className="schedule-days">
                      {weekDays.map((day) => {
                        const active = scheduleSettings.days.includes(day.value);

                        return (
                          <button
                            key={day.value}
                            type="button"
                            className={active ? "schedule-day schedule-day--active" : "schedule-day"}
                            aria-pressed={active}
                            onClick={() => toggleScheduleDay(day.value)}
                          >
                            {day.label}
                          </button>
                        );
                      })}
                    </div>
                  </div>

                  <div className="schedule-card__head schedule-card__head--footer">
                    <div className={scheduleSettings.enabled ? "schedule-summary" : "schedule-summary schedule-summary--inactive"}>
                      <span className="schedule-summary__icon"><CalendarClock size={17} /></span>
                      <span className="schedule-summary__content">
                        <strong>{scheduleSummary.primary}</strong>
                        <small>{scheduleSummary.secondary}</small>
                      </span>
                    </div>
                    <label className="schedule-toggle">
                      <input
                        type="checkbox"
                        aria-label="Ativar agendamento"
                        checked={scheduleSettings.enabled}
                        onChange={(event) =>
                          setScheduleSettings((currentSettings) => ({
                            ...currentSettings,
                            enabled: event.target.checked,
                          }))
                        }
                      />
                      <span className="schedule-toggle__track" aria-hidden="true">
                        <span className="schedule-toggle__thumb" />
                      </span>
                    </label>
                  </div>

                  <div className="schedule-options">
                  <div className="schedule-card__head schedule-stale-setting">
                    <span>Consultar apenas desatualizados</span>
                    <label className="schedule-toggle">
                      <input type="checkbox" aria-label="Consultar apenas desatualizados" checked={scheduleSettings.onlyStale} onChange={(event) => setScheduleSettings((current) => ({ ...current, onlyStale: event.target.checked }))} />
                      <span className="schedule-toggle__track" aria-hidden="true"><span className="schedule-toggle__thumb" /></span>
                    </label>
                  </div>

                  <label className="schedule-card__head schedule-stale-setting">
                    <span>Seguir filtragem da execução</span>
                    <span className="schedule-toggle">
                      <input type="checkbox" checked={Boolean(scheduleSettings.followExecution)} onChange={event => setScheduleSettings(current => ({ ...current, followExecution: event.target.checked }))} />
                      <span className="schedule-toggle__track" aria-hidden="true"><span className="schedule-toggle__thumb" /></span>
                    </span>
                  </label>
                  </div>
                </fieldset>
                {scheduleError && <p role="alert" className="auth-error">{scheduleError}</p>}
                {followExecutionSaved && scheduleFilterError && <p role="alert" className="auth-error">{scheduleFilterError}</p>}
              </div>
            ) : extractionTab === "database" ? (
              <div className="extraction-panel" role="tabpanel">
                <div className="sku-status-card">
                  <div className="sku-database-toolbar">
                    <div className="sku-database-actions">
                      <div className="sku-status-search">
                        <div className="sku-status-search__field">
                          <Search size={15} />
                          <input
                            type="search"
                            value={skuDatabaseFilter}
                            onChange={(event) => setSkuDatabaseFilter(event.target.value)}
                            placeholder="Pesquisar materiais..."
                            aria-label="Pesquisar SKUs do banco local"
                          />
                          {skuDatabaseFilter && (
                            <button
                              type="button"
                              className="icon-only-button sku-status-search__clear"
                              onClick={() => setSkuDatabaseFilter("")}
                              aria-label="Limpar pesquisa"
                              data-tooltip="Limpar pesquisa"
                            >
                              <X size={14} />
                            </button>
                          )}
                          <span className="sku-status-search__count">
                            <Database size={13} aria-hidden="true" />
                            {normalizedSkuDatabaseFilter
                              ? `${databaseTotal} SKUs`
                              : `${databaseTotal} SKUs disponíveis`}
                          </span>
                        </div>
                      </div>
                      {canManageAdvancedExtraction && <>
                        <input ref={databaseImportRef} type="file" accept=".db,.sqlite,.sqlite3" hidden onChange={event=>void importDatabase(event)}/>
                        <button type="button" className="icon-only-button button-secondary" data-tooltip="Baixar banco" aria-label="Baixar banco" disabled={databaseTransferBusy} onClick={()=>void downloadDatabase()}>{databaseTransferBusy?<OrbitingSpheres size={15} className="animate-spin"/>:<Download size={15}/>}</button>
                        <button type="button" className="icon-only-button button-secondary" data-tooltip="Importar banco" aria-label="Importar banco" disabled={databaseTransferBusy||extractionRunning||(activeExtractionJob!==null&&isExtractionJobActive(activeExtractionJob))} onClick={()=>databaseImportRef.current?.click()}><Upload size={15}/></button>
                        <button
                          type="button"
                          className="icon-only-button button-secondary sku-refresh-all" aria-label="Atualizar banco de dados" data-tooltip="Atualizar"
                          onClick={() => void refreshAllSkus()}
                          disabled={extractionRunning || refreshingAllSkus || (activeExtractionJob !== null && isExtractionJobActive(activeExtractionJob)) || !databaseTotal}
                        >
                          {refreshingAllSkus ? <OrbitingSpheres size={15} className="animate-spin" /> : <RefreshCw size={14} />}
                        </button>
                      </>}
                    </div>
                  </div>
                  <div className="sku-database-frame">
                  <div ref={scrollbarInset} className={normalizedSkuDatabaseFilter
                    ? "sku-database-table sku-database-table--filtered"
                    : "sku-database-table"}
                  >
                    <div className="sku-status-table-head" aria-hidden="true">
                      <span>SKU</span>
                      <span>Ofertas</span>
                      <span>Lojas</span>
                      <span>Verificado em</span>
                      <span>Ações</span>
                    </div>
                    <div className={databaseLoading ? "sku-status-list sku-status-list--loading" : "sku-status-list"}>
                      {databaseLoading ? (
                        <div className="sku-status-empty" role="status" aria-label="Carregando dados"><OrbitingSpheres size={22} className="animate-spin"/></div>
                      ) : visibleDatabaseSkuItems.length ? (
                        visibleDatabaseSkuItems.map((item) => (
                          <div key={item.sku} className="sku-status-row">
                            <strong>{item.sku}</strong>
                            <span className="sku-status-row__offers">{item.offer_count}</span>
                            <span className="sku-status-row__stores">{item.store_count}</span>
                            <time>{formatDateTime(item.last_update)}</time>
                            <span className="sku-status-actions">
                              {canManageAdvancedExtraction && <button
                                type="button"
                                className="icon-only-button table-action"
                                onClick={() => void deleteLocalSku(item.sku)}
                                disabled={extractionRunning || Boolean(deletingSku)}
                                aria-label={`Excluir ${item.sku}`}
                                data-tooltip="Excluir SKU"
                              >
                                {deletingSku === item.sku
                                  ? <OrbitingSpheres size={15} className="animate-spin" />
                                  : <Trash2 size={15} />}
                              </button>}
                              <button
                                type="button"
                                className="icon-only-button table-action"
                                onClick={() => void refreshSingleSku(item.sku)}
                                disabled={extractionRunning || Boolean(refreshingSku) || Boolean(deletingSku)}
                                aria-label={`${pendingPreciseSku === item.sku ? "Continuar varredura de" : "Atualizar"} ${item.sku}`}
                                data-tooltip={pendingPreciseSku === item.sku ? "Continuar varredura de vendedores" : "Atualizar SKU"}
                              >
                                {refreshingSku === item.sku
                                  ? <OrbitingSpheres size={15} className="animate-spin" />
                                  : <RefreshCw size={15} />}
                              </button>
                            </span>
                          </div>
                        ))
                      ) : (
                        <p className="sku-status-empty">
                          {databaseTotal ? "Nenhum SKU encontrado." : "Nenhum SKU no banco local."}
                        </p>
                      )}
                    </div>
                  </div>
                  <PaginationFooter page={databasePage} pageSize={50} total={databaseTotal} onPageChange={setDatabasePage}/>
                  </div>
                </div>
                {extractionError && <p className="auth-error">{extractionError}</p>}
              </div>
            ) : canManageAdvancedExtraction && extractionTab === "control" ? (
              <div className="extraction-panel" role="tabpanel">
                <fieldset className="crawler-control" disabled={!control.ready}>
                  <dl className="crawler-execution-summary">
                    <div><dt>Última execução</dt><dd>{control.ready ? formatCompactDateTime(latestExecution?.started_at) : "…"}</dd></div>
                    <div><dt>Modo da execução</dt><dd>{latestExecution ? (latestExecution.mode === "precise" ? "Precisa" : "Rápida") : "—"}</dd></div>
                    <div><dt>SKUs na execução</dt><dd>{latestExecution?.total_skus ?? "—"}</dd></div>
                    <div><dt>Último registro de preço</dt><dd>{latestExtractionAt ? formatCompactDateTime(latestExtractionAt) : (control.ready ? "Sem registro" : "…")}</dd></div>
                  </dl>

                  <div className="crawler-control-grid">
                    <label className="settings-field">
                      <span>Modo</span>
                      <StyledSelect
                        value={crawlerControl.default_mode}
                        ariaLabel="Modo"
                        options={[
                          { value: "quick", label: "Rápida" },
                          { value: "precise", label: "Precisa" },
                        ]}
                        onChange={(defaultMode) => setCrawlerControl((current) => ({
                          ...current,
                          default_mode: defaultMode as ExtractionMode,
                        }))}
                      />
                    </label>
                    <label className="settings-field">
                      <span>Requisições por loja</span>
                      <StyledSelect
                        value={crawlerControl.concurrent_requests_per_domain}
                        ariaLabel="Requisições por domínio"
                        options={[1, 2, 3, 4].map((requestCount) => ({
                          value: requestCount,
                          label: String(requestCount),
                        }))}
                        onChange={(requestCount) => setCrawlerControl((current) => ({
                          ...current,
                          concurrent_requests_per_domain: requestCount,
                        }))}
                      />
                    </label>
                    {[
                      {field: crawlerControl.default_mode === "precise" ? "precise_sku_workers" : "quick_sku_workers", label: "SKUs em paralelo", values: [1, 2, 3, 4, 6, 8]},
                      ...(crawlerControl.default_mode === "precise" ? [
                        {field: "quote_workers", label: "Capacidade de requisições", values: [2, 4, 6, 8, 12, 16, 24, 32]},
                      ] : [{field: "quick_timeout_seconds", label: "Timeout da busca rápida", values: [3, 4, 5, 6, 8, 10]}]),
                    ].map(control => <label className="settings-field" key={control.field}>
                      <span>{control.label}</span>
                      <StyledSelect value={Number(crawlerControl[control.field as keyof CrawlerControlSettings])} ariaLabel={control.label} showAllOptions={control.field === "precise_sku_workers" || control.field === "quick_sku_workers"}
                        options={control.values.map(value => ({value, label: `${value}${control.field.endsWith("_seconds") ? " segundos" : ""}`}))}
                        onChange={value => setCrawlerControl(current => ({...current, [control.field]: value}))} />
                    </label>)}
                    {crawlerControl.default_mode === "precise" && <div className="settings-field">
                      <span>Priorização</span>
                      <ExtractionStoreSelect priority values={crawlerControl.priority_stores}
                        onChange={priority_stores => setCrawlerControl(current => ({ ...current, priority_stores }))}
                        prioritySkus={crawlerControl.priority_skus.length} onSelectSkus={() => openSkuSelector("priority")} />
                    </div>}
                  </div>

                  {crawlerControl.default_mode === "precise" && <div className="crawler-toggles">
                    {[
                      ["api_with_scraping", "APIs simultâneas ao scraping"],
                      ["hardware_acceleration", "Acelerar extração precisa"],
                      ["precise_parallel_pages", "Paralelizar descoberta de lojas e lojistas"],
                    ].map(([field, label]) => (
                      <label key={field} className="crawler-toggle-row"
                        data-tooltip={field === "precise_parallel_pages" ? "Consulta páginas independentes de lojistas em paralelo e inclui mais lojas por rodada, respeitando os limites de requisições." : field === "hardware_acceleration" ? "Libera Mercado Livre e Shopee à medida que cada SKU termina nas demais lojas e adapta o paralelismo ao hardware. Mantém os limites por loja." : "Complementa preço e estoque na MG Parts e agiliza consultas repetidas ao catálogo da Midea."}>
                        <span>{label}</span>
                        <span className="schedule-toggle">
                          <input
                            type="checkbox"
                            checked={Boolean(crawlerControl[field as keyof CrawlerControlSettings])}
                            onChange={(event) => setCrawlerControl((current) => ({
                              ...current,
                              [field]: event.target.checked,
                            }))}
                          />
                          <span className="schedule-toggle__track" aria-hidden="true">
                            <span className="schedule-toggle__thumb" />
                          </span>
                        </span>
                      </label>
                    ))}
                  </div>}

                </fieldset>
                {extractionError && <p className="auth-error">{extractionError}</p>}
              </div>
            ) : null}
            </div>

            {extractionTab === "metadata" && canManageAdvancedExtraction && <div ref={setMetadataFooter} className="modal-action-footer extraction-action-footer sku-metadata-footer" />}
            {(extractionTab === "extract" || extractionTab === "control") && (
              <div className="modal-action-footer extraction-action-footer">
                {extractionTab === "extract" && (
                  <>
                  {activeExtractionJob?.mode === "precise" && activeExtractionJob.status === "completed" &&
                    activeExtractionJob.started_at && activeExtractionJob.completed_at &&
                    <ExtractionElapsedTime
                      startedAt={parseApiDateTime(activeExtractionJob.started_at).getTime()}
                      endedAt={parseApiDateTime(activeExtractionJob.completed_at).getTime()}
                    />}
                  <button type="submit" form="extraction-run-form" className="button-primary" disabled={extractionRunning}>
                    {extractionRunning && <OrbitingSpheres size={15} />}
                    {extractionRunning ? `Na fila ${extractionProgress}` : "Extrair"}
                  </button></>
                )}
                {extractionTab === "control" && <button type="button" className="button-secondary" onClick={() => setCrawlerControl(() => defaultCrawlerControl)} disabled={!control.ready}>Redefinir</button>}
              </div>
            )}
            </div>
            </div>
          </section>
        </DialogBackdrop>
      )}

      {extractionsOpen && exportDialog && <DialogBackdrop aria-label="Exportar dados" onDismiss={() => { if (!exportingComplete) setExportDialog(false); }}>
        <div className="workspace-dialog export-data-dialog">
          <h2>Exportar dados</h2>
          <DatePeriodSelect from={exportFrom} to={exportTo} allowAll ariaLabel="Período da exportação" onChange={(from, to) => { setExportFrom(from); setExportTo(to); }} />
          <div className="export-data-sections">{[
            ["database", "Database"], ["offers", "Ofertas"], ["analytics", "Analytics"],
            ["lead_time", "Prazos e frete por estado"], ["history", "Histórico de preços"],
          ].map(([key, label]) => <label key={key} className="crawler-toggle-row">
            <span>{label}</span>
            <span className="schedule-toggle">
              <input type="checkbox" role="switch" checked={exportSections.includes(key)} onChange={() => setExportSections(current => current.includes(key) ? current.filter(value => value !== key) : [...current, key])} />
              <span className="schedule-toggle__track" aria-hidden="true"><span className="schedule-toggle__thumb" /></span>
            </span>
          </label>)}</div>
          {extractionError && <p className="auth-error" role="alert">{extractionError}</p>}
          <div className="export-data-actions">
            <button type="button" className="button-secondary" disabled={exportingComplete} onClick={() => setExportDialog(false)}>Fechar</button>
            <button type="button" className="button-primary" disabled={exportingComplete || !exportSections.length || !!(exportFrom && exportTo && exportFrom > exportTo)} onClick={() => void exportComplete()}>
              {exportingComplete ? "Exportando…" : "Exportar"}
            </button>
          </div>
        </div>
      </DialogBackdrop>}
    </div>
  );
};
