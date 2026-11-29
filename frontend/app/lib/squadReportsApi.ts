export interface ApiFranchiseSummary {
  id: string;
  code: string;
  name: string;
  short_name: string;
  is_custom: boolean;
  status: string;
}

export interface SquadPlayerHistorySummary {
  total_historical_appearances: number;
  historical_franchises: string[];
  auction_year: number | null;
  event_name: string | null;
  transaction_type: string | null;
  original_currency: string | null;
  original_price_unit: string | null;
  original_base_price: string | number | null;
  original_final_price: string | number | null;
  source_status: string | null;
  source_name: string | null;
}

export type SquadAcquisitionType = "retained" | "auction_purchase" | "rtm_purchase" | string;

export interface SquadPlayerItem {
  player_id: string;
  full_name: string;
  display_name: string;
  nationality_code: string | null;
  image_url: string | null;
  role: string | null;
  role_display: string;
  acquisition_type: SquadAcquisitionType;
  acquisition_source_id: string;
  slot_order: number | null;
  lot_sequence_number: number | null;
  acquisition_price_inr: number;
  base_price_inr: number | null;
  is_overseas: boolean | null;
  is_overseas_in_room: boolean;
  is_capped: boolean | null;
  pool_origin: string | null;
  attributes_verified: boolean;
  verification_warnings: string[];
  simulation_franchise_code: string;
  simulation_franchise_name: string;
  historical_context: SquadPlayerHistorySummary;
}

export interface SquadCompositionCounts {
  wicketkeepers: number;
  batters: number;
  all_rounders: number;
  bowlers: number;
  unknown_unclassified: number;
  total_players: number;
  retained_count: number;
  auction_purchased_count: number;
  rtm_purchased_count: number;
  overseas_count: number;
  domestic_count: number;
  unverified_nationality_count: number;
  unverified_role_count: number;
}

export interface FranchisePurseSummaryResponse {
  room_id: string;
  room_code: string;
  franchise: ApiFranchiseSummary;
  initial_purse_inr: number;
  retention_deductions_inr: number;
  auction_spending_inr: number;
  refunds_inr: number;
  adjustments_inr: number;
  total_spent_inr: number;
  remaining_purse_inr: number;
  ledger_sum_inr: number;
  ledger_reconciled: boolean;
  spending_percentage: string | number;
  rtm_cards_remaining: number;
}

export interface PurseTransactionItem {
  id: string;
  entry_type: string;
  category_label: string;
  player_id: string | null;
  player_name: string | null;
  amount_inr: number;
  balance_after_inr: number;
  reference_id: string | null;
  description: string;
  idempotency_key: string;
  transaction_status: string;
  created_at: string;
}

export interface FranchisePurseTransactionsResponse {
  purse: FranchisePurseSummaryResponse;
  total_transactions: number;
  transactions: PurseTransactionItem[];
}

export interface FranchiseSquadValidationResult {
  valid: boolean;
  errors: string[];
  warnings: string[];
  squad_size: number;
  min_squad_size: number;
  max_squad_size: number;
  overseas_count: number;
  max_overseas_players: number;
  playing_xi_size: number;
  max_overseas_in_xi: number;
  domestic_count: number;
  unverified_nationality_count: number;
  unverified_role_count: number;
  remaining_purse: number;
  ledger_reconciled: boolean;
  duplicate_player_ids: string[];
  rule_profile_id: string;
  rule_profile_name: string;
  rule_profile_version: number;
  rule_profile_status: string;
}

export interface FranchiseSquadSummaryResponse {
  room_id: string;
  room_code: string;
  room_status: string;
  mode_code: string;
  mode_display_name: string;
  rule_profile_id: string;
  rule_profile_name: string;
  rule_profile_version: number;
  rule_profile_status: string;
  franchise: ApiFranchiseSummary;
  composition: SquadCompositionCounts;
  purse_summary: FranchisePurseSummaryResponse;
  validation: FranchiseSquadValidationResult;
}

export interface FranchiseSquadResponse {
  summary: FranchiseSquadSummaryResponse;
  total_matching: number;
  players: SquadPlayerItem[];
}

export interface DataQualitySummary {
  verified_records: number;
  partially_verified_records: number;
  unverified_or_missing_records: number;
  unverified_nationality_count: number;
  unverified_role_count: number;
  notes: string[];
}

export interface FranchiseSquadReportResponse {
  report_type: string;
  generated_at: string;
  report_provenance: string;
  financial_status: string;
  room_id: string;
  room_code: string;
  room_name: string;
  room_status: string;
  mode_code: string;
  mode_display_name: string;
  season_year: number | null;
  rule_profile_id: string;
  rule_profile_name: string;
  rule_profile_version: number;
  rule_profile_status: string;
  franchise: ApiFranchiseSummary;
  summary: FranchiseSquadSummaryResponse;
  retained_players: SquadPlayerItem[];
  direct_auction_purchases: SquadPlayerItem[];
  rtm_purchases: SquadPlayerItem[];
  players: SquadPlayerItem[];
  validation: FranchiseSquadValidationResult;
  data_quality: DataQualitySummary;
}

export interface FranchisePurseReportResponse {
  report_type: string;
  generated_at: string;
  report_provenance: string;
  financial_status: string;
  reconciliation_warning: string | null;
  room_id: string;
  room_code: string;
  room_name: string;
  room_status: string;
  mode_code: string;
  mode_display_name: string;
  season_year: number | null;
  rule_profile_id: string;
  rule_profile_name: string;
  rule_profile_version: number;
  rule_profile_status: string;
  purse: FranchisePurseSummaryResponse;
  transaction_count: number;
  transactions: PurseTransactionItem[];
  data_quality: DataQualitySummary;
}

export interface AuctionReportFranchiseRow {
  franchise: ApiFranchiseSummary;
  initial_purse_inr: number;
  remaining_purse_inr: number;
  retention_deductions_inr: number;
  auction_spending_inr: number;
  refunds_inr: number;
  adjustments_inr: number;
  total_spent_inr: number;
  spending_percentage: string | number;
  ledger_reconciled: boolean;
  squad_size: number;
  retained_count: number;
  auction_purchased_count: number;
  rtm_purchased_count: number;
  overseas_count: number;
  domestic_count: number;
  unverified_nationality_count: number;
  rtm_cards_remaining: number;
}

export interface AuctionReportSoldPlayerRow {
  lot_id: string;
  sequence_number: number;
  player_id: string;
  full_name: string;
  nationality_code: string | null;
  is_overseas: boolean | null;
  role: string | null;
  role_display: string;
  acquisition_type: string;
  winning_franchise: ApiFranchiseSummary;
  base_price_inr: number;
  sold_price_inr: number;
  bid_count: number;
  accepted_bid_count: number;
  pool_origin: string;
  source_status: string | null;
  attributes_verified: boolean;
}

export interface AuctionReportLotRow {
  lot_id: string;
  sequence_number: number;
  player_id: string;
  full_name: string;
  nationality_code: string | null;
  is_overseas: boolean | null;
  role: string | null;
  role_display: string;
  lot_status: string;
  acquisition_type: string | null;
  winning_franchise_code: string | null;
  winning_franchise_name: string | null;
  base_price_inr: number;
  sold_price_inr: number | null;
  accepted_bid_count: number;
  pool_origin: string;
  source_status: string | null;
  attributes_verified: boolean;
}

export interface AuctionActivitySummary {
  total_lots_generated: number;
  sold_lots: number;
  unsold_lots: number;
  withdrawn_lots: number;
  pending_lots: number;
  open_or_paused_lots: number;
  total_bid_attempts: number;
  accepted_bids: number;
  rejected_bids: number;
  total_completed_auction_spend_inr: number;
  highest_sold_lot_price_inr: number | null;
  highest_sold_player_name: string | null;
  recent_events_count: number;
}

export interface AuctionWideReportResponse {
  report_type: string;
  generated_at: string;
  report_provenance: string;
  financial_status: string;
  reconciliation_warning: string | null;
  room_id: string;
  room_code: string;
  room_name: string;
  room_status: string;
  is_private: boolean;
  strict_completion_checks: boolean;
  retentions_locked: boolean;
  mode_code: string;
  mode_display_name: string;
  season_year: number | null;
  rule_profile_id: string;
  rule_profile_name: string;
  rule_profile_version: number;
  rule_profile_status: string;
  min_squad_size: number;
  max_squad_size: number;
  max_overseas_players: number;
  activity: AuctionActivitySummary;
  participating_franchises: AuctionReportFranchiseRow[];
  sold_players: AuctionReportSoldPlayerRow[];
  all_lots: AuctionReportLotRow[];
  data_quality: DataQualitySummary;
}

export type ReportExportKind =
  | "franchise_squad_csv"
  | "franchise_squad_pdf"
  | "franchise_purse_csv"
  | "franchise_purse_pdf"
  | "auction_results_csv"
  | "auction_franchises_csv"
  | "auction_pdf";

export type AcquisitionFilterValue = "all" | "retained" | "auction_purchased" | "rtm_purchase";
export type RoleFilterValue =
  | "all"
  | "wicket_keeper"
  | "batter"
  | "all_rounder"
  | "bowler"
  | "unknown";
export type NationalityFilterValue = "all" | "domestic" | "overseas" | "unverified";

export interface SquadQueryFilters {
  search: string;
  acquisition_type: AcquisitionFilterValue;
  role: RoleFilterValue;
  nationality_filter: NationalityFilterValue;
}

export const DEFAULT_SQUAD_FILTERS: SquadQueryFilters = {
  search: "",
  acquisition_type: "all",
  role: "all",
  nationality_filter: "all",
};

export type ApiErrorKind = "unauthorized" | "forbidden" | "not_found" | "server" | "network";

export class SquadApiError extends Error {
  status: number;
  kind: ApiErrorKind;
  detail: string;

  constructor(status: number, kind: ApiErrorKind, detail: string) {
    super(detail);
    this.name = "SquadApiError";
    this.status = status;
    this.kind = kind;
    this.detail = detail;
  }
}

export const DEFAULT_API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export function formatInrCroresSymbol(amountInr: number): string {
  if (!Number.isFinite(amountInr)) {
    return "₹0.00 Cr";
  }
  const absCrores = (Math.abs(amountInr) / 10_000_000).toFixed(2);
  return amountInr < 0 ? `-₹${absCrores} Cr` : `₹${absCrores} Cr`;
}

export function formatInrSignedCroresSymbol(amountInr: number): string {
  if (!Number.isFinite(amountInr) || amountInr === 0) {
    return "₹0.00 Cr";
  }
  const absCrores = (Math.abs(amountInr) / 10_000_000).toFixed(2);
  return amountInr > 0 ? `+₹${absCrores} Cr` : `-₹${absCrores} Cr`;
}

export function formatInrExact(amountInr: number): string {
  if (!Number.isFinite(amountInr)) {
    return "₹0";
  }
  const prefix = amountInr < 0 ? "-₹" : "₹";
  return `${prefix}${Math.abs(amountInr).toLocaleString("en-IN")}`;
}

export function formatSpendingPercent(pct: string | number): string {
  const num = Number(pct);
  if (Number.isNaN(num)) {
    return "0.00%";
  }
  return `${num.toFixed(2)}%`;
}

export function formatTransactionDate(isoDate: string): string {
  const ms = Date.parse(isoDate);
  if (Number.isNaN(ms)) {
    return isoDate;
  }
  return new Date(ms).toLocaleString("en-IN", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

export function getPlayerInitials(fullName: string): string {
  const parts = fullName
    .trim()
    .split(/\s+/)
    .filter(Boolean);
  if (parts.length === 0) return "PL";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}

export function describePlayerRole(item: Pick<SquadPlayerItem, "role" | "role_display">): string {
  if (!item.role) {
    return "Role not verified";
  }
  return item.role_display || item.role;
}

export function describePlayerNationality(
  item: Pick<SquadPlayerItem, "nationality_code" | "is_overseas">,
): { label: string; category: "domestic" | "overseas" | "unverified" } {
  if (!item.nationality_code || item.is_overseas === null) {
    return { label: "Nationality not verified", category: "unverified" };
  }
  if (item.is_overseas === false) {
    return { label: `Domestic (${item.nationality_code})`, category: "domestic" };
  }
  return { label: `Overseas (${item.nationality_code})`, category: "overseas" };
}

export function getAcquisitionBadgeMeta(acquisitionType: string): {
  label: string;
  badgeClass: string;
} {
  if (acquisitionType === "retained") {
    return {
      label: "Retained",
      badgeClass: "border-amber-400/40 bg-amber-500/15 text-amber-200",
    };
  }
  if (acquisitionType === "rtm_purchase") {
    return {
      label: "RTM Purchase",
      badgeClass: "border-sky-400/40 bg-sky-500/15 text-sky-200",
    };
  }
  return {
    label: "Auction Purchased",
    badgeClass: "border-emerald-400/40 bg-emerald-500/15 text-emerald-200",
  };
}

export function buildSquadQueryString(filters: Partial<SquadQueryFilters>): string {
  const params = new URLSearchParams();
  const trimmedSearch = filters.search?.trim();
  if (trimmedSearch) {
    params.set("search", trimmedSearch);
  }
  if (filters.acquisition_type && filters.acquisition_type !== "all") {
    params.set("acquisition_type", filters.acquisition_type);
  }
  if (filters.role && filters.role !== "all") {
    params.set("role", filters.role);
  }
  if (filters.nationality_filter && filters.nationality_filter !== "all") {
    params.set("nationality_filter", filters.nationality_filter);
  }
  const qs = params.toString();
  return qs ? `?${qs}` : "";
}

export function classifyApiError(status: number, rawDetail?: string): SquadApiError {
  if (status === 401) {
    return new SquadApiError(
      401,
      "unauthorized",
      rawDetail || "Verified JWT session missing or expired. Sign in or paste a valid Bearer token.",
    );
  }
  if (status === 403) {
    return new SquadApiError(
      403,
      "forbidden",
      rawDetail || "Access denied: your account is not authorized to view this franchise's squad or purse.",
    );
  }
  if (status === 404) {
    return new SquadApiError(
      404,
      "not_found",
      rawDetail || "Simulation room or franchise record was not found.",
    );
  }
  return new SquadApiError(
    status,
    "server",
    rawDetail || `Server returned HTTP ${status} while fetching franchise data.`,
  );
}

export interface StaleRequestHandle {
  requestId: number;
  signal: AbortSignal;
  isLatest: () => boolean;
}

export interface StaleRequestGuard {
  begin: (key: string) => StaleRequestHandle;
  isLatest: (key: string, requestId: number) => boolean;
  abortAll: () => void;
}

export function createStaleRequestGuard(): StaleRequestGuard {
  const latestByKey = new Map<string, number>();
  const controllersByKey = new Map<string, AbortController>();

  return {
    begin(key: string): StaleRequestHandle {
      const prevController = controllersByKey.get(key);
      if (prevController) {
        prevController.abort();
      }
      const nextId = (latestByKey.get(key) ?? 0) + 1;
      latestByKey.set(key, nextId);
      const controller = new AbortController();
      controllersByKey.set(key, controller);
      return {
        requestId: nextId,
        signal: controller.signal,
        isLatest: () => latestByKey.get(key) === nextId,
      };
    },
    isLatest(key: string, requestId: number): boolean {
      return latestByKey.get(key) === requestId;
    },
    abortAll(): void {
      for (const controller of controllersByKey.values()) {
        controller.abort();
      }
      controllersByKey.clear();
    },
  };
}

export interface SquadEndpointRequestParams {
  apiBase?: string;
  authToken: string;
  roomId: string;
  franchiseCode: string;
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
}

async function fetchAuthenticatedJson<T>(
  url: string,
  {
    authToken,
    signal,
    fetchImpl = fetch,
  }: {
    authToken: string;
    signal?: AbortSignal;
    fetchImpl?: typeof fetch;
  },
): Promise<T> {
  const headers: Record<string, string> = {};
  const token = authToken.trim();
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  let res: Response;
  try {
    res = await fetchImpl(url, { headers, signal });
  } catch (err) {
    if (err instanceof Error && err.name === "AbortError") {
      throw err;
    }
    throw new SquadApiError(0, "network", "Unable to reach the IPL Auction Arena backend API.");
  }

  if (!res.ok) {
    let detail: string | undefined;
    try {
      const body = (await res.json()) as { detail?: string };
      detail = typeof body?.detail === "string" ? body.detail : undefined;
    } catch {
      detail = undefined;
    }
    throw classifyApiError(res.status, detail);
  }

  return (await res.json()) as T;
}

function encodeSegment(value: string): string {
  return encodeURIComponent(value.trim());
}

export async function fetchFranchiseSquad(
  params: SquadEndpointRequestParams & { filters?: Partial<SquadQueryFilters> },
): Promise<FranchiseSquadResponse> {
  const base = params.apiBase ?? DEFAULT_API_BASE;
  const qs = buildSquadQueryString(params.filters ?? {});
  const url = `${base}/api/v1/simulation-rooms/${encodeSegment(params.roomId)}/franchises/${encodeSegment(params.franchiseCode)}/squad${qs}`;
  return fetchAuthenticatedJson<FranchiseSquadResponse>(url, params);
}

export async function fetchFranchiseSquadSummary(
  params: SquadEndpointRequestParams,
): Promise<FranchiseSquadSummaryResponse> {
  const base = params.apiBase ?? DEFAULT_API_BASE;
  const url = `${base}/api/v1/simulation-rooms/${encodeSegment(params.roomId)}/franchises/${encodeSegment(params.franchiseCode)}/squad/summary`;
  return fetchAuthenticatedJson<FranchiseSquadSummaryResponse>(url, params);
}

export async function fetchFranchiseSquadValidation(
  params: SquadEndpointRequestParams,
): Promise<FranchiseSquadValidationResult> {
  const base = params.apiBase ?? DEFAULT_API_BASE;
  const url = `${base}/api/v1/simulation-rooms/${encodeSegment(params.roomId)}/franchises/${encodeSegment(params.franchiseCode)}/squad/validate`;
  return fetchAuthenticatedJson<FranchiseSquadValidationResult>(url, params);
}

export async function fetchFranchisePurse(
  params: SquadEndpointRequestParams,
): Promise<FranchisePurseSummaryResponse> {
  const base = params.apiBase ?? DEFAULT_API_BASE;
  const url = `${base}/api/v1/simulation-rooms/${encodeSegment(params.roomId)}/franchises/${encodeSegment(params.franchiseCode)}/purse`;
  return fetchAuthenticatedJson<FranchisePurseSummaryResponse>(url, params);
}

export interface RoomSyncStatusEventItem {
  id: string;
  room_config_id: string;
  sequence_number: number;
  event_type: string;
  from_state: string | null;
  to_state: string | null;
  actor_role: string;
  reason: string;
  metadata_json: Record<string, unknown>;
  created_at: string;
}

export interface RoomSyncStatusResponse {
  room_id: string;
  room_status: string;
  retentions_locked: boolean;
  latest_sequence: number;
  missed_events: RoomSyncStatusEventItem[];
  snapshot_required: boolean;
  server_timestamp: string;
}

export async function fetchRoomSyncStatus({
  apiBase = DEFAULT_API_BASE,
  authToken,
  roomId,
  sinceSequence,
  signal,
  fetchImpl = fetch,
}: {
  apiBase?: string;
  authToken: string;
  roomId: string;
  sinceSequence?: number | null;
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
}): Promise<RoomSyncStatusResponse> {
  const qs =
    typeof sinceSequence === "number" && sinceSequence >= 0
      ? `?since_sequence=${Math.floor(sinceSequence)}`
      : "";
  const url = `${apiBase}/api/v1/simulation-rooms/${encodeSegment(roomId)}/sync-status${qs}`;
  return fetchAuthenticatedJson<RoomSyncStatusResponse>(url, { authToken, signal, fetchImpl });
}

export async function fetchFranchisePurseTransactions(
  params: SquadEndpointRequestParams,
): Promise<FranchisePurseTransactionsResponse> {
  const base = params.apiBase ?? DEFAULT_API_BASE;
  const url = `${base}/api/v1/simulation-rooms/${encodeSegment(params.roomId)}/franchises/${encodeSegment(params.franchiseCode)}/purse/transactions`;
  return fetchAuthenticatedJson<FranchisePurseTransactionsResponse>(url, params);
}

export async function fetchFranchiseSquadReport(
  params: SquadEndpointRequestParams,
): Promise<FranchiseSquadReportResponse> {
  const base = params.apiBase ?? DEFAULT_API_BASE;
  const url = `${base}/api/v1/simulation-rooms/${encodeSegment(params.roomId)}/franchises/${encodeSegment(params.franchiseCode)}/reports/squad`;
  return fetchAuthenticatedJson<FranchiseSquadReportResponse>(url, params);
}

export async function fetchFranchisePurseReport(
  params: SquadEndpointRequestParams,
): Promise<FranchisePurseReportResponse> {
  const base = params.apiBase ?? DEFAULT_API_BASE;
  const url = `${base}/api/v1/simulation-rooms/${encodeSegment(params.roomId)}/franchises/${encodeSegment(params.franchiseCode)}/reports/purse`;
  return fetchAuthenticatedJson<FranchisePurseReportResponse>(url, params);
}

export async function fetchAuctionWideReport(
  params: Omit<SquadEndpointRequestParams, "franchiseCode">,
): Promise<AuctionWideReportResponse> {
  const base = params.apiBase ?? DEFAULT_API_BASE;
  const url = `${base}/api/v1/simulation-rooms/${encodeSegment(params.roomId)}/reports/auction`;
  return fetchAuthenticatedJson<AuctionWideReportResponse>(url, params);
}

export function buildReportExportUrl(
  kind: ReportExportKind,
  {
    apiBase = DEFAULT_API_BASE,
    roomId,
    franchiseCode = "",
  }: {
    apiBase?: string;
    roomId: string;
    franchiseCode?: string;
  },
): { url: string; fallbackFilename: string } {
  const encodedRoom = encodeSegment(roomId);
  const encodedFranchise = encodeSegment(franchiseCode);
  if (kind === "franchise_squad_csv") {
    return {
      url: `${apiBase}/api/v1/simulation-rooms/${encodedRoom}/franchises/${encodedFranchise}/reports/squad.csv`,
      fallbackFilename: `ipl-arena-${franchiseCode || "franchise"}-squad.csv`,
    };
  }
  if (kind === "franchise_squad_pdf") {
    return {
      url: `${apiBase}/api/v1/simulation-rooms/${encodedRoom}/franchises/${encodedFranchise}/reports/squad.pdf`,
      fallbackFilename: `ipl-arena-${franchiseCode || "franchise"}-squad.pdf`,
    };
  }
  if (kind === "franchise_purse_csv") {
    return {
      url: `${apiBase}/api/v1/simulation-rooms/${encodedRoom}/franchises/${encodedFranchise}/reports/purse.csv`,
      fallbackFilename: `ipl-arena-${franchiseCode || "franchise"}-purse.csv`,
    };
  }
  if (kind === "franchise_purse_pdf") {
    return {
      url: `${apiBase}/api/v1/simulation-rooms/${encodedRoom}/franchises/${encodedFranchise}/reports/purse.pdf`,
      fallbackFilename: `ipl-arena-${franchiseCode || "franchise"}-purse.pdf`,
    };
  }
  if (kind === "auction_results_csv") {
    return {
      url: `${apiBase}/api/v1/simulation-rooms/${encodedRoom}/reports/auction.csv`,
      fallbackFilename: "ipl-arena-auction-results.csv",
    };
  }
  if (kind === "auction_franchises_csv") {
    return {
      url: `${apiBase}/api/v1/simulation-rooms/${encodedRoom}/reports/auction-franchises.csv`,
      fallbackFilename: "ipl-arena-franchise-summary.csv",
    };
  }
  return {
    url: `${apiBase}/api/v1/simulation-rooms/${encodedRoom}/reports/auction.pdf`,
    fallbackFilename: "ipl-arena-auction-report.pdf",
  };
}

export function extractFilenameFromDisposition(
  contentDisposition: string | null,
  fallback: string,
): string {
  if (!contentDisposition) return fallback;
  const match = /filename\*?=(?:UTF-8'')?"?([^";\r\n]+)"?/i.exec(contentDisposition);
  return match?.[1]?.trim() || fallback;
}

export async function downloadReportFile({
  kind,
  apiBase,
  authToken,
  roomId,
  franchiseCode,
  signal,
  fetchImpl = fetch,
  triggerBrowserSave = true,
}: {
  kind: ReportExportKind;
  apiBase?: string;
  authToken: string;
  roomId: string;
  franchiseCode?: string;
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
  triggerBrowserSave?: boolean;
}): Promise<{ filename: string; contentType: string; sizeBytes: number; blob: Blob }> {
  const { url, fallbackFilename } = buildReportExportUrl(kind, {
    apiBase,
    roomId,
    franchiseCode,
  });

  const headers: Record<string, string> = {};
  const token = authToken.trim();
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }

  let res: Response;
  try {
    res = await fetchImpl(url, { headers, signal });
  } catch (err) {
    if (err instanceof Error && err.name === "AbortError") {
      throw err;
    }
    throw new SquadApiError(0, "network", "Unable to reach backend to export report.");
  }

  if (!res.ok) {
    let detail: string | undefined;
    try {
      const body = (await res.json()) as { detail?: string };
      detail = typeof body?.detail === "string" ? body.detail : undefined;
    } catch {
      detail = undefined;
    }
    throw classifyApiError(res.status, detail);
  }

  const blob = await res.blob();
  const filename = extractFilenameFromDisposition(
    res.headers.get("Content-Disposition"),
    fallbackFilename,
  );
  const contentType = res.headers.get("Content-Type") || blob.type || "application/octet-stream";

  if (triggerBrowserSave && typeof window !== "undefined" && typeof document !== "undefined") {
    const objectUrl = URL.createObjectURL(blob);
    try {
      const link = document.createElement("a");
      link.href = objectUrl;
      link.download = filename;
      link.style.display = "none";
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
    } finally {
      URL.revokeObjectURL(objectUrl);
    }
  }

  return { filename, contentType, sizeBytes: blob.size, blob };
}
