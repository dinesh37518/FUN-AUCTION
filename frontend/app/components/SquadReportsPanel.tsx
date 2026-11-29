"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowLeft,
  BarChart3,
  CheckCircle2,
  Download,
  FileText,
  Info,
  Lock,
  RefreshCw,
  Search,
  ShieldCheck,
  Users,
  Wallet,
  X,
} from "lucide-react";
import type {
  DashboardInvalidationPlan,
  FranchiseSummaryRow,
  RoomListItem,
  ViewerIdentity,
} from "../lib/auctionSync";
import { createRefreshCoordinator } from "../lib/auctionSync";
import type { WsConnState } from "./AuctionRoomPanel";
import {
  AcquisitionFilterValue,
  AuctionWideReportResponse,
  DEFAULT_SQUAD_FILTERS,
  DataQualitySummary,
  FranchisePurseReportResponse,
  FranchisePurseSummaryResponse,
  FranchisePurseTransactionsResponse,
  FranchiseSquadReportResponse,
  FranchiseSquadResponse,
  FranchiseSquadSummaryResponse,
  FranchiseSquadValidationResult,
  NationalityFilterValue,
  PurseTransactionItem,
  ReportExportKind,
  RoleFilterValue,
  SquadApiError,
  SquadCompositionCounts,
  SquadPlayerItem,
  SquadQueryFilters,
  createStaleRequestGuard,
  describePlayerNationality,
  describePlayerRole,
  downloadReportFile,
  fetchAuctionWideReport,
  fetchFranchisePurseReport,
  fetchFranchisePurseTransactions,
  fetchFranchiseSquad,
  fetchFranchiseSquadReport,
  fetchFranchiseSquadSummary,
  fetchFranchiseSquadValidation,
  formatInrCroresSymbol,
  formatInrExact,
  formatInrSignedCroresSymbol,
  formatSpendingPercent,
  formatTransactionDate,
  getAcquisitionBadgeMeta,
  getPlayerInitials,
} from "../lib/squadReportsApi";

export type SquadSectionId =
  | "overview"
  | "squad"
  | "validation"
  | "purse"
  | "franchise_report"
  | "auction_report";

export type WorkspaceSyncPhase =
  | "connected"
  | "reconnecting"
  | "synchronizing"
  | "offline"
  | "snapshot_refreshed"
  | "stale";

export interface RealtimeSyncSignal {
  nonce: number;
  plan: DashboardInvalidationPlan;
  sequenceNumber: number | null;
  receivedAt: string;
}

export interface SquadRealtimeSyncState {
  wsState: WsConnState;
  syncPhase: WorkspaceSyncPhase;
  isSynchronizing: boolean;
  isStale: boolean;
  lastSnapshotAt: string | null;
  syncError: string | null;
  lastSignal: RealtimeSyncSignal | null;
  onReconcileNow?: () => void;
}

export interface SquadReportsPanelProps {
  authToken: string;
  selectedRoom: RoomListItem | null;
  franchises: FranchiseSummaryRow[];
  selectedFranchiseCode: string;
  onSelectFranchiseCode?: (code: string) => void;
  viewerIdentity: ViewerIdentity | null;
  lastSequence?: number;
  activeSection?: SquadSectionId;
  onSectionChange?: (section: SquadSectionId) => void;
  onReturnToAuctionRoom?: () => void;
  realtimeSync?: SquadRealtimeSyncState;
  initialState?: Partial<SquadPanelInjectedState>;
}

export interface SquadPanelInjectedState {
  summary: FranchiseSquadSummaryResponse | null;
  squad: FranchiseSquadResponse | null;
  validation: FranchiseSquadValidationResult | null;
  purseTransactions: FranchisePurseTransactionsResponse | null;
  franchiseSquadReport: FranchiseSquadReportResponse | null;
  franchisePurseReport: FranchisePurseReportResponse | null;
  auctionReport: AuctionWideReportResponse | null;
  loading: boolean;
  refreshing: boolean;
  error: SquadApiError | null;
  exportBusyKey: ReportExportKind | null;
  exportSuccess: string | null;
  exportError: SquadApiError | null;
  selectedPlayer: SquadPlayerItem | null;
  filters: SquadQueryFilters;
  realtimeSync?: SquadRealtimeSyncState;
}

interface NavSectionItem {
  id: SquadSectionId;
  label: string;
  subtitle: string;
  phaseBadge?: string;
}

const NAV_SECTIONS: NavSectionItem[] = [
  { id: "overview", label: "Overview", subtitle: "Franchise KPIs & status" },
  { id: "squad", label: "My Squad", subtitle: "Roster, roles & provenance" },
  { id: "validation", label: "Squad Validation", subtitle: "Pinned rule constraints" },
  { id: "purse", label: "Purse & Transactions", subtitle: "Ledger-derived finances" },
  {
    id: "franchise_report",
    label: "Franchise Report",
    subtitle: "Squad, purse & CSV/PDF exports",
  },
  {
    id: "auction_report",
    label: "Auction Report",
    subtitle: "Room results & CSV/PDF exports",
  },
];

function DataQualityAuditBox({ quality }: { quality: DataQualitySummary }) {
  return (
    <div className="rounded-2xl border border-white/10 bg-black/25 p-5 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="flex items-center gap-2 font-bold uppercase tracking-wider text-arena-gold">
          <Info className="h-4 w-4" />
          Data Quality &amp; Provenance Audit
        </h4>
        <div className="flex flex-wrap gap-2 text-[11px]">
          <span className="rounded-full border border-emerald-400/30 bg-emerald-500/10 px-2.5 py-0.5 text-emerald-200">
            Verified: {quality.verified_records}
          </span>
          <span className="rounded-full border border-amber-400/30 bg-amber-500/10 px-2.5 py-0.5 text-amber-200">
            Partial: {quality.partially_verified_records}
          </span>
          <span className="rounded-full border border-white/15 bg-white/5 px-2.5 py-0.5 text-arena-muted">
            Unverified/Missing: {quality.unverified_or_missing_records}
          </span>
        </div>
      </div>
      {quality.notes.length > 0 && (
        <ul className="mt-3 list-disc space-y-1 pl-4 text-arena-muted">
          {quality.notes.map((note, idx) => (
            <li key={idx}>{note}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

function LoadingSkeleton({ rows = 4 }: { rows?: number }) {
  return (
    <div className="space-y-4" aria-busy="true" aria-label="Loading franchise data">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {Array.from({ length: 4 }).map((_, idx) => (
          <div
            key={idx}
            className="h-24 animate-pulse rounded-2xl border border-white/10 bg-white/[0.04] p-4"
          >
            <div className="h-3 w-24 rounded bg-white/10" />
            <div className="mt-4 h-6 w-32 rounded bg-white/10" />
          </div>
        ))}
      </div>
      <div className="space-y-2 rounded-2xl border border-white/10 bg-white/[0.03] p-5">
        {Array.from({ length: rows }).map((_, idx) => (
          <div key={idx} className="h-10 animate-pulse rounded-lg bg-white/[0.05]" />
        ))}
      </div>
    </div>
  );
}

function SquadCompositionSummary({ composition }: { composition: SquadCompositionCounts }) {
  const total = composition.total_players;
  const roleRows = [
    { label: "Wicketkeepers", count: composition.wicketkeepers, barClass: "bg-amber-400" },
    { label: "Batters", count: composition.batters, barClass: "bg-sky-400" },
    { label: "All-rounders", count: composition.all_rounders, barClass: "bg-emerald-400" },
    { label: "Bowlers", count: composition.bowlers, barClass: "bg-purple-400" },
    {
      label: "Unknown / Unverified Roles",
      count: composition.unknown_unclassified,
      barClass: "bg-slate-400",
    },
  ];

  const natRows = [
    {
      label: "Verified Domestic",
      count: composition.domestic_count,
      toneClass: "border-emerald-400/30 bg-emerald-500/10 text-emerald-200",
      barClass: "bg-emerald-400",
    },
    {
      label: "Verified Overseas",
      count: composition.overseas_count,
      toneClass: "border-sky-400/30 bg-sky-500/10 text-sky-200",
      barClass: "bg-sky-400",
    },
    {
      label: "Unverified Nationality",
      count: composition.unverified_nationality_count,
      toneClass: "border-white/15 bg-white/5 text-arena-muted",
      barClass: "bg-slate-400",
    },
  ];

  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <div className="rounded-2xl border border-white/10 bg-black/25 p-5">
        <div className="flex items-center justify-between gap-2">
          <h4 className="text-xs font-bold uppercase tracking-wider text-arena-gold">
            Role Composition
          </h4>
          <span className="text-[11px] text-arena-muted">{total} player(s) in squad</span>
        </div>
        {total === 0 ? (
          <p className="mt-4 text-xs text-arena-muted">
            No players retained or purchased yet. Role breakdown will populate once acquisitions are
            committed.
          </p>
        ) : (
          <div className="mt-4 space-y-3">
            {roleRows.map((row) => {
              const pct = Math.round((row.count / total) * 100);
              return (
                <div key={row.label} className="space-y-1">
                  <div className="flex items-center justify-between text-xs">
                    <span className="text-white/90">{row.label}</span>
                    <span className="font-semibold text-arena-muted">
                      {row.count} ({pct}%)
                    </span>
                  </div>
                  <div className="h-2 w-full overflow-hidden rounded-full bg-white/10">
                    <div
                      className={`h-full rounded-full ${row.barClass}`}
                      style={{ width: `${pct}%` }}
                    />
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      <div className="rounded-2xl border border-white/10 bg-black/25 p-5">
        <div className="flex items-center justify-between gap-2">
          <h4 className="text-xs font-bold uppercase tracking-wider text-arena-gold">
            Nationality Breakdown
          </h4>
          {composition.unverified_nationality_count > 0 && (
            <span className="rounded-full border border-white/15 bg-white/5 px-2.5 py-0.5 text-[10px] font-semibold text-arena-muted">
              {composition.unverified_nationality_count} Unverified
            </span>
          )}
        </div>
        {total === 0 ? (
          <p className="mt-4 text-xs text-arena-muted">
            Nationality distribution unavailable until players are acquired.
          </p>
        ) : (
          <div className="mt-4 grid gap-3 sm:grid-cols-3">
            {natRows.map((item) => (
              <div key={item.label} className={`rounded-xl border p-3 ${item.toneClass}`}>
                <div className="text-[11px] font-semibold opacity-90">{item.label}</div>
                <div className="mt-2 text-2xl font-black text-white">{item.count}</div>
                <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-black/30">
                  <div
                    className={`h-full rounded-full ${item.barClass}`}
                    style={{ width: `${Math.round((item.count / total) * 100)}%` }}
                  />
                </div>
              </div>
            ))}
          </div>
        )}
        <p className="mt-3 text-[11px] text-arena-muted">
          Missing nationality records remain strictly segregated under Unverified Nationality and are
          never auto-classified as domestic or overseas.
        </p>
      </div>
    </div>
  );
}

function PlayerDetailModal({
  player,
  onClose,
}: {
  player: SquadPlayerItem;
  onClose: () => void;
}) {
  const nat = describePlayerNationality(player);
  const roleLabel = describePlayerRole(player);
  const acqBadge = getAcquisitionBadgeMeta(player.acquisition_type);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-end bg-black/75 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-labelledby="player-detail-modal-title"
    >
      <div className="relative h-full w-full max-w-xl overflow-y-auto border-l border-arena-gold/25 bg-[#0e131d] p-6 shadow-2xl">
        <div className="flex items-start justify-between gap-4 border-b border-white/10 pb-4">
          <div className="flex items-center gap-3.5">
            <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-2xl border border-arena-gold/40 bg-arena-gold/15 text-base font-black text-arena-gold">
              {getPlayerInitials(player.full_name)}
            </div>
            <div>
              <h3 id="player-detail-modal-title" className="text-xl font-black text-white">
                {player.full_name}
              </h3>
              <p className="text-xs text-arena-muted">
                {roleLabel} · {nat.label}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close player details"
            className="rounded-lg border border-white/15 p-2 text-arena-muted hover:bg-white/10 hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="mt-5 space-y-5 text-xs">
          <div className="rounded-2xl border border-arena-gold/25 bg-black/30 p-4">
            <p className="text-[11px] font-bold uppercase tracking-wider text-arena-gold">
              Simulation Room Ownership (Current)
            </p>
            <div className="mt-3 grid grid-cols-2 gap-3">
              <div>
                <span className="text-arena-muted">Simulation Franchise</span>
                <p className="mt-0.5 font-bold text-white">
                  {player.simulation_franchise_name} ({player.simulation_franchise_code})
                </p>
              </div>
              <div>
                <span className="text-arena-muted">Acquisition Method</span>
                <div className="mt-1">
                  <span
                    className={`inline-block rounded-full border px-2.5 py-0.5 text-[11px] font-bold ${acqBadge.badgeClass}`}
                  >
                    {acqBadge.label}
                  </span>
                </div>
              </div>
              <div>
                <span className="text-arena-muted">
                  {player.acquisition_type === "retained" ? "Retention Deduction" : "Purchase Price"}
                </span>
                <p className="mt-0.5 font-bold text-arena-gold">
                  {formatInrCroresSymbol(player.acquisition_price_inr)}
                </p>
                <p className="text-[11px] text-arena-muted">
                  {formatInrExact(player.acquisition_price_inr)}
                </p>
              </div>
              <div>
                <span className="text-arena-muted">Slot / Lot Sequence</span>
                <p className="mt-0.5 font-semibold text-white">
                  {player.slot_order !== null
                    ? `Retention Slot #${player.slot_order}`
                    : player.lot_sequence_number !== null
                      ? `Lot #${player.lot_sequence_number}`
                      : "N/A"}
                </p>
              </div>
              {player.base_price_inr !== null && (
                <div>
                  <span className="text-arena-muted">Lot Base Price</span>
                  <p className="mt-0.5 font-semibold text-white">
                    {formatInrCroresSymbol(player.base_price_inr)}
                  </p>
                </div>
              )}
              <div>
                <span className="text-arena-muted">Verification Status</span>
                <p
                  className={`mt-0.5 font-semibold ${
                    player.attributes_verified ? "text-emerald-300" : "text-amber-300"
                  }`}
                >
                  {player.attributes_verified ? "Verified Metadata" : "Incomplete Metadata"}
                </p>
              </div>
            </div>
            {player.verification_warnings.length > 0 && (
              <div className="mt-3 rounded-xl border border-amber-400/30 bg-amber-500/10 p-3 text-amber-200">
                <p className="font-bold">Verification Notes</p>
                <ul className="mt-1 list-disc space-y-0.5 pl-4">
                  {player.verification_warnings.map((w, i) => (
                    <li key={i}>{w}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>

          <div className="rounded-2xl border border-white/10 bg-white/[0.03] p-4">
            <p className="text-[11px] font-bold uppercase tracking-wider text-sky-300">
              Historical IPL Context (Separate from Simulation Ownership)
            </p>
            <div className="mt-3 grid grid-cols-2 gap-3">
              <div>
                <span className="text-arena-muted">Historical IPL Appearances</span>
                <p className="mt-0.5 font-bold text-white">
                  {player.historical_context.total_historical_appearances}
                </p>
              </div>
              <div>
                <span className="text-arena-muted">Historical Auction Season</span>
                <p className="mt-0.5 font-bold text-white">
                  {player.historical_context.auction_year ?? "Not linked"}
                </p>
              </div>
              <div className="col-span-2">
                <span className="text-arena-muted">Historical Auction Event</span>
                <p className="mt-0.5 font-semibold text-white">
                  {player.historical_context.event_name ?? "No linked historical auction event"}
                </p>
              </div>
              <div className="col-span-2">
                <span className="text-arena-muted">Historical Franchise Associations</span>
                {player.historical_context.historical_franchises.length === 0 ? (
                  <p className="mt-0.5 text-arena-muted">No historical franchise records linked.</p>
                ) : (
                  <div className="mt-1.5 flex flex-wrap gap-1.5">
                    {player.historical_context.historical_franchises.map((hist) => (
                      <span
                        key={hist}
                        className="rounded-full border border-white/15 bg-black/40 px-2.5 py-0.5 text-[11px] text-white/90"
                      >
                        {hist}
                      </span>
                    ))}
                  </div>
                )}
              </div>
              <div>
                <span className="text-arena-muted">Original Source Status</span>
                <p className="mt-0.5 font-semibold text-white">
                  {player.historical_context.source_status ?? "Unavailable"}
                </p>
              </div>
              <div>
                <span className="text-arena-muted">Historical Data Source</span>
                <p className="mt-0.5 font-semibold text-white">
                  {player.historical_context.source_name ?? "Unavailable"}
                </p>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

export default function SquadReportsPanel({
  authToken,
  selectedRoom,
  franchises,
  selectedFranchiseCode,
  onSelectFranchiseCode,
  viewerIdentity,
  lastSequence = 0,
  activeSection: controlledSection,
  onSectionChange,
  onReturnToAuctionRoom,
  realtimeSync: propRealtimeSync,
  initialState,
}: SquadReportsPanelProps) {
  const [internalSection, setInternalSection] = useState<SquadSectionId>("overview");
  const section = controlledSection ?? internalSection;
  const setSection = useCallback(
    (next: SquadSectionId) => {
      if (onSectionChange) {
        onSectionChange(next);
      } else {
        setInternalSection(next);
      }
    },
    [onSectionChange],
  );

  const [filters, setFilters] = useState<SquadQueryFilters>(
    initialState?.filters ?? DEFAULT_SQUAD_FILTERS,
  );
  const [searchInput, setSearchInput] = useState(initialState?.filters?.search ?? "");

  const [summaryData, setSummaryData] = useState<FranchiseSquadSummaryResponse | null>(
    initialState?.summary ?? null,
  );
  const [squadData, setSquadData] = useState<FranchiseSquadResponse | null>(
    initialState?.squad ?? null,
  );
  const [validationData, setValidationData] = useState<FranchiseSquadValidationResult | null>(
    initialState?.validation ?? null,
  );
  const [purseTxData, setPurseTxData] = useState<FranchisePurseTransactionsResponse | null>(
    initialState?.purseTransactions ?? null,
  );
  const [franchiseSquadReport, setFranchiseSquadReport] =
    useState<FranchiseSquadReportResponse | null>(initialState?.franchiseSquadReport ?? null);
  const [franchisePurseReport, setFranchisePurseReport] =
    useState<FranchisePurseReportResponse | null>(initialState?.franchisePurseReport ?? null);
  const [auctionReport, setAuctionReport] = useState<AuctionWideReportResponse | null>(
    initialState?.auctionReport ?? null,
  );

  const [loading, setLoading] = useState<boolean>(initialState?.loading ?? false);
  const [refreshing, setRefreshing] = useState<boolean>(initialState?.refreshing ?? false);
  const [apiError, setApiError] = useState<SquadApiError | null>(initialState?.error ?? null);
  const [exportBusyKey, setExportBusyKey] = useState<ReportExportKind | null>(
    initialState?.exportBusyKey ?? null,
  );
  const [exportSuccess, setExportSuccess] = useState<string | null>(
    initialState?.exportSuccess ?? null,
  );
  const [exportError, setExportError] = useState<SquadApiError | null>(
    initialState?.exportError ?? null,
  );
  const [selectedPlayer, setSelectedPlayer] = useState<SquadPlayerItem | null>(
    initialState?.selectedPlayer ?? null,
  );

  const guardRef = useRef(createStaleRequestGuard());
  const effectiveFranchiseCode = useMemo(() => {
    if (selectedFranchiseCode.trim()) return selectedFranchiseCode.trim().toUpperCase();
    if (viewerIdentity?.franchise_code) return viewerIdentity.franchise_code;
    return franchises[0]?.franchise.code ?? "";
  }, [selectedFranchiseCode, viewerIdentity, franchises]);

  const effectiveRealtimeSync = initialState?.realtimeSync ?? propRealtimeSync;

  const franchiseOptions = useMemo(() => {
    if (franchises.length > 0) {
      return franchises.map((f) => ({ code: f.franchise.code, name: f.franchise.name }));
    }
    if (effectiveFranchiseCode) {
      return [{ code: effectiveFranchiseCode, name: effectiveFranchiseCode }];
    }
    return [];
  }, [franchises, effectiveFranchiseCode]);

  const loadSectionData = useCallback(
    async ({ preserveExisting = false }: { preserveExisting?: boolean } = {}) => {
      if (initialState) return;
      if (!selectedRoom?.id) {
        setLoading(false);
        setRefreshing(false);
        return;
      }
      if (section !== "auction_report" && !effectiveFranchiseCode) {
        setLoading(false);
        setRefreshing(false);
        return;
      }

      const reqKey = `section:${section}`;
      const handle = guardRef.current.begin(reqKey);
      if (preserveExisting) {
        setRefreshing(true);
      } else {
        setLoading(true);
      }
      setApiError(null);

      const baseParams = {
        authToken,
        roomId: selectedRoom.id,
        franchiseCode: effectiveFranchiseCode,
        signal: handle.signal,
      };

      try {
        if (section === "overview") {
          const res = await fetchFranchiseSquadSummary(baseParams);
          if (!handle.isLatest()) return;
          setSummaryData(res);
          setValidationData(res.validation);
        } else if (section === "squad") {
          const res = await fetchFranchiseSquad({ ...baseParams, filters });
          if (!handle.isLatest()) return;
          setSquadData(res);
          setSummaryData(res.summary);
          setValidationData(res.summary.validation);
        } else if (section === "validation") {
          const res = await fetchFranchiseSquadValidation(baseParams);
          if (!handle.isLatest()) return;
          setValidationData(res);
        } else if (section === "purse") {
          const res = await fetchFranchisePurseTransactions(baseParams);
          if (!handle.isLatest()) return;
          setPurseTxData(res);
        } else if (section === "franchise_report") {
          const [sqReport, pReport] = await Promise.all([
            fetchFranchiseSquadReport(baseParams),
            fetchFranchisePurseReport(baseParams),
          ]);
          if (!handle.isLatest()) return;
          setFranchiseSquadReport(sqReport);
          setFranchisePurseReport(pReport);
        } else if (section === "auction_report") {
          const res = await fetchAuctionWideReport({
            authToken,
            roomId: selectedRoom.id,
            signal: handle.signal,
          });
          if (!handle.isLatest()) return;
          setAuctionReport(res);
        }
      } catch (err) {
        if (err instanceof Error && err.name === "AbortError") {
          return;
        }
        if (!handle.isLatest()) return;
        if (err instanceof SquadApiError) {
          setApiError(err);
        } else {
          setApiError(new SquadApiError(0, "network", "Unable to load franchise report data."));
        }
      } finally {
        if (handle.isLatest()) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    },
    [initialState, section, selectedRoom?.id, effectiveFranchiseCode, authToken, filters],
  );

  const loadSectionRef = useRef(loadSectionData);
  useEffect(() => {
    loadSectionRef.current = loadSectionData;
  }, [loadSectionData]);

  const coordinatorRef = useRef<ReturnType<typeof createRefreshCoordinator> | null>(null);

  useEffect(() => {
    const guard = guardRef.current;
    const coordinator = createRefreshCoordinator(
      async () => {
        await loadSectionRef.current({ preserveExisting: true });
      },
      { debounceMs: 120 },
    );
    coordinatorRef.current = coordinator;
    return () => {
      guard.abortAll();
      coordinator.dispose();
      coordinatorRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (initialState) return;
    guardRef.current.abortAll();
    coordinatorRef.current?.resetContext();
    setSummaryData(null);
    setSquadData(null);
    setValidationData(null);
    setPurseTxData(null);
    setFranchiseSquadReport(null);
    setFranchisePurseReport(null);
    setAuctionReport(null);
    setSelectedPlayer(null);
    setApiError(null);
    setExportSuccess(null);
    setExportError(null);
    setRefreshing(false);
  }, [selectedRoom?.id, effectiveFranchiseCode, initialState]);

  useEffect(() => {
    const timer = setTimeout(() => {
      setFilters((prev) => (prev.search === searchInput ? prev : { ...prev, search: searchInput }));
    }, 220);
    return () => clearTimeout(timer);
  }, [searchInput]);

  const loadCurrentSection = useCallback(async () => {
    await loadSectionData({ preserveExisting: false });
  }, [loadSectionData]);

  useEffect(() => {
    if (initialState) return;
    if (!effectiveRealtimeSync?.lastSignal) return;
    const { plan } = effectiveRealtimeSync.lastSignal;
    if (plan.scopes.size === 0) return;

    const sectionMatches =
      plan.requiresFullReconcile ||
      (section === "overview" && plan.scopes.has("overview") && plan.affectsActiveFranchise) ||
      (section === "squad" && plan.scopes.has("squad") && plan.affectsActiveFranchise) ||
      (section === "validation" && plan.scopes.has("validation") && plan.affectsActiveFranchise) ||
      (section === "purse" && plan.scopes.has("purse") && plan.affectsActiveFranchise) ||
      (section === "franchise_report" &&
        plan.scopes.has("franchise_report") &&
        plan.affectsActiveFranchise) ||
      (section === "auction_report" && plan.scopes.has("auction_report"));

    if (sectionMatches) {
      coordinatorRef.current?.schedule(plan.scopes);
    }
  }, [initialState, effectiveRealtimeSync?.lastSignal, section]);

  const handleExport = useCallback(
    async (kind: ReportExportKind) => {
      if (!selectedRoom?.id || exportBusyKey !== null) return;
      if (
        (kind === "franchise_squad_csv" ||
          kind === "franchise_squad_pdf" ||
          kind === "franchise_purse_csv" ||
          kind === "franchise_purse_pdf") &&
        !effectiveFranchiseCode
      ) {
        return;
      }

      const handle = guardRef.current.begin(`export:${kind}`);
      setExportBusyKey(kind);
      setExportSuccess(null);
      setExportError(null);

      try {
        const result = await downloadReportFile({
          kind,
          authToken,
          roomId: selectedRoom.id,
          franchiseCode: effectiveFranchiseCode,
          signal: handle.signal,
        });
        if (!handle.isLatest()) return;
        setExportSuccess(
          `Downloaded ${result.filename} (${result.sizeBytes.toLocaleString("en-IN")} bytes).`,
        );
      } catch (err) {
        if (err instanceof Error && err.name === "AbortError") {
          return;
        }
        if (!handle.isLatest()) return;
        if (err instanceof SquadApiError) {
          setExportError(err);
        } else {
          setExportError(new SquadApiError(0, "network", "Report download failed."));
        }
      } finally {
        if (handle.isLatest()) {
          setExportBusyKey(null);
        }
      }
    },
    [selectedRoom?.id, exportBusyKey, effectiveFranchiseCode, authToken],
  );

  useEffect(() => {
    void loadCurrentSection();
  }, [loadCurrentSection]);

  const activeSummary = squadData?.summary ?? summaryData;
  const activePurse: FranchisePurseSummaryResponse | null =
    purseTxData?.purse ?? activeSummary?.purse_summary ?? null;
  const activeValidation = validationData ?? activeSummary?.validation ?? null;
  const modeLabel =
    activeSummary?.mode_display_name ??
    selectedRoom?.mode?.display_name ??
    (selectedRoom?.mode?.code === "vintage"
      ? "Vintage Mode (2008–2017)"
      : selectedRoom?.mode?.code === "fiery"
        ? "Fiery Mode (2018–2027)"
        : "Simulation Mode");

  const hasFiltersActive =
    filters.search.trim() !== "" ||
    filters.acquisition_type !== "all" ||
    filters.role !== "all" ||
    filters.nationality_filter !== "all";

  return (
    <section
      id="squad-builder"
      aria-label="Squad Builder and Franchise Dashboard"
      className="mx-auto max-w-7xl px-6 py-10"
    >
      {/* Shared Context Banner */}
      <div className="rounded-2xl border border-arena-gold/25 bg-arena-panel p-5">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <p className="text-xs font-bold uppercase tracking-[.28em] text-arena-gold">
              Franchise Squad Builder · Validation &amp; Purse Ledger
            </p>
            <h2 className="mt-1.5 text-2xl font-black text-white">
              {activeSummary
                ? `${activeSummary.franchise.name} (${activeSummary.franchise.code})`
                : effectiveFranchiseCode
                  ? `Franchise Dashboard · ${effectiveFranchiseCode}`
                  : "Franchise Squad Dashboard"}
            </h2>
            <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px] text-arena-muted">
              <span className="rounded-full border border-white/15 bg-black/30 px-2.5 py-0.5 text-white">
                Room: {selectedRoom ? `${selectedRoom.room_code} (${selectedRoom.status})` : "None selected"}
              </span>
              {selectedRoom && (
                <span className="rounded-full border border-arena-gold/30 bg-arena-gold/10 px-2.5 py-0.5 font-semibold text-arena-gold">
                  {modeLabel}
                </span>
              )}
              {selectedRoom?.rule_profile && (
                <span className="rounded-full border border-white/15 bg-black/30 px-2.5 py-0.5">
                  Rule: {selectedRoom.rule_profile.name} v{selectedRoom.rule_profile.version} (
                  {selectedRoom.rule_profile.status})
                </span>
              )}
              <span className="rounded-full border border-white/15 bg-black/30 px-2.5 py-0.5">
                Sync Seq #{lastSequence}
              </span>
              {effectiveRealtimeSync && (
                <span
                  aria-live="polite"
                  className={`rounded-full border px-2.5 py-0.5 font-semibold ${
                    effectiveRealtimeSync.syncPhase === "connected" ||
                    effectiveRealtimeSync.syncPhase === "snapshot_refreshed"
                      ? "border-emerald-400/35 bg-emerald-500/10 text-emerald-200"
                      : effectiveRealtimeSync.syncPhase === "reconnecting" ||
                          effectiveRealtimeSync.syncPhase === "synchronizing"
                        ? "border-amber-400/35 bg-amber-500/10 text-amber-200"
                        : "border-red-400/35 bg-red-500/10 text-red-200"
                  }`}
                >
                  {effectiveRealtimeSync.syncPhase === "connected"
                    ? "Connected"
                    : effectiveRealtimeSync.syncPhase === "snapshot_refreshed"
                      ? "Snapshot refreshed"
                      : effectiveRealtimeSync.syncPhase === "synchronizing"
                        ? "Synchronizing"
                        : effectiveRealtimeSync.syncPhase === "reconnecting"
                          ? "Reconnecting"
                          : effectiveRealtimeSync.syncPhase === "stale"
                            ? "Stale"
                            : "Offline"}
                </span>
              )}
              {refreshing && (
                <span className="rounded-full border border-amber-400/35 bg-amber-500/10 px-2.5 py-0.5 font-semibold text-amber-200">
                  Synchronizing dashboard...
                </span>
              )}
            </div>
            {effectiveRealtimeSync &&
              (effectiveRealtimeSync.isStale || effectiveRealtimeSync.syncError) && (
                <div
                  role="status"
                  className="mt-2.5 flex flex-wrap items-center gap-2 rounded-lg border border-amber-400/35 bg-amber-500/10 px-3 py-1.5 text-[11px] text-amber-100"
                >
                  <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-300" />
                  <span>
                    {effectiveRealtimeSync.syncError ||
                      "Displayed dashboard state may be stale until reconciled with PostgreSQL."}
                  </span>
                  {effectiveRealtimeSync.onReconcileNow && (
                    <button
                      type="button"
                      onClick={effectiveRealtimeSync.onReconcileNow}
                      className="rounded border border-amber-300/40 bg-black/30 px-2 py-0.5 font-bold text-white hover:bg-black/50"
                    >
                      Reconcile Now
                    </button>
                  )}
                </div>
              )}
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            {franchiseOptions.length > 0 && (
              <label className="flex items-center gap-2 text-xs text-arena-muted">
                <span className="font-semibold">Franchise:</span>
                <select
                  aria-label="Active franchise"
                  value={effectiveFranchiseCode}
                  onChange={(e) => onSelectFranchiseCode?.(e.target.value)}
                  className="rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs font-bold text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
                >
                  {franchiseOptions.map((f) => (
                    <option key={f.code} value={f.code}>
                      {f.code} — {f.name}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <button
              type="button"
              onClick={() => void loadCurrentSection()}
              disabled={loading || !selectedRoom}
              className="inline-flex items-center gap-1.5 rounded-lg border border-white/15 bg-white/5 px-3 py-2 text-xs font-semibold text-white hover:bg-white/10 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
              Refresh Data
            </button>
            {onReturnToAuctionRoom && (
              <button
                type="button"
                onClick={onReturnToAuctionRoom}
                className="inline-flex items-center gap-1.5 rounded-lg bg-arena-gold px-3.5 py-2 text-xs font-bold text-black hover:brightness-110 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
              >
                <ArrowLeft className="h-3.5 w-3.5" />
                Live Auction Room
              </button>
            )}
          </div>
        </div>
      </div>

      {/* Main Layout: Responsive Sidebar + Content */}
      <div className="mt-6 flex flex-col gap-6 lg:flex-row">
        <nav
          aria-label="Squad Dashboard Sections"
          className="flex gap-2 overflow-x-auto pb-2 lg:w-64 lg:shrink-0 lg:flex-col lg:overflow-visible lg:pb-0"
        >
          {NAV_SECTIONS.map((item) => {
            const isActive = section === item.id;
            return (
              <button
                key={item.id}
                type="button"
                aria-current={isActive ? "page" : undefined}
                onClick={() => setSection(item.id)}
                className={`min-w-[165px] shrink-0 rounded-xl border px-3.5 py-3 text-left transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold lg:min-w-0 lg:w-full ${
                  isActive
                    ? "border-arena-gold/60 bg-arena-gold/15 text-white"
                    : "border-white/10 bg-arena-panel text-arena-muted hover:border-white/25 hover:text-white"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-bold">{item.label}</span>
                  {item.phaseBadge && (
                    <span className="rounded-full border border-white/15 bg-black/30 px-2 py-0.5 text-[10px] font-semibold text-arena-muted">
                      {item.phaseBadge}
                    </span>
                  )}
                </div>
                <p className="mt-1 text-[11px] opacity-80">{item.subtitle}</p>
              </button>
            );
          })}
        </nav>

        <div className="min-w-0 flex-1 space-y-6">
          {/* Missing room or auth guidance */}
          {!selectedRoom ? (
            <div className="rounded-2xl border border-white/10 bg-arena-panel p-8 text-center">
              <Users className="mx-auto h-8 w-8 text-arena-gold" />
              <h3 className="mt-3 text-lg font-bold text-white">No Simulation Room Selected</h3>
              <p className="mx-auto mt-2 max-w-md text-xs leading-5 text-arena-muted">
                Sign in with your Supabase Bearer JWT and select or create a simulation room in the
                Live Auction Room view to inspect franchise squads, validation rules, purse
                ledgers, and export reports.
              </p>
              {onReturnToAuctionRoom && (
                <button
                  type="button"
                  onClick={onReturnToAuctionRoom}
                  className="mt-5 rounded-lg bg-arena-gold px-4 py-2 text-xs font-bold text-black hover:brightness-110"
                >
                  Select Room &amp; Sign In
                </button>
              )}
            </div>
          ) : apiError ? (
            <div
              role="alert"
              className="rounded-2xl border border-red-400/35 bg-red-500/10 p-6 text-red-100"
            >
              <div className="flex items-start justify-between gap-4">
                <div className="flex items-start gap-3">
                  {apiError.kind === "unauthorized" || apiError.kind === "forbidden" ? (
                    <Lock className="mt-0.5 h-5 w-5 shrink-0 text-red-300" />
                  ) : (
                    <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-red-300" />
                  )}
                  <div>
                    <h3 className="text-sm font-bold text-white">
                      {apiError.status === 401
                        ? "Authentication Required (HTTP 401)"
                        : apiError.status === 403
                          ? "Franchise Access Restricted (HTTP 403)"
                          : apiError.status === 404
                            ? "Franchise or Room Not Found (HTTP 404)"
                            : `Unable to Load Data${apiError.status ? ` (HTTP ${apiError.status})` : ""}`}
                    </h3>
                    <p className="mt-1 text-xs leading-5 text-red-200">{apiError.detail}</p>
                  </div>
                </div>
                <div className="flex shrink-0 gap-2">
                  <button
                    type="button"
                    onClick={() => void loadCurrentSection()}
                    className="rounded-lg border border-red-300/40 bg-black/30 px-3 py-1.5 text-xs font-bold text-white hover:bg-black/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
                  >
                    Retry
                  </button>
                  {apiError.status === 401 && onReturnToAuctionRoom && (
                    <button
                      type="button"
                      onClick={onReturnToAuctionRoom}
                      className="rounded-lg bg-arena-gold px-3 py-1.5 text-xs font-bold text-black hover:brightness-110"
                    >
                      Open Auth Bar
                    </button>
                  )}
                </div>
              </div>
            </div>
          ) : loading &&
            ((section === "overview" && !activeSummary) ||
              (section === "squad" && !squadData) ||
              (section === "validation" && !activeValidation) ||
              (section === "purse" && !purseTxData) ||
              (section === "franchise_report" && (!franchiseSquadReport || !franchisePurseReport)) ||
              (section === "auction_report" && !auctionReport)) ? (
            <LoadingSkeleton />
          ) : null}

          {exportSuccess && !exportError && (
            <div
              role="status"
              className="flex items-center justify-between gap-3 rounded-xl border border-emerald-400/35 bg-emerald-500/10 px-4 py-3 text-xs text-emerald-100"
            >
              <span className="flex items-center gap-2">
                <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-300" />
                {exportSuccess}
              </span>
              <button
                type="button"
                onClick={() => setExportSuccess(null)}
                className="text-emerald-200 hover:text-white"
              >
                Dismiss
              </button>
            </div>
          )}

          {exportError && (
            <div
              role="alert"
              className="flex items-center justify-between gap-3 rounded-xl border border-red-400/35 bg-red-500/10 px-4 py-3 text-xs text-red-100"
            >
              <span className="flex items-center gap-2">
                <AlertCircle className="h-4 w-4 shrink-0 text-red-300" />
                Export Failed{exportError.status ? ` (HTTP ${exportError.status})` : ""}:{" "}
                {exportError.detail}
              </span>
              <button
                type="button"
                onClick={() => setExportError(null)}
                className="text-red-200 hover:text-white"
              >
                Dismiss
              </button>
            </div>
          )}

          {/* 1. OVERVIEW DASHBOARD */}
          {section === "overview" && selectedRoom && !apiError && activeSummary && (
            <div className="space-y-6">
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
                <div className="rounded-2xl border border-white/10 bg-arena-panel p-4">
                  <span className="text-[11px] font-semibold uppercase tracking-wider text-arena-muted">
                    Squad Size
                  </span>
                  <div className="mt-2 flex items-baseline justify-between">
                    <span className="text-2xl font-black text-white">
                      {activeSummary.composition.total_players}
                    </span>
                    <span className="text-xs text-arena-muted">
                      Target {activeSummary.validation.min_squad_size}–
                      {activeSummary.validation.max_squad_size}
                    </span>
                  </div>
                  <p className="mt-2 text-[11px] text-arena-muted">
                    Retained: {activeSummary.composition.retained_count} · Auction + RTM:{" "}
                    {activeSummary.composition.auction_purchased_count +
                      activeSummary.composition.rtm_purchased_count}
                  </p>
                </div>

                <div className="rounded-2xl border border-white/10 bg-arena-panel p-4">
                  <span className="text-[11px] font-semibold uppercase tracking-wider text-arena-muted">
                    Remaining Purse
                  </span>
                  <div className="mt-2 text-2xl font-black text-arena-gold">
                    {formatInrCroresSymbol(activeSummary.purse_summary.remaining_purse_inr)}
                  </div>
                  <p className="mt-2 text-[11px] text-arena-muted">
                    Spent {formatSpendingPercent(activeSummary.purse_summary.spending_percentage)} of{" "}
                    {formatInrCroresSymbol(activeSummary.purse_summary.initial_purse_inr)}
                  </p>
                </div>

                <div className="rounded-2xl border border-white/10 bg-arena-panel p-4">
                  <span className="text-[11px] font-semibold uppercase tracking-wider text-arena-muted">
                    Deductions &amp; Auction Spend
                  </span>
                  <div className="mt-2 space-y-1 text-xs">
                    <div className="flex justify-between">
                      <span className="text-arena-muted">Retentions:</span>
                      <span className="font-bold text-white">
                        {formatInrCroresSymbol(activeSummary.purse_summary.retention_deductions_inr)}
                      </span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-arena-muted">Auction Purchases:</span>
                      <span className="font-bold text-white">
                        {formatInrCroresSymbol(activeSummary.purse_summary.auction_spending_inr)}
                      </span>
                    </div>
                  </div>
                </div>

                <div
                  className={`rounded-2xl border p-4 ${
                    activeSummary.validation.valid
                      ? activeSummary.validation.warnings.length > 0
                        ? "border-amber-400/40 bg-amber-500/10"
                        : "border-emerald-400/40 bg-emerald-500/10"
                      : "border-red-400/40 bg-red-500/10"
                  }`}
                >
                  <span className="text-[11px] font-semibold uppercase tracking-wider text-arena-muted">
                    Squad Validation Status
                  </span>
                  <div className="mt-2 flex items-center gap-2 text-lg font-black text-white">
                    {activeSummary.validation.valid ? (
                      <ShieldCheck className="h-5 w-5 text-emerald-300" />
                    ) : (
                      <AlertCircle className="h-5 w-5 text-red-300" />
                    )}
                    <span>{activeSummary.validation.valid ? "Valid Squad" : "Action Required"}</span>
                  </div>
                  <p className="mt-2 text-[11px] text-arena-muted">
                    {activeSummary.validation.errors.length} error(s) ·{" "}
                    {activeSummary.validation.warnings.length} warning(s)
                  </p>
                </div>
              </div>

              <div className="rounded-2xl border border-white/10 bg-arena-panel p-5">
                <h3 className="text-sm font-bold uppercase tracking-wider text-arena-gold">
                  Franchise Overview &amp; Nationality Audit
                </h3>
                <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                  <div className="rounded-xl border border-white/10 bg-black/25 p-3.5 text-xs">
                    <span className="text-arena-muted">Verified Domestic Players</span>
                    <p className="mt-1 text-xl font-black text-emerald-300">
                      {activeSummary.composition.domestic_count}
                    </p>
                  </div>
                  <div className="rounded-xl border border-white/10 bg-black/25 p-3.5 text-xs">
                    <span className="text-arena-muted">Verified Overseas Players</span>
                    <p className="mt-1 text-xl font-black text-sky-300">
                      {activeSummary.composition.overseas_count}
                      <span className="ml-1.5 text-xs font-normal text-arena-muted">
                        / max {activeSummary.validation.max_overseas_players}
                      </span>
                    </p>
                  </div>
                  <div className="rounded-xl border border-white/10 bg-black/25 p-3.5 text-xs">
                    <span className="text-arena-muted">Unknown Nationality Count</span>
                    <p className="mt-1 text-xl font-black text-white">
                      {activeSummary.composition.unverified_nationality_count}
                    </p>
                  </div>
                </div>
                <div className="mt-5">
                  <SquadCompositionSummary composition={activeSummary.composition} />
                </div>
              </div>
            </div>
          )}

          {/* 2. MY SQUAD SECTION */}
          {section === "squad" && selectedRoom && !apiError && squadData && (
            <div className="space-y-6">
              <div className="rounded-2xl border border-white/10 bg-arena-panel p-5">
                <div className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
                  <div>
                    <h3 className="text-sm font-bold uppercase tracking-wider text-arena-gold">
                      My Squad ({squadData.total_matching} matching of{" "}
                      {squadData.summary.composition.total_players})
                    </h3>
                    <p className="mt-1 text-xs text-arena-muted">
                      Server-filtered squad from committed retentions and SOLD simulation lots.
                    </p>
                  </div>
                  {hasFiltersActive && (
                    <button
                      type="button"
                      onClick={() => {
                        setSearchInput("");
                        setFilters(DEFAULT_SQUAD_FILTERS);
                      }}
                      className="self-start rounded-lg border border-white/15 px-3 py-1.5 text-xs font-semibold text-arena-muted hover:bg-white/5 hover:text-white"
                    >
                      Reset Filters
                    </button>
                  )}
                </div>

                {/* Search & Filters */}
                <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                  <div className="relative">
                    <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-arena-muted" />
                    <input
                      type="search"
                      aria-label="Search squad players by name"
                      value={searchInput}
                      onChange={(e) => setSearchInput(e.target.value)}
                      placeholder="Search player name..."
                      className="w-full rounded-lg border border-white/15 bg-black/40 py-2 pl-8 pr-3 text-xs text-white placeholder:text-arena-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
                    />
                  </div>
                  <select
                    aria-label="Filter by acquisition type"
                    value={filters.acquisition_type}
                    onChange={(e) =>
                      setFilters((prev) => ({
                        ...prev,
                        acquisition_type: e.target.value as AcquisitionFilterValue,
                      }))
                    }
                    className="rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
                  >
                    <option value="all">All acquisitions</option>
                    <option value="retained">Retained</option>
                    <option value="auction_purchased">Auction purchased</option>
                    <option value="rtm_purchase">RTM purchased</option>
                  </select>
                  <select
                    aria-label="Filter by role"
                    value={filters.role}
                    onChange={(e) =>
                      setFilters((prev) => ({ ...prev, role: e.target.value as RoleFilterValue }))
                    }
                    className="rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
                  >
                    <option value="all">All roles</option>
                    <option value="wicket_keeper">Wicketkeepers</option>
                    <option value="batter">Batters</option>
                    <option value="all_rounder">All-rounders</option>
                    <option value="bowler">Bowlers</option>
                    <option value="unknown">Unknown / unclassified role</option>
                  </select>
                  <select
                    aria-label="Filter by nationality"
                    value={filters.nationality_filter}
                    onChange={(e) =>
                      setFilters((prev) => ({
                        ...prev,
                        nationality_filter: e.target.value as NationalityFilterValue,
                      }))
                    }
                    className="rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
                  >
                    <option value="all">All nationalities</option>
                    <option value="domestic">Domestic</option>
                    <option value="overseas">Overseas</option>
                    <option value="unverified">Unverified nationality</option>
                  </select>
                </div>

                {/* Empty Squad / Empty Search Results */}
                {squadData.players.length === 0 ? (
                  <div className="mt-6 rounded-xl border border-white/10 bg-black/25 p-8 text-center text-xs text-arena-muted">
                    {hasFiltersActive
                      ? "No squad players match your current search and filter criteria."
                      : "This franchise has no retained or auction-acquired players in this room yet."}
                  </div>
                ) : (
                  <>
                    {/* Desktop / Tablet Full-Width Table */}
                    <div className="mt-5 hidden overflow-x-auto md:block">
                      <table className="w-full border-collapse text-left text-xs">
                        <thead>
                          <tr className="border-b border-white/10 text-[11px] uppercase tracking-wider text-arena-muted">
                            <th className="py-2.5 pr-4">Player</th>
                            <th className="py-2.5 pr-4">Role</th>
                            <th className="py-2.5 pr-4">Nationality</th>
                            <th className="py-2.5 pr-4">Acquisition</th>
                            <th className="py-2.5 pr-4">Season</th>
                            <th className="py-2.5 pr-4 text-right">Price / Deduction</th>
                            <th className="py-2.5 pr-4">Verification</th>
                            <th className="py-2.5 text-right">Details</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-white/10">
                          {squadData.players.map((p) => {
                            const nat = describePlayerNationality(p);
                            const roleLabel = describePlayerRole(p);
                            const acq = getAcquisitionBadgeMeta(p.acquisition_type);
                            return (
                              <tr key={`${p.acquisition_type}-${p.acquisition_source_id}`} className="hover:bg-white/[0.03]">
                                <td className="py-3 pr-4">
                                  <div className="flex items-center gap-3">
                                    <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-arena-gold/30 bg-arena-gold/10 text-xs font-black text-arena-gold">
                                      {getPlayerInitials(p.full_name)}
                                    </div>
                                    <div>
                                      <div className="font-bold text-white">{p.full_name}</div>
                                      <div className="text-[11px] text-arena-muted">
                                        {p.simulation_franchise_code}
                                      </div>
                                    </div>
                                  </div>
                                </td>
                                <td className="py-3 pr-4">
                                  <span
                                    className={
                                      p.role ? "font-medium text-white/90" : "text-arena-muted italic"
                                    }
                                  >
                                    {roleLabel}
                                  </span>
                                </td>
                                <td className="py-3 pr-4">
                                  <span
                                    className={`inline-block rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${
                                      nat.category === "domestic"
                                        ? "border-emerald-400/30 bg-emerald-500/10 text-emerald-200"
                                        : nat.category === "overseas"
                                          ? "border-sky-400/30 bg-sky-500/10 text-sky-200"
                                          : "border-white/15 bg-white/5 text-arena-muted"
                                    }`}
                                  >
                                    {nat.label}
                                  </span>
                                </td>
                                <td className="py-3 pr-4">
                                  <span
                                    className={`inline-block rounded-full border px-2.5 py-0.5 text-[11px] font-bold ${acq.badgeClass}`}
                                  >
                                    {acq.label}
                                  </span>
                                </td>
                                <td className="py-3 pr-4 text-arena-muted">
                                  {p.historical_context.auction_year ?? "—"}
                                </td>
                                <td className="py-3 pr-4 text-right font-bold text-arena-gold">
                                  {formatInrCroresSymbol(p.acquisition_price_inr)}
                                </td>
                                <td className="py-3 pr-4">
                                  <span
                                    className={`text-[11px] font-semibold ${
                                      p.attributes_verified ? "text-emerald-300" : "text-amber-300"
                                    }`}
                                  >
                                    {p.attributes_verified ? "Verified" : "Unverified Attrs"}
                                  </span>
                                </td>
                                <td className="py-3 text-right">
                                  <button
                                    type="button"
                                    onClick={() => setSelectedPlayer(p)}
                                    className="rounded-lg border border-white/15 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-white/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
                                  >
                                    Inspect
                                  </button>
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>

                    {/* Mobile Player Cards */}
                    <div className="mt-5 grid gap-3 md:hidden">
                      {squadData.players.map((p) => {
                        const nat = describePlayerNationality(p);
                        const roleLabel = describePlayerRole(p);
                        const acq = getAcquisitionBadgeMeta(p.acquisition_type);
                        return (
                          <div
                            key={`${p.acquisition_type}-${p.acquisition_source_id}`}
                            className="rounded-xl border border-white/10 bg-black/30 p-4 text-xs"
                          >
                            <div className="flex items-start justify-between gap-3">
                              <div className="flex items-center gap-3">
                                <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-arena-gold/30 bg-arena-gold/10 font-black text-arena-gold">
                                  {getPlayerInitials(p.full_name)}
                                </div>
                                <div>
                                  <p className="font-bold text-white">{p.full_name}</p>
                                  <p className="text-[11px] text-arena-muted">{roleLabel}</p>
                                </div>
                              </div>
                              <span
                                className={`rounded-full border px-2 py-0.5 text-[10px] font-bold ${acq.badgeClass}`}
                              >
                                {acq.label}
                              </span>
                            </div>
                            <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-white/10 pt-2.5">
                              <span className="text-[11px] text-arena-muted">{nat.label}</span>
                              <span className="font-bold text-arena-gold">
                                {formatInrCroresSymbol(p.acquisition_price_inr)}
                              </span>
                            </div>
                            <button
                              type="button"
                              onClick={() => setSelectedPlayer(p)}
                              className="mt-3 w-full rounded-lg border border-white/15 py-1.5 text-[11px] font-semibold text-white hover:bg-white/10"
                            >
                              View Player Details
                            </button>
                          </div>
                        );
                      })}
                    </div>
                  </>
                )}
              </div>

              <SquadCompositionSummary composition={squadData.summary.composition} />
            </div>
          )}

          {/* 3. SQUAD VALIDATION SECTION */}
          {section === "validation" && selectedRoom && !apiError && activeValidation && (
            <div className="space-y-6">
              <div
                className={`rounded-2xl border p-5 ${
                  activeValidation.valid
                    ? activeValidation.warnings.length > 0
                      ? "border-amber-400/40 bg-amber-500/10"
                      : "border-emerald-400/40 bg-emerald-500/10"
                    : "border-red-400/40 bg-red-500/10"
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-4">
                  <div className="flex items-start gap-3">
                    {activeValidation.valid ? (
                      <CheckCircle2 className="mt-0.5 h-6 w-6 text-emerald-300" />
                    ) : (
                      <AlertCircle className="mt-0.5 h-6 w-6 text-red-300" />
                    )}
                    <div>
                      <h3 className="text-lg font-black text-white">
                        {activeValidation.valid
                          ? "Squad Meets All Pinned Rule Constraints"
                          : "Squad Validation Failed — Blocking Errors Found"}
                      </h3>
                      <p className="mt-1 text-xs text-white/80">
                        Evaluated authoritatively by backend rule engine against{" "}
                        <span className="font-bold">{activeValidation.rule_profile_name}</span> v
                        {activeValidation.rule_profile_version} ({activeValidation.rule_profile_status}).
                      </p>
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => void loadCurrentSection()}
                    disabled={loading}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-white/25 bg-black/30 px-3.5 py-2 text-xs font-bold text-white hover:bg-black/50 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
                  >
                    <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
                    Refresh Validation
                  </button>
                </div>
              </div>

              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
                <div className="rounded-2xl border border-white/10 bg-arena-panel p-4 text-xs">
                  <span className="text-arena-muted">Current Squad Size</span>
                  <p className="mt-1.5 text-2xl font-black text-white">
                    {activeValidation.squad_size}
                  </p>
                  <p className="mt-1 text-[11px] text-arena-muted">
                    Min: {activeValidation.min_squad_size} · Max: {activeValidation.max_squad_size}
                  </p>
                </div>

                <div className="rounded-2xl border border-white/10 bg-arena-panel p-4 text-xs">
                  <span className="text-arena-muted">Overseas Players</span>
                  <p className="mt-1.5 text-2xl font-black text-sky-300">
                    {activeValidation.overseas_count} / {activeValidation.max_overseas_players}
                  </p>
                  <p className="mt-1 text-[11px] text-arena-muted">
                    Domestic verified: {activeValidation.domestic_count}
                  </p>
                </div>

                <div className="rounded-2xl border border-white/10 bg-arena-panel p-4 text-xs">
                  <span className="text-arena-muted">Remaining Purse</span>
                  <p className="mt-1.5 text-2xl font-black text-arena-gold">
                    {formatInrCroresSymbol(activeValidation.remaining_purse)}
                  </p>
                  <p className="mt-1 text-[11px] text-arena-muted">
                    Ledger Reconciled: {activeValidation.ledger_reconciled ? "Yes" : "NO"}
                  </p>
                </div>

                <div className="rounded-2xl border border-white/10 bg-arena-panel p-4 text-xs">
                  <span className="text-arena-muted">Incomplete / Unverified Metadata</span>
                  <p className="mt-1.5 text-2xl font-black text-white">
                    {activeValidation.unverified_nationality_count} Nat ·{" "}
                    {activeValidation.unverified_role_count} Role
                  </p>
                  <p className="mt-1 text-[11px] text-arena-muted">
                    Neutral metadata gaps do not auto-classify players.
                  </p>
                </div>
              </div>

              <div className="grid gap-4 lg:grid-cols-2">
                <div className="rounded-2xl border border-red-400/30 bg-red-500/[0.07] p-5">
                  <div className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-red-300">
                    <AlertCircle className="h-4 w-4" />
                    Blocking Errors ({activeValidation.errors.length})
                  </div>
                  {activeValidation.errors.length === 0 ? (
                    <p className="mt-3 text-xs text-emerald-200">
                      No blocking rule violations detected.
                    </p>
                  ) : (
                    <ul className="mt-3 list-disc space-y-1.5 pl-4 text-xs text-red-100">
                      {activeValidation.errors.map((err, i) => (
                        <li key={i}>{err}</li>
                      ))}
                    </ul>
                  )}
                </div>

                <div className="rounded-2xl border border-amber-400/30 bg-amber-500/[0.07] p-5">
                  <div className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-amber-300">
                    <AlertTriangle className="h-4 w-4" />
                    Advisories &amp; Warnings ({activeValidation.warnings.length})
                  </div>
                  {activeValidation.warnings.length === 0 ? (
                    <p className="mt-3 text-xs text-arena-muted">No validation advisories.</p>
                  ) : (
                    <ul className="mt-3 list-disc space-y-1.5 pl-4 text-xs text-amber-100">
                      {activeValidation.warnings.map((w, i) => (
                        <li key={i}>{w}</li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>
            </div>
          )}

          {/* 4. PURSE & TRANSACTIONS SECTION */}
          {section === "purse" && selectedRoom && !apiError && activePurse && (
            <div className="space-y-6">
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
                <div className="rounded-2xl border border-white/10 bg-arena-panel p-4 text-xs">
                  <span className="text-arena-muted">Initial Purse</span>
                  <p className="mt-1.5 text-xl font-black text-white">
                    {formatInrCroresSymbol(activePurse.initial_purse_inr)}
                  </p>
                  <p className="mt-1 text-[11px] text-arena-muted">
                    {formatInrExact(activePurse.initial_purse_inr)}
                  </p>
                </div>
                <div className="rounded-2xl border border-white/10 bg-arena-panel p-4 text-xs">
                  <span className="text-arena-muted">Retention Deductions</span>
                  <p className="mt-1.5 text-xl font-black text-white">
                    {formatInrCroresSymbol(activePurse.retention_deductions_inr)}
                  </p>
                  <p className="mt-1 text-[11px] text-arena-muted">
                    Refunds: {formatInrCroresSymbol(activePurse.refunds_inr)}
                  </p>
                </div>
                <div className="rounded-2xl border border-white/10 bg-arena-panel p-4 text-xs">
                  <span className="text-arena-muted">Auction Purchases</span>
                  <p className="mt-1.5 text-xl font-black text-white">
                    {formatInrCroresSymbol(activePurse.auction_spending_inr)}
                  </p>
                  <p className="mt-1 text-[11px] text-arena-muted">
                    Adjustments: {formatInrCroresSymbol(activePurse.adjustments_inr)}
                  </p>
                </div>
                <div className="rounded-2xl border border-arena-gold/35 bg-arena-gold/10 p-4 text-xs">
                  <span className="text-arena-gold">Remaining Purse</span>
                  <p className="mt-1.5 text-2xl font-black text-arena-gold">
                    {formatInrCroresSymbol(activePurse.remaining_purse_inr)}
                  </p>
                  <p className="mt-1 text-[11px] text-white/80">
                    Spent: {formatSpendingPercent(activePurse.spending_percentage)} · RTM Cards:{" "}
                    {activePurse.rtm_cards_remaining}
                  </p>
                </div>
              </div>

              <div className="rounded-2xl border border-white/10 bg-arena-panel p-5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h3 className="flex items-center gap-2 text-sm font-bold uppercase tracking-wider text-arena-gold">
                      <Wallet className="h-4 w-4" />
                      Immutable Purse Ledger ({purseTxData?.total_transactions ?? 0} entries)
                    </h3>
                    <p className="mt-1 text-xs text-arena-muted">
                      Read-only chronological ledger directly from PostgreSQL{" "}
                      <code>FranchisePurseLedger</code>.
                    </p>
                  </div>
                  <span
                    className={`rounded-full border px-3 py-1 text-[11px] font-bold ${
                      activePurse.ledger_reconciled
                        ? "border-emerald-400/35 bg-emerald-500/10 text-emerald-200"
                        : "border-red-400/35 bg-red-500/10 text-red-200"
                    }`}
                  >
                    {activePurse.ledger_reconciled ? "Ledger Reconciled" : "Reconciliation Mismatch"}
                  </span>
                </div>

                {!purseTxData || purseTxData.transactions.length === 0 ? (
                  <p className="mt-5 text-xs text-arena-muted">
                    No ledger transactions recorded yet for this franchise.
                  </p>
                ) : (
                  <div className="mt-4 overflow-x-auto">
                    <table className="w-full border-collapse text-left text-xs">
                      <thead>
                        <tr className="border-b border-white/10 text-[11px] uppercase tracking-wider text-arena-muted">
                          <th className="py-2.5 pr-4">Transaction Type</th>
                          <th className="py-2.5 pr-4">Player</th>
                          <th className="py-2.5 pr-4">Description</th>
                          <th className="py-2.5 pr-4 text-right">Amount</th>
                          <th className="py-2.5 pr-4 text-right">Balance After</th>
                          <th className="py-2.5 pr-4">Date</th>
                          <th className="py-2.5">Reference</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-white/10">
                        {purseTxData.transactions.map((tx: PurseTransactionItem) => (
                          <tr key={tx.id} className="hover:bg-white/[0.03]">
                            <td className="py-3 pr-4">
                              <div className="font-semibold text-white">{tx.category_label}</div>
                              <div className="text-[10px] text-arena-muted">{tx.entry_type}</div>
                            </td>
                            <td className="py-3 pr-4 text-white/90">{tx.player_name ?? "—"}</td>
                            <td className="py-3 pr-4 text-arena-muted">{tx.description}</td>
                            <td
                              className={`py-3 pr-4 text-right font-bold ${
                                tx.amount_inr > 0
                                  ? "text-emerald-300"
                                  : tx.amount_inr < 0
                                    ? "text-amber-300"
                                    : "text-white"
                              }`}
                            >
                              {formatInrSignedCroresSymbol(tx.amount_inr)}
                            </td>
                            <td className="py-3 pr-4 text-right font-bold text-white">
                              {formatInrCroresSymbol(tx.balance_after_inr)}
                            </td>
                            <td className="py-3 pr-4 whitespace-nowrap text-arena-muted">
                              {formatTransactionDate(tx.created_at)}
                            </td>
                            <td className="py-3 font-mono text-[11px] text-arena-muted">
                              {tx.reference_id ?? tx.idempotency_key}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </div>
          )}

          {/* 5. FRANCHISE REPORT & EXPORTS */}
          {section === "franchise_report" &&
            selectedRoom &&
            !apiError &&
            franchiseSquadReport &&
            franchisePurseReport && (
              <div className="space-y-6">
                <div className="rounded-2xl border border-arena-gold/30 bg-arena-panel p-5">
                  <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
                    <div>
                      <h3 className="flex items-center gap-2 text-base font-black text-white">
                        <FileText className="h-4 w-4 text-arena-gold" />
                        Franchise Report — {franchiseSquadReport.franchise.name} (
                        {franchiseSquadReport.franchise.code})
                      </h3>
                      <p className="mt-1 text-xs text-arena-muted">
                        Snapshot generated {formatTransactionDate(franchiseSquadReport.generated_at)} ·{" "}
                        {franchiseSquadReport.report_provenance}
                      </p>
                    </div>
                    <div className="flex flex-wrap gap-2">
                      {(
                        [
                          ["franchise_squad_csv", "Export Squad CSV"],
                          ["franchise_squad_pdf", "Export Squad PDF"],
                          ["franchise_purse_csv", "Export Purse CSV"],
                          ["franchise_purse_pdf", "Export Purse PDF"],
                        ] as const
                      ).map(([kind, label]) => (
                        <button
                          key={kind}
                          type="button"
                          disabled={exportBusyKey !== null}
                          onClick={() => void handleExport(kind)}
                          className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-2 text-xs font-bold transition disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold ${
                            kind.endsWith("_pdf")
                              ? "bg-arena-gold text-black hover:brightness-110"
                              : "border border-arena-gold/40 bg-black/30 text-arena-gold hover:bg-arena-gold/10"
                          }`}
                        >
                          <Download className="h-3.5 w-3.5" />
                          {exportBusyKey === kind ? "Exporting..." : label}
                        </button>
                      ))}
                    </div>
                  </div>
                </div>

                {franchisePurseReport.reconciliation_warning && (
                  <div
                    role="alert"
                    className="rounded-2xl border border-red-400/40 bg-red-500/10 p-4 text-xs text-red-100"
                  >
                    <strong>{franchisePurseReport.financial_status}:</strong>{" "}
                    {franchisePurseReport.reconciliation_warning}
                  </div>
                )}

                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
                  <div className="rounded-2xl border border-white/10 bg-arena-panel p-4 text-xs">
                    <span className="text-arena-muted">Retained Players</span>
                    <p className="mt-1.5 text-2xl font-black text-white">
                      {franchiseSquadReport.retained_players.length}
                    </p>
                  </div>
                  <div className="rounded-2xl border border-white/10 bg-arena-panel p-4 text-xs">
                    <span className="text-arena-muted">Direct Auction Buys</span>
                    <p className="mt-1.5 text-2xl font-black text-white">
                      {franchiseSquadReport.direct_auction_purchases.length}
                    </p>
                  </div>
                  <div className="rounded-2xl border border-white/10 bg-arena-panel p-4 text-xs">
                    <span className="text-arena-muted">RTM Purchases</span>
                    <p className="mt-1.5 text-2xl font-black text-sky-300">
                      {franchiseSquadReport.rtm_purchases.length}
                    </p>
                  </div>
                  <div className="rounded-2xl border border-white/10 bg-arena-panel p-4 text-xs">
                    <span className="text-arena-muted">Ledger Status &amp; Txns</span>
                    <p
                      className={`mt-1.5 text-base font-black ${
                        franchisePurseReport.financial_status === "RECONCILED"
                          ? "text-emerald-300"
                          : "text-red-300"
                      }`}
                    >
                      {franchisePurseReport.financial_status} ({franchisePurseReport.transaction_count})
                    </p>
                  </div>
                </div>

                <div className="rounded-2xl border border-white/10 bg-arena-panel p-5">
                  <h4 className="text-xs font-bold uppercase tracking-wider text-arena-gold">
                    Squad &amp; Acquisition Breakdown ({franchiseSquadReport.players.length} Players)
                  </h4>
                  {franchiseSquadReport.players.length === 0 ? (
                    <p className="mt-4 text-xs text-arena-muted">
                      No retained or auction-acquired players committed for this franchise yet.
                    </p>
                  ) : (
                    <div className="mt-4 overflow-x-auto">
                      <table className="w-full border-collapse text-left text-xs">
                        <thead>
                          <tr className="border-b border-white/10 text-[11px] uppercase tracking-wider text-arena-muted">
                            <th className="py-2 pr-4">Player</th>
                            <th className="py-2 pr-4">Role</th>
                            <th className="py-2 pr-4">Nationality</th>
                            <th className="py-2 pr-4">Acquisition</th>
                            <th className="py-2 pr-4 text-right">Amount</th>
                            <th className="py-2">Historical Context (Separated)</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-white/10">
                          {franchiseSquadReport.players.map((p) => (
                            <tr key={`${p.acquisition_type}-${p.acquisition_source_id}`}>
                              <td className="py-2.5 pr-4 font-bold text-white">{p.full_name}</td>
                              <td className="py-2.5 pr-4 text-arena-muted">
                                {describePlayerRole(p)}
                              </td>
                              <td className="py-2.5 pr-4 text-arena-muted">
                                {describePlayerNationality(p).label}
                              </td>
                              <td className="py-2.5 pr-4">
                                <span
                                  className={`rounded-full border px-2 py-0.5 text-[10px] font-bold ${
                                    getAcquisitionBadgeMeta(p.acquisition_type).badgeClass
                                  }`}
                                >
                                  {getAcquisitionBadgeMeta(p.acquisition_type).label}
                                </span>
                              </td>
                              <td className="py-2.5 pr-4 text-right font-bold text-arena-gold">
                                {formatInrCroresSymbol(p.acquisition_price_inr)}
                              </td>
                              <td className="py-2.5 text-[11px] text-arena-muted">
                                {p.historical_context.historical_franchises.join(", ") || "None"}
                                {p.historical_context.source_status
                                  ? ` · ${p.historical_context.source_status}`
                                  : ""}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>

                <DataQualityAuditBox quality={franchiseSquadReport.data_quality} />
              </div>
            )}

          {/* 6. AUCTION-WIDE REPORT & EXPORTS */}
          {section === "auction_report" && selectedRoom && !apiError && auctionReport && (
            <div className="space-y-6">
              <div className="rounded-2xl border border-arena-gold/30 bg-arena-panel p-5">
                <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
                  <div>
                    <h3 className="flex items-center gap-2 text-base font-black text-white">
                      <BarChart3 className="h-4 w-4 text-arena-gold" />
                      Auction Room Summary — {auctionReport.room_name} ({auctionReport.room_code})
                    </h3>
                    <p className="mt-1 text-xs text-arena-muted">
                      Status: {auctionReport.room_status} · {auctionReport.mode_display_name} ·
                      Generated {formatTransactionDate(auctionReport.generated_at)}
                    </p>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {(
                      [
                        ["auction_results_csv", "Export Auction Results CSV"],
                        ["auction_franchises_csv", "Export Franchise Summary CSV"],
                        ["auction_pdf", "Export Auction PDF"],
                      ] as const
                    ).map(([kind, label]) => (
                      <button
                        key={kind}
                        type="button"
                        disabled={exportBusyKey !== null}
                        onClick={() => void handleExport(kind)}
                        className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-2 text-xs font-bold transition disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold ${
                          kind === "auction_pdf"
                            ? "bg-arena-gold text-black hover:brightness-110"
                            : "border border-arena-gold/40 bg-black/30 text-arena-gold hover:bg-arena-gold/10"
                        }`}
                      >
                        <Download className="h-3.5 w-3.5" />
                        {exportBusyKey === kind ? "Exporting..." : label}
                      </button>
                    ))}
                  </div>
                </div>
              </div>

              {auctionReport.reconciliation_warning && (
                <div
                  role="alert"
                  className="rounded-2xl border border-red-400/40 bg-red-500/10 p-4 text-xs text-red-100"
                >
                  <strong>{auctionReport.financial_status}:</strong>{" "}
                  {auctionReport.reconciliation_warning}
                </div>
              )}

              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
                <div className="rounded-2xl border border-white/10 bg-arena-panel p-4 text-xs">
                  <span className="text-arena-muted">Lots Generated</span>
                  <p className="mt-1.5 text-2xl font-black text-white">
                    {auctionReport.activity.total_lots_generated}
                  </p>
                  <p className="mt-1 text-[11px] text-arena-muted">
                    Sold {auctionReport.activity.sold_lots} · Unsold{" "}
                    {auctionReport.activity.unsold_lots}
                  </p>
                </div>
                <div className="rounded-2xl border border-white/10 bg-arena-panel p-4 text-xs">
                  <span className="text-arena-muted">Withdrawn &amp; Pending Lots</span>
                  <p className="mt-1.5 text-2xl font-black text-white">
                    {auctionReport.activity.withdrawn_lots} / {auctionReport.activity.pending_lots}
                  </p>
                  <p className="mt-1 text-[11px] text-arena-muted">
                    Active OPEN/PAUSED: {auctionReport.activity.open_or_paused_lots}
                  </p>
                </div>
                <div className="rounded-2xl border border-white/10 bg-arena-panel p-4 text-xs">
                  <span className="text-arena-muted">Accepted / Rejected Bids</span>
                  <p className="mt-1.5 text-2xl font-black text-sky-300">
                    {auctionReport.activity.accepted_bids} / {auctionReport.activity.rejected_bids}
                  </p>
                  <p className="mt-1 text-[11px] text-arena-muted">
                    Room Events: {auctionReport.activity.recent_events_count}
                  </p>
                </div>
                <div className="rounded-2xl border border-arena-gold/30 bg-arena-gold/10 p-4 text-xs">
                  <span className="text-arena-gold">Completed Auction Spend</span>
                  <p className="mt-1.5 text-2xl font-black text-arena-gold">
                    {formatInrCroresSymbol(
                      auctionReport.activity.total_completed_auction_spend_inr,
                    )}
                  </p>
                  <p className="mt-1 text-[11px] text-white/80">
                    Top:{" "}
                    {auctionReport.activity.highest_sold_player_name
                      ? `${auctionReport.activity.highest_sold_player_name} (${formatInrCroresSymbol(auctionReport.activity.highest_sold_lot_price_inr ?? 0)})`
                      : "None yet"}
                  </p>
                </div>
              </div>

              <div className="rounded-2xl border border-white/10 bg-arena-panel p-5">
                <h4 className="text-xs font-bold uppercase tracking-wider text-arena-gold">
                  Participating Franchises Summary ({auctionReport.participating_franchises.length})
                </h4>
                <div className="mt-4 overflow-x-auto">
                  <table className="w-full border-collapse text-left text-xs">
                    <thead>
                      <tr className="border-b border-white/10 text-[11px] uppercase tracking-wider text-arena-muted">
                        <th className="py-2 pr-4">Franchise</th>
                        <th className="py-2 pr-4">Squad (Ret/Auc/RTM)</th>
                        <th className="py-2 pr-4">Dom / OS / Unv</th>
                        <th className="py-2 pr-4 text-right">Total Spent</th>
                        <th className="py-2 pr-4 text-right">Remaining</th>
                        <th className="py-2">Ledger</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-white/10">
                      {auctionReport.participating_franchises.map((fr) => (
                        <tr key={fr.franchise.code}>
                          <td className="py-2.5 pr-4 font-bold text-white">
                            {fr.franchise.code} — {fr.franchise.name}
                          </td>
                          <td className="py-2.5 pr-4 text-arena-muted">
                            {fr.squad_size} ({fr.retained_count}/{fr.auction_purchased_count}/
                            {fr.rtm_purchased_count})
                          </td>
                          <td className="py-2.5 pr-4 text-arena-muted">
                            {fr.domestic_count} / {fr.overseas_count} /{" "}
                            {fr.unverified_nationality_count}
                          </td>
                          <td className="py-2.5 pr-4 text-right font-semibold text-white">
                            {formatInrCroresSymbol(fr.total_spent_inr)} (
                            {formatSpendingPercent(fr.spending_percentage)})
                          </td>
                          <td className="py-2.5 pr-4 text-right font-bold text-arena-gold">
                            {formatInrCroresSymbol(fr.remaining_purse_inr)}
                          </td>
                          <td className="py-2.5">
                            <span
                              className={
                                fr.ledger_reconciled
                                  ? "font-semibold text-emerald-300"
                                  : "font-semibold text-red-300"
                              }
                            >
                              {fr.ledger_reconciled ? "RECONCILED" : "FAILED"}
                            </span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>

              <div className="rounded-2xl border border-white/10 bg-arena-panel p-5">
                <h4 className="text-xs font-bold uppercase tracking-wider text-arena-gold">
                  Sold Players &amp; Room Lots ({auctionReport.all_lots.length} lots)
                </h4>
                {auctionReport.all_lots.length === 0 ? (
                  <p className="mt-4 text-xs text-arena-muted">
                    No auction lots have been generated for this room yet.
                  </p>
                ) : (
                  <div className="mt-4 overflow-x-auto">
                    <table className="w-full border-collapse text-left text-xs">
                      <thead>
                        <tr className="border-b border-white/10 text-[11px] uppercase tracking-wider text-arena-muted">
                          <th className="py-2 pr-4">Lot</th>
                          <th className="py-2 pr-4">Player</th>
                          <th className="py-2 pr-4">Role / Nat.</th>
                          <th className="py-2 pr-4">Status</th>
                          <th className="py-2 pr-4">Buyer</th>
                          <th className="py-2 pr-4 text-right">Sold / Base</th>
                          <th className="py-2 text-right">Accepted Bids</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-white/10">
                        {auctionReport.all_lots.map((lt) => (
                          <tr key={lt.lot_id}>
                            <td className="py-2.5 pr-4 text-arena-muted">#{lt.sequence_number}</td>
                            <td className="py-2.5 pr-4 font-bold text-white">{lt.full_name}</td>
                            <td className="py-2.5 pr-4 text-arena-muted">
                              {lt.role_display} · {lt.nationality_code ?? "Unverified"}
                            </td>
                            <td className="py-2.5 pr-4 font-semibold text-white">
                              {lt.lot_status}
                            </td>
                            <td className="py-2.5 pr-4 text-arena-muted">
                              {lt.winning_franchise_code ?? "—"}
                            </td>
                            <td className="py-2.5 pr-4 text-right font-bold text-arena-gold">
                              {lt.sold_price_inr !== null
                                ? formatInrCroresSymbol(lt.sold_price_inr)
                                : `Base ${formatInrCroresSymbol(lt.base_price_inr)}`}
                            </td>
                            <td className="py-2.5 text-right text-arena-muted">
                              {lt.accepted_bid_count}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>

              <DataQualityAuditBox quality={auctionReport.data_quality} />
            </div>
          )}
        </div>
      </div>

      {selectedPlayer && (
        <PlayerDetailModal player={selectedPlayer} onClose={() => setSelectedPlayer(null)} />
      )}
    </section>
  );
}
