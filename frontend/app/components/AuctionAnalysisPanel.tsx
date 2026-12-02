"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  ArrowLeftRight,
  Award,
  CheckCircle2,
  Crown,
  Info,
  Loader2,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  Trophy,
  UserCheck,
} from "lucide-react";
import type { RoomListItem, ViewerIdentity } from "../lib/auctionSync";
import type { SquadRealtimeSyncState } from "./SquadReportsPanel";
import {
  AnalysisLeaderboardEntry,
  AuctionCompleteAnalysisResponse,
  CATEGORY_ORDER,
  describeAiStatusBadge,
  describeConfidenceTierBadge,
  fetchCompleteAuctionAnalysis,
  fetchFranchiseAnalysisDetail,
  FranchiseAnalysisDetailResponse,
  resolveCoverageSummaryMeta,
  retryAuctionAnalysis,
} from "../lib/auctionAnalysisApi";
import {
  createStaleRequestGuard,
  formatInrCroresSymbol,
  SquadApiError,
} from "../lib/squadReportsApi";

export interface AuctionAnalysisInjectedState {
  completeData?: AuctionCompleteAnalysisResponse | null;
  detailData?: FranchiseAnalysisDetailResponse | null;
  loading?: boolean;
  error?: SquadApiError | null;
  selectedFranchiseCode?: string;
  compareFranchiseCode?: string;
}

export interface AuctionAnalysisPanelProps {
  authToken: string;
  selectedRoom: RoomListItem | null;
  selectedFranchiseCode: string;
  onSelectFranchiseCode?: (code: string) => void;
  viewerIdentity: ViewerIdentity | null;
  lastSequence?: number;
  realtimeSync?: SquadRealtimeSyncState;
  onReturnToAuctionRoom?: () => void;
  initialState?: AuctionAnalysisInjectedState;
}

function formatScore(value: string | number): string {
  const num = Number(value);
  return Number.isFinite(num) ? num.toFixed(2) : "0.00";
}

function getRankVisualMeta(rank: number): {
  badgeClass: string;
  rowClass: string;
  accentLabel: string;
} {
  if (rank === 1) {
    return {
      badgeClass: "border-arena-gold/60 bg-arena-gold/20 text-arena-gold",
      rowClass: "border-arena-gold/35 bg-arena-gold/[0.06]",
      accentLabel: "Champion Leader",
    };
  }
  if (rank === 2) {
    return {
      badgeClass: "border-slate-300/40 bg-slate-200/10 text-slate-200",
      rowClass: "border-slate-300/20 bg-white/[0.03]",
      accentLabel: "Runner-Up",
    };
  }
  if (rank === 3) {
    return {
      badgeClass: "border-amber-500/40 bg-amber-500/15 text-amber-200",
      rowClass: "border-amber-500/20 bg-white/[0.02]",
      accentLabel: "Top 3",
    };
  }
  return {
    badgeClass: "border-white/15 bg-black/30 text-arena-muted",
    rowClass: "border-white/10 bg-black/25",
    accentLabel: `Rank #${rank}`,
  };
}

export default function AuctionAnalysisPanel({
  authToken,
  selectedRoom,
  selectedFranchiseCode,
  onSelectFranchiseCode,
  viewerIdentity,
  lastSequence = 0,
  realtimeSync,
  onReturnToAuctionRoom,
  initialState,
}: AuctionAnalysisPanelProps) {
  const [completeData, setCompleteData] = useState<AuctionCompleteAnalysisResponse | null>(
    initialState?.completeData ?? null,
  );
  const [detailData, setDetailData] = useState<FranchiseAnalysisDetailResponse | null>(
    initialState?.detailData ?? null,
  );
  const [loading, setLoading] = useState(initialState?.loading ?? false);
  const [error, setError] = useState<SquadApiError | null>(initialState?.error ?? null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [retryBanner, setRetryBanner] = useState<string | null>(null);

  const assignedFranchise = viewerIdentity?.franchise_code ?? null;
  const activeFranchiseCode =
    initialState?.selectedFranchiseCode ?? selectedFranchiseCode ?? assignedFranchise ?? "CSK";

  const [compareCode, setCompareCode] = useState(initialState?.compareFranchiseCode ?? "");

  const guardRef = useRef(createStaleRequestGuard());
  const injectedRef = useRef(Boolean(initialState));

  const loadAnalysis = useCallback(
    async (background = false) => {
      if (injectedRef.current) return;
      if (!selectedRoom?.id || !authToken.trim()) {
        setCompleteData(null);
        setDetailData(null);
        return;
      }
      const handle = guardRef.current.begin("complete_analysis");
      if (!background) setLoading(true);
      setError(null);
      try {
        const res = await fetchCompleteAuctionAnalysis({
          authToken,
          roomId: selectedRoom.id,
          signal: handle.signal,
        });
        if (!handle.isLatest()) return;
        setCompleteData(res);
      } catch (err) {
        if (err instanceof Error && err.name === "AbortError") return;
        if (!handle.isLatest()) return;
        setError(
          err instanceof SquadApiError
            ? err
            : new SquadApiError(0, "network", "Unable to load post-auction analysis."),
        );
      } finally {
        if (handle.isLatest()) setLoading(false);
      }
    },
    [selectedRoom?.id, authToken],
  );

  useEffect(() => {
    void loadAnalysis(false);
  }, [loadAnalysis]);

  const lastNonceRef = useRef<number>(0);
  useEffect(() => {
    const sig = realtimeSync?.lastSignal;
    if (!sig || sig.nonce === lastNonceRef.current) return;
    lastNonceRef.current = sig.nonce;
    if (sig.plan.scopes.has("auction_analysis") || sig.plan.requiresFullReconcile) {
      void loadAnalysis(true);
    }
  }, [realtimeSync?.lastSignal, loadAnalysis]);

  // Poll cleanly while an analysis run is still PENDING or PROCESSING and WS hasn't finished yet
  const runStatus = completeData?.run?.status ?? null;
  useEffect(() => {
    if (injectedRef.current) return;
    if (
      selectedRoom?.status === "COMPLETED" &&
      (!completeData || runStatus === "PENDING" || runStatus === "PROCESSING") &&
      authToken.trim()
    ) {
      const t = setTimeout(() => void loadAnalysis(true), 2000);
      return () => clearTimeout(t);
    }
  }, [selectedRoom?.status, completeData, runStatus, authToken, loadAnalysis]);

  const leaderboard = useMemo(() => completeData?.leaderboard ?? [], [completeData?.leaderboard]);

  const selectedEntry: AnalysisLeaderboardEntry | null = useMemo(() => {
    if (leaderboard.length === 0) return null;
    return (
      leaderboard.find((e) => e.franchise.code === activeFranchiseCode.toUpperCase()) ??
      leaderboard[0]
    );
  }, [leaderboard, activeFranchiseCode]);

  const effectiveCompareCode = useMemo(() => {
    if (compareCode && leaderboard.some((e) => e.franchise.code === compareCode)) {
      return compareCode;
    }
    const fallback = leaderboard.find(
      (e) => e.franchise.code !== (selectedEntry?.franchise.code ?? ""),
    );
    return fallback?.franchise.code ?? selectedEntry?.franchise.code ?? "";
  }, [compareCode, leaderboard, selectedEntry?.franchise.code]);

  const compareEntry: AnalysisLeaderboardEntry | null = useMemo(() => {
    if (leaderboard.length === 0 || !effectiveCompareCode) return null;
    return leaderboard.find((e) => e.franchise.code === effectiveCompareCode) ?? null;
  }, [leaderboard, effectiveCompareCode]);

  // Fetch personal/selected franchise detail endpoint when permitted (validates membership ACLs cleanly)
  useEffect(() => {
    if (injectedRef.current) return;
    if (
      !selectedRoom?.id ||
      !authToken.trim() ||
      selectedRoom.status !== "COMPLETED" ||
      !completeData?.analysis_available ||
      !selectedEntry
    ) {
      setDetailData(null);
      setDetailError(null);
      return;
    }
    const targetCode = selectedEntry.franchise.code;
    const handle = guardRef.current.begin(`detail:${targetCode}`);
    setDetailError(null);
    void fetchFranchiseAnalysisDetail({
      authToken,
      roomId: selectedRoom.id,
      franchiseCode: targetCode,
      signal: handle.signal,
    })
      .then((res) => {
        if (handle.isLatest()) {
          setDetailData(res);
          setDetailError(null);
        }
      })
      .catch((err) => {
        if (err instanceof Error && err.name === "AbortError") return;
        if (handle.isLatest()) {
          setDetailData(null);
          if (err instanceof SquadApiError && err.status === 403) {
            setDetailError(
              `Detailed private dossier for ${targetCode} is restricted to its owner or the room controller.`,
            );
          } else {
            setDetailError(err instanceof Error ? err.message : "Unable to load franchise detail.");
          }
        }
      });
  }, [
    selectedRoom?.id,
    selectedRoom?.status,
    authToken,
    completeData?.analysis_available,
    selectedEntry,
  ]);

  const handleOpenMyTeam = () => {
    const myCode = assignedFranchise ?? leaderboard[0]?.franchise.code ?? activeFranchiseCode;
    onSelectFranchiseCode?.(myCode);
  };

  const handleRetry = async (forceNewVersion = false) => {
    if (!selectedRoom?.id || !authToken.trim() || retrying) return;
    setRetrying(true);
    setRetryBanner(null);
    setError(null);
    try {
      const res = await retryAuctionAnalysis({
        authToken,
        roomId: selectedRoom.id,
        forceNewVersion,
      });
      setRetryBanner(res.message);
      await loadAnalysis(true);
    } catch (err) {
      setError(
        err instanceof SquadApiError
          ? err
          : new SquadApiError(500, "server", "Unable to trigger analysis retry."),
      );
    } finally {
      setRetrying(false);
    }
  };

  const run = completeData?.run ?? null;
  const isController = viewerIdentity?.member_role === "controller";
  const isPendingRun =
    selectedRoom?.status === "COMPLETED" &&
    (!completeData?.analysis_available || run?.status === "PENDING" || run?.status === "PROCESSING");

  return (
    <section
      id="auction-analysis"
      aria-label="AI Auction Performance Analysis & Leaderboard"
      className="mx-auto max-w-7xl px-4 py-10 sm:px-6"
    >
      {/* Header */}
      <div className="rounded-2xl border border-arena-gold/25 bg-arena-panel p-5">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <p className="text-xs font-bold uppercase tracking-[.28em] text-arena-gold">
              Post-Auction Evaluation · Deterministic Ranking &amp; AI Insights
            </p>
            <h2 className="mt-1.5 text-2xl font-black text-white">
              AI Auction Analysis &amp; Final Leaderboard
            </h2>
            <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px] text-arena-muted">
              <span className="rounded-full border border-white/15 bg-black/30 px-2.5 py-0.5 text-white">
                Room: {selectedRoom ? `${selectedRoom.room_code} (${selectedRoom.status})` : "None selected"}
              </span>
              {completeData && (
                <span className="rounded-full border border-arena-gold/30 bg-arena-gold/10 px-2.5 py-0.5 font-semibold text-arena-gold">
                  {completeData.mode_display_name} · {completeData.rule_profile_name} v
                  {completeData.rule_profile_version}
                </span>
              )}
              {run && (
                <span className="rounded-full border border-white/15 bg-black/30 px-2.5 py-0.5 text-white">
                  Analysis v{run.analysis_version} · {run.scoring_profile_name} (v{run.scoring_profile_version})
                </span>
              )}
              <span className="rounded-full border border-white/15 bg-black/30 px-2.5 py-0.5">
                Sync Seq #{lastSequence}
              </span>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {assignedFranchise && (
              <button
                type="button"
                onClick={handleOpenMyTeam}
                className="inline-flex min-h-[38px] items-center gap-1.5 rounded-lg border border-sky-400/40 bg-sky-500/15 px-3.5 py-2 text-xs font-bold text-sky-200 hover:bg-sky-500/25 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
              >
                <UserCheck className="h-3.5 w-3.5" />
                My Team Analysis ({assignedFranchise})
              </button>
            )}
            <button
              type="button"
              onClick={() => void loadAnalysis(false)}
              disabled={loading || !selectedRoom || !authToken.trim()}
              className="inline-flex min-h-[38px] items-center gap-1.5 rounded-lg border border-white/15 bg-white/5 px-3 py-2 text-xs font-semibold text-white hover:bg-white/10 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
              Refresh Analysis
            </button>
            {isController &&
              selectedRoom?.status === "COMPLETED" &&
              (run?.status === "FAILED" ||
                (run?.ai_overall_status && run.ai_overall_status !== "COMPLETED")) && (
                <button
                  type="button"
                  onClick={() => void handleRetry(run?.status === "COMPLETED")}
                  disabled={retrying}
                  className="inline-flex min-h-[38px] items-center gap-1.5 rounded-lg border border-arena-gold/40 bg-arena-gold/15 px-3 py-2 text-xs font-bold text-arena-gold hover:bg-arena-gold/25 disabled:opacity-50"
                >
                  <Sparkles className="h-3.5 w-3.5" />
                  {retrying ? "Queueing..." : "Retry AI Analysis"}
                </button>
              )}
            {onReturnToAuctionRoom && (
              <button
                type="button"
                onClick={onReturnToAuctionRoom}
                className="inline-flex min-h-[38px] items-center gap-1.5 rounded-lg bg-arena-gold px-3.5 py-2 text-xs font-bold text-black hover:brightness-110"
              >
                Live Auction Room
              </button>
            )}
          </div>
        </div>
      </div>

      {retryBanner && (
        <div
          role="status"
          className="mt-4 rounded-xl border border-emerald-400/35 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-200"
        >
          {retryBanner}
        </div>
      )}

      {error && (
        <div
          role="alert"
          className="mt-4 flex items-center gap-2 rounded-xl border border-red-400/35 bg-red-500/10 px-4 py-3 text-xs text-red-200"
        >
          <AlertCircle className="h-4 w-4 shrink-0" />
          <span>{error.detail}</span>
        </div>
      )}

      {!selectedRoom || !authToken.trim() ? (
        <div className="mt-6 rounded-2xl border border-white/10 bg-arena-panel p-8 text-center">
          <Trophy className="mx-auto h-8 w-8 text-arena-gold" />
          <h3 className="mt-3 text-lg font-bold text-white">Sign In &amp; Select a Simulation Room</h3>
          <p className="mt-1.5 text-xs text-arena-muted">
            Paste your verified Supabase JWT in the Live Auction Room and select a completed room to view rankings and AI insights.
          </p>
        </div>
      ) : selectedRoom.status !== "COMPLETED" ? (
        <div className="mt-6 rounded-2xl border border-white/10 bg-arena-panel p-8 text-center">
          <Award className="mx-auto h-8 w-8 text-arena-gold" />
          <h3 className="mt-3 text-lg font-bold text-white">
            Auction Still {selectedRoom.status}
          </h3>
          <p className="mt-1.5 text-xs text-arena-muted">
            {completeData?.notice ??
              `Final team scoring and AI performance insights unlock automatically once the auction completes. (${selectedRoom.status} auctions are not evaluated.)`}
          </p>
        </div>
      ) : isPendingRun ? (
        <div
          aria-busy="true"
          className="mt-6 rounded-2xl border border-amber-400/30 bg-amber-500/10 p-8 text-center"
        >
          <Loader2 className="mx-auto h-8 w-8 animate-spin text-arena-gold" />
          <h3 className="mt-3 text-lg font-bold text-white">
            Analyzing Completed Auction Squads...
          </h3>
          <p className="mt-1.5 text-xs text-amber-200/90">
            {completeData?.notice ??
              "Calculating deterministic 100-point squad scores, reconciling purse ledgers, and generating franchise insights."}
          </p>
        </div>
      ) : run?.status === "FAILED" && leaderboard.length === 0 ? (
        <div
          role="alert"
          className="mt-6 rounded-2xl border border-red-400/35 bg-red-500/10 p-6 text-xs text-red-200"
        >
          <p className="font-bold">Analysis Run Failed</p>
          <p className="mt-1">{run.failure_reason ?? "Unable to compute auction evaluation."}</p>
        </div>
      ) : (
        <div className="mt-6 space-y-6">
          {/* Status Banner if AI Unavailable / Partial */}
          {run && run.ai_overall_status !== "COMPLETED" && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-400/30 bg-amber-500/10 px-4 py-3 text-xs text-amber-100">
              <div className="flex items-center gap-2">
                <ShieldAlert className="h-4 w-4 shrink-0 text-amber-300" />
                <span>
                  {run.ai_overall_status === "PENDING"
                    ? "Deterministic leaderboard is live. AI narrative explanations are pending."
                    : "Deterministic scores and official leaderboard are live. Narrative AI insights are currently unavailable."}
                </span>
              </div>
              <span className="rounded-full border border-amber-300/30 px-2.5 py-0.5 text-[10px] font-bold uppercase">
                AI Status: {run.ai_overall_status}
              </span>
            </div>
          )}

          {/* A. Final Leaderboard */}
          <div className="rounded-2xl border border-white/10 bg-arena-panel p-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="flex items-center gap-2 text-base font-black text-white">
                  <Trophy className="h-4 w-4 text-arena-gold" />
                  Final Team Leaderboard
                </h3>
                <p className="mt-0.5 text-[11px] text-arena-muted">
                  Authoritative 100-point deterministic evaluation ({run?.scoring_profile_name ?? "default_balanced_ipl_v2"} v
                  {run?.scoring_profile_version ?? 2}) · Tie policy: score → rule compliance → core balance → remaining purse → shared rank.
                </p>
                <p className="mt-1 text-[11px] text-arena-muted/90">
                  {run && run.scoring_profile_version >= 2
                    ? "V2 Methodology: Missing stats use a calibrated 0.55 neutral prior (never treated as zero), unverified roles receive conservative 0.30 pro-rated allocation capped below verified specialists, and evidence confidence is disclosed independently of score."
                    : "V1 Methodology: Legacy balanced profile with 0.70 neutral baseline for missing stats; historical rankings preserved unmodified."}
                </p>
              </div>
              <span className="text-[11px] text-arena-muted">
                {leaderboard.length} Participating Franchises
              </span>
            </div>

            <div className="mt-4 space-y-2.5">
              {leaderboard.map((entry) => {
                const meta = getRankVisualMeta(entry.final_rank);
                const aiBadge = describeAiStatusBadge(entry.ai_status);
                const covMeta = resolveCoverageSummaryMeta(entry.data_coverage);
                const confBadge = describeConfidenceTierBadge(covMeta.tier);
                const isSelected = selectedEntry?.franchise.code === entry.franchise.code;
                const isMine = assignedFranchise === entry.franchise.code;
                return (
                  <button
                    key={entry.franchise.code}
                    type="button"
                    onClick={() => onSelectFranchiseCode?.(entry.franchise.code)}
                    className={`w-full rounded-xl border p-3.5 text-left transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold ${
                      isSelected ? "ring-1 ring-arena-gold " : ""
                    }${meta.rowClass}`}
                  >
                    <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                      <div className="flex items-center gap-3">
                        <span
                          className={`inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border text-sm font-black ${meta.badgeClass}`}
                        >
                          {entry.final_rank === 1 ? <Crown className="h-4 w-4" /> : `#${entry.final_rank}`}
                        </span>
                        <div>
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm font-black text-white">
                              #{entry.final_rank} {entry.franchise.code} — {entry.franchise.name}
                            </span>
                            {entry.is_tied && (
                              <span className="rounded-full border border-sky-400/35 bg-sky-500/10 px-2 py-0.5 text-[10px] font-bold text-sky-200">
                                Tied
                              </span>
                            )}
                            {isMine && (
                              <span className="rounded-full border border-arena-gold/40 bg-arena-gold/15 px-2 py-0.5 text-[10px] font-bold text-arena-gold">
                                My Team
                              </span>
                            )}
                            {!entry.rule_compliant && (
                              <span className="rounded-full border border-red-400/35 bg-red-500/10 px-2 py-0.5 text-[10px] font-bold text-red-200">
                                Incomplete / Non-compliant
                              </span>
                            )}
                          </div>
                          <p className="mt-1 text-[11px] text-arena-muted">
                            Squad {entry.squad_size} ({entry.retained_count} Ret ·{" "}
                            {entry.auction_purchased_count} Auc · {entry.rtm_purchased_count} RTM) · Spent{" "}
                            {formatInrCroresSymbol(entry.total_spent_inr)} · Remaining{" "}
                            {formatInrCroresSymbol(entry.remaining_purse_inr)}
                          </p>
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-2 sm:justify-end">
                        <span className={`rounded-full border px-2.5 py-0.5 text-[10px] font-semibold ${aiBadge.toneClass}`}>
                          {aiBadge.label}
                        </span>
                        <span className={`rounded-full border px-2.5 py-0.5 text-[10px] font-semibold ${confBadge.toneClass}`}>
                          {confBadge.label}
                        </span>
                        <span className="rounded-full border border-white/15 bg-black/30 px-2.5 py-0.5 text-[10px] text-arena-muted">
                          Data Cov: {formatScore(covMeta.overallPct)}% · Role {formatScore(entry.data_coverage.role_coverage_pct)}% · Stats {formatScore(entry.data_coverage.stats_coverage_pct)}% · Nat {formatScore(entry.data_coverage.nationality_coverage_pct)}%
                        </span>
                        <div className="rounded-xl border border-arena-gold/40 bg-black/40 px-3 py-1.5 text-right">
                          <div className="text-base font-black text-arena-gold">
                            {formatScore(entry.deterministic_score)}
                            <span className="text-[11px] font-semibold text-arena-muted"> / 100</span>
                          </div>
                        </div>
                      </div>
                    </div>
                  </button>
                );
              })}
            </div>
          </div>

          {/* B & C. Selected Team Scorecard & Detailed AI Analysis */}
          {selectedEntry && (
            <div className="grid gap-6 lg:grid-cols-2">
              <div className="rounded-2xl border border-white/10 bg-arena-panel p-5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <p className="text-[11px] font-bold uppercase tracking-wider text-arena-gold">
                      8-Category Evaluation Breakdown
                    </p>
                    <h3 className="mt-1 text-lg font-black text-white">
                      {selectedEntry.franchise.code} — {formatScore(selectedEntry.deterministic_score)} / 100
                    </h3>
                  </div>
                  <span className="rounded-full border border-arena-gold/35 bg-arena-gold/10 px-3 py-1 text-xs font-bold text-arena-gold">
                    Rank #{selectedEntry.final_rank}
                    {selectedEntry.is_tied ? " (Tied)" : ""}
                  </span>
                </div>

                <div className="mt-4 space-y-3">
                  {CATEGORY_ORDER.map((catKey) => {
                    const cat = selectedEntry.category_scores[catKey];
                    if (!cat) return null;
                    const pct = cat.max_weight > 0 ? Math.min(100, (Number(cat.score) / cat.max_weight) * 100) : 0;
                    return (
                      <div key={catKey} className="rounded-xl border border-white/10 bg-black/25 p-3">
                        <div className="flex items-center justify-between gap-2 text-xs">
                          <span className="font-bold text-white">{cat.label}</span>
                          <span className="font-black text-arena-gold">
                            {formatScore(cat.score)} / {cat.max_weight}
                          </span>
                        </div>
                        <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-white/10">
                          <div
                            className="h-full rounded-full bg-arena-gold"
                            style={{ width: `${pct.toFixed(1)}%` }}
                          />
                        </div>
                        <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px] text-arena-muted">
                          <span>{cat.notes[0] ?? ""}</span>
                          <span className="rounded border border-white/15 px-1.5 py-0.5 text-[10px]">
                            Confidence: {cat.confidence}
                          </span>
                        </div>
                      </div>
                    );
                  })}
                </div>

                {/* Data Coverage & Limitations */}
                {(() => {
                  const selectedCovMeta = resolveCoverageSummaryMeta(selectedEntry.data_coverage);
                  const selectedConfBadge = describeConfidenceTierBadge(selectedCovMeta.tier);
                  return (
                    <div className="mt-4 rounded-xl border border-white/10 bg-black/30 p-4 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2 font-bold text-arena-gold">
                          <Info className="h-4 w-4" />
                          Data Coverage &amp; Limitations
                        </div>
                        <span className={`rounded-full border px-2.5 py-0.5 text-[10px] font-semibold ${selectedConfBadge.toneClass}`}>
                          {selectedConfBadge.label}
                        </span>
                      </div>
                      {!selectedCovMeta.evidenceSufficient && (
                        <div className="mt-2.5 rounded-lg border border-amber-400/30 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-100">
                          Incomplete or sparse squad evidence ({formatScore(selectedCovMeta.overallPct)}% overall coverage). Missing historical attributes are disclosed explicitly rather than treated as verified performance.
                        </div>
                      )}
                      <div className="mt-2.5 grid grid-cols-2 gap-2 text-[11px] sm:grid-cols-4">
                        <div>
                          <span className="text-arena-muted">Overall Cov</span>
                          <div className="font-bold text-white">
                            {formatScore(selectedCovMeta.overallPct)}%
                          </div>
                        </div>
                        <div>
                          <span className="text-arena-muted">Verified Roles</span>
                          <div className="font-bold text-white">
                            {formatScore(selectedEntry.data_coverage.role_coverage_pct)}%
                          </div>
                        </div>
                        <div>
                          <span className="text-arena-muted">Nationalities</span>
                          <div className="font-bold text-white">
                            {formatScore(selectedEntry.data_coverage.nationality_coverage_pct)}%
                          </div>
                        </div>
                        <div>
                          <span className="text-arena-muted">Season Stats</span>
                          <div className="font-bold text-white">
                            {formatScore(selectedEntry.data_coverage.stats_coverage_pct)}%
                          </div>
                        </div>
                      </div>
                      {selectedEntry.data_coverage.limitations.length > 0 && (
                        <ul className="mt-2.5 list-disc space-y-1 pl-4 text-[11px] text-arena-muted">
                          {selectedEntry.data_coverage.limitations.map((lim, idx) => (
                            <li key={idx}>{lim}</li>
                          ))}
                        </ul>
                      )}
                    </div>
                  );
                })()}
              </div>

              {/* Detailed AI Narrative & Dossier */}
              <div className="rounded-2xl border border-white/10 bg-arena-panel p-5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <p className="text-[11px] font-bold uppercase tracking-wider text-arena-gold">
                      Team Strategy &amp; Performance Dossier
                    </p>
                    <h3 className="mt-1 text-lg font-black text-white">
                      {selectedEntry.franchise.name}
                    </h3>
                  </div>
                  <span
                    className={`rounded-full border px-2.5 py-0.5 text-[10px] font-bold ${
                      describeAiStatusBadge(selectedEntry.ai_status).toneClass
                    }`}
                  >
                    {describeAiStatusBadge(selectedEntry.ai_status).label}
                  </span>
                </div>

                {detailError && (
                  <div className="mt-3 rounded-xl border border-amber-400/30 bg-amber-500/10 px-3.5 py-2 text-xs text-amber-200">
                    {detailError}
                  </div>
                )}

                {selectedEntry.ai_status === "COMPLETED" && selectedEntry.ai_analysis ? (
                  <div className="mt-4 space-y-3 text-xs">
                    <div className="rounded-xl border border-emerald-400/25 bg-emerald-500/[0.06] p-3.5">
                      <p className="flex items-center gap-1.5 font-bold text-emerald-200">
                        <CheckCircle2 className="h-4 w-4" /> Overall Assessment
                      </p>
                      <p className="mt-1 leading-relaxed text-white/90">
                        {selectedEntry.ai_analysis.overall_assessment}
                      </p>
                    </div>

                    <div className="grid gap-3 sm:grid-cols-2">
                      <div className="rounded-xl border border-emerald-400/20 bg-black/25 p-3">
                        <p className="font-bold text-emerald-300">Key Strengths</p>
                        <ul className="mt-1.5 list-disc space-y-1 pl-4 text-arena-muted">
                          {selectedEntry.ai_analysis.key_strengths.map((s, i) => (
                            <li key={i}>{s}</li>
                          ))}
                        </ul>
                      </div>
                      <div className="rounded-xl border border-orange-400/20 bg-black/25 p-3">
                        <p className="font-bold text-orange-300">Key Weaknesses</p>
                        <ul className="mt-1.5 list-disc space-y-1 pl-4 text-arena-muted">
                          {selectedEntry.ai_analysis.key_weaknesses.map((w, i) => (
                            <li key={i}>{w}</li>
                          ))}
                        </ul>
                      </div>
                    </div>

                    <div className="space-y-2 rounded-xl border border-white/10 bg-black/25 p-3.5 text-arena-muted">
                      <p>
                        <strong className="text-white">Ranking Explanation:</strong>{" "}
                        {selectedEntry.ai_analysis.ranking_explanation}
                      </p>
                      <p>
                        <strong className="text-white">Batting Assessment:</strong>{" "}
                        {selectedEntry.ai_analysis.batting_assessment}
                      </p>
                      <p>
                        <strong className="text-white">Bowling Assessment:</strong>{" "}
                        {selectedEntry.ai_analysis.bowling_assessment}
                      </p>
                      <p>
                        <strong className="text-white">Squad Balance:</strong>{" "}
                        {selectedEntry.ai_analysis.squad_balance_assessment}
                      </p>
                      <p>
                        <strong className="text-white">Auction Strategy &amp; Purse:</strong>{" "}
                        {selectedEntry.ai_analysis.auction_strategy_assessment}{" "}
                        {selectedEntry.ai_analysis.purse_utilization_assessment}
                      </p>
                    </div>

                    <div className="rounded-xl border border-arena-gold/25 bg-arena-gold/[0.06] p-3">
                      <p className="font-bold text-arena-gold">Improvement Recommendations</p>
                      <ul className="mt-1.5 list-disc space-y-1 pl-4 text-white/90">
                        {selectedEntry.ai_analysis.improvement_recommendations.map((rec, i) => (
                          <li key={i}>{rec}</li>
                        ))}
                      </ul>
                    </div>
                  </div>
                ) : (
                  <div className="mt-4 rounded-xl border border-white/10 bg-black/30 p-4 text-xs">
                    <p className="font-bold text-white">
                      {selectedEntry.ai_status === "PENDING"
                        ? "AI Explanation Pending"
                        : "AI Narrative Analysis Unavailable"}
                    </p>
                    <p className="mt-1.5 leading-relaxed text-arena-muted">
                      {selectedEntry.ai_status === "PENDING"
                        ? "Your authoritative deterministic score and rank are already finalized. Narrative insights are being generated cleanly in the background."
                        : "Authoritative deterministic scores, category breakdowns, purse metrics, and final rankings remain 100% available without AI generation."}
                    </p>
                  </div>
                )}

                {detailData && detailData.squad_players_summary.length > 0 && (
                  <div className="mt-4 border-t border-white/10 pt-3">
                    <p className="text-[11px] font-bold uppercase text-arena-muted">
                      Evaluated Squad Snapshot ({detailData.squad_players_summary.length} Players)
                    </p>
                    <div className="mt-2 max-h-36 space-y-1 overflow-y-auto text-[11px]">
                      {detailData.squad_players_summary.map((sp) => (
                        <div
                          key={sp.player_id}
                          className="flex items-center justify-between rounded bg-black/25 px-2.5 py-1"
                        >
                          <span className="text-white">
                            {sp.full_name}{" "}
                            <span className="text-arena-muted">
                              ({sp.role ?? "unknown"} · {sp.acquisition_type})
                            </span>
                          </span>
                          <span className="font-bold text-arena-gold">
                            {formatInrCroresSymbol(sp.acquisition_price_inr)}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            </div>
          )}

          {/* E. Franchise Comparison */}
          {leaderboard.length >= 2 && selectedEntry && compareEntry && (
            <div className="rounded-2xl border border-white/10 bg-arena-panel p-5">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h3 className="flex items-center gap-2 text-sm font-bold uppercase tracking-wider text-arena-gold">
                    <ArrowLeftRight className="h-4 w-4" />
                    Head-to-Head Category Comparison
                  </h3>
                  <p className="mt-0.5 text-xs text-arena-muted">
                    Compare any two franchises using consistent 100-point deterministic metrics.
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <select
                    aria-label="Primary Franchise Compare"
                    value={selectedEntry.franchise.code}
                    onChange={(e) => onSelectFranchiseCode?.(e.target.value)}
                    className="rounded-lg border border-white/15 bg-black/40 px-3 py-1.5 font-bold text-white"
                  >
                    {leaderboard.map((e) => (
                      <option key={e.franchise.code} value={e.franchise.code}>
                        #{e.final_rank} {e.franchise.code} ({formatScore(e.deterministic_score)})
                      </option>
                    ))}
                  </select>
                  <span className="text-arena-muted">vs</span>
                  <select
                    aria-label="Secondary Franchise Compare"
                    value={compareEntry.franchise.code}
                    onChange={(e) => setCompareCode(e.target.value)}
                    className="rounded-lg border border-white/15 bg-black/40 px-3 py-1.5 font-bold text-white"
                  >
                    {leaderboard.map((e) => (
                      <option key={e.franchise.code} value={e.franchise.code}>
                        #{e.final_rank} {e.franchise.code} ({formatScore(e.deterministic_score)})
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div className="mt-4 overflow-x-auto">
                <table className="w-full border-collapse text-left text-xs">
                  <thead>
                    <tr className="border-b border-white/10 text-[11px] uppercase tracking-wider text-arena-muted">
                      <th className="py-2 pr-4">Category (Weight)</th>
                      <th className="py-2 pr-4 text-right text-arena-gold">
                        {selectedEntry.franchise.code} (#{selectedEntry.final_rank})
                      </th>
                      <th className="py-2 text-right text-sky-300">
                        {compareEntry.franchise.code} (#{compareEntry.final_rank})
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-white/10">
                    {CATEGORY_ORDER.map((catKey) => {
                      const a = selectedEntry.category_scores[catKey];
                      const b = compareEntry.category_scores[catKey];
                      if (!a || !b) return null;
                      return (
                        <tr key={catKey}>
                          <td className="py-2 pr-4 text-white">
                            {a.label}{" "}
                            <span className="text-arena-muted">({a.max_weight})</span>
                          </td>
                          <td className="py-2 pr-4 text-right font-bold text-arena-gold">
                            {formatScore(a.score)}
                          </td>
                          <td className="py-2 text-right font-bold text-sky-300">
                            {formatScore(b.score)}
                          </td>
                        </tr>
                      );
                    })}
                    <tr className="bg-white/[0.03] font-black">
                      <td className="py-2.5 pr-4 text-white">Total Deterministic Score (100)</td>
                      <td className="py-2.5 pr-4 text-right text-arena-gold">
                        {formatScore(selectedEntry.deterministic_score)}
                      </td>
                      <td className="py-2.5 text-right text-sky-300">
                        {formatScore(compareEntry.deterministic_score)}
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
