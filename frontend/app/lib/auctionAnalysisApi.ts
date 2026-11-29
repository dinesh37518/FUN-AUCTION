import {
  ApiFranchiseSummary,
  DEFAULT_API_BASE,
  SquadApiError,
  classifyApiError,
} from "./squadReportsApi";

export interface CategoryScoreBreakdown {
  key: string;
  label: string;
  score: string | number;
  max_weight: number;
  coverage_ratio: string | number;
  confidence: "HIGH" | "MODERATE" | "LIMITED" | string;
  notes: string[];
}

export interface DataCoverageSummary {
  total_players: number;
  verified_roles_count: number;
  verified_nationalities_count: number;
  players_with_season_stats_count: number;
  role_coverage_pct: string | number;
  nationality_coverage_pct: string | number;
  stats_coverage_pct: string | number;
  limitations: string[];
}

export interface GeminiFranchiseAnalysis {
  overall_assessment: string;
  key_strengths: string[];
  key_weaknesses: string[];
  batting_assessment: string;
  bowling_assessment: string;
  squad_balance_assessment: string;
  auction_strategy_assessment: string;
  purse_utilization_assessment: string;
  improvement_recommendations: string[];
  ranking_explanation: string;
}

export interface AnalysisLeaderboardEntry {
  final_rank: number;
  is_tied: boolean;
  franchise: ApiFranchiseSummary;
  deterministic_score: string | number;
  rule_compliant: boolean;
  squad_size: number;
  overseas_count: number;
  retained_count: number;
  auction_purchased_count: number;
  rtm_purchased_count: number;
  remaining_purse_inr: number;
  total_spent_inr: number;
  category_scores: Record<string, CategoryScoreBreakdown>;
  data_coverage: DataCoverageSummary;
  ai_status: "PENDING" | "COMPLETED" | "UNAVAILABLE" | "FAILED" | string;
  ai_model: string | null;
  ai_error: string | null;
  ai_analysis: GeminiFranchiseAnalysis | null;
}

export interface AuctionAnalysisRunSummary {
  id: string;
  room_id: string;
  room_code: string;
  room_status: string;
  scoring_profile_version: number;
  scoring_profile_name: string;
  scoring_weights: Record<string, number>;
  analysis_version: number;
  status: "PENDING" | "PROCESSING" | "COMPLETED" | "FAILED" | string;
  ai_overall_status: "PENDING" | "COMPLETED" | "PARTIAL" | "UNAVAILABLE" | "FAILED" | string;
  tie_breaker_policy: string;
  triggered_at: string;
  started_at: string | null;
  completed_at: string | null;
  failure_reason: string | null;
}

export interface AuctionCompleteAnalysisResponse {
  analysis_available: boolean;
  mode_code: string;
  mode_display_name: string;
  rule_profile_name: string;
  rule_profile_version: number;
  run: AuctionAnalysisRunSummary | null;
  leaderboard: AnalysisLeaderboardEntry[];
  analyses: AnalysisLeaderboardEntry[];
  notice: string | null;
}

export interface AuctionAnalysisLeaderboardResponse {
  analysis_available: boolean;
  run: AuctionAnalysisRunSummary | null;
  leaderboard: AnalysisLeaderboardEntry[];
  notice: string | null;
}

export interface FranchiseAnalysisDetailResponse {
  run: AuctionAnalysisRunSummary;
  analysis: AnalysisLeaderboardEntry;
  total_franchises: number;
  squad_players_summary: Array<{
    player_id: string;
    full_name: string;
    role: string | null;
    acquisition_type: string;
    acquisition_price_inr: number;
    is_overseas: boolean;
    has_verified_season_stats: boolean;
  }>;
}

export interface AuctionAnalysisRetryResponse {
  room_id: string;
  analysis_run: AuctionAnalysisRunSummary;
  message: string;
}

async function analysisRequest<T>(
  url: string,
  {
    authToken,
    method = "GET",
    signal,
    fetchImpl = fetch,
  }: {
    authToken: string;
    method?: "GET" | "POST";
    signal?: AbortSignal;
    fetchImpl?: typeof fetch;
  },
): Promise<T> {
  const headers: Record<string, string> = {};
  if (authToken.trim()) {
    headers.Authorization = `Bearer ${authToken.trim()}`;
  }
  let res: Response;
  try {
    res = await fetchImpl(url, { method, headers, signal });
  } catch (err) {
    if (err instanceof Error && err.name === "AbortError") {
      throw err;
    }
    throw new SquadApiError(0, "network", "Unable to reach the IPL Auction Arena API server.");
  }
  let body: Record<string, unknown> | null = null;
  try {
    body = (await res.json()) as Record<string, unknown>;
  } catch {
    body = null;
  }
  if (!res.ok) {
    const detail = typeof body?.detail === "string" ? body.detail : undefined;
    throw classifyApiError(res.status, detail);
  }
  return body as T;
}

export function fetchAuctionAnalysisLeaderboard({
  apiBase = DEFAULT_API_BASE,
  authToken,
  roomId,
  signal,
  fetchImpl,
}: {
  apiBase?: string;
  authToken: string;
  roomId: string;
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
}): Promise<AuctionAnalysisLeaderboardResponse> {
  return analysisRequest(
    `${apiBase}/api/v1/simulation-rooms/${encodeURIComponent(roomId)}/analysis/leaderboard`,
    { authToken, signal, fetchImpl },
  );
}

export function fetchCompleteAuctionAnalysis({
  apiBase = DEFAULT_API_BASE,
  authToken,
  roomId,
  signal,
  fetchImpl,
}: {
  apiBase?: string;
  authToken: string;
  roomId: string;
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
}): Promise<AuctionCompleteAnalysisResponse> {
  return analysisRequest(
    `${apiBase}/api/v1/simulation-rooms/${encodeURIComponent(roomId)}/analysis`,
    { authToken, signal, fetchImpl },
  );
}

export function fetchFranchiseAnalysisDetail({
  apiBase = DEFAULT_API_BASE,
  authToken,
  roomId,
  franchiseCode,
  signal,
  fetchImpl,
}: {
  apiBase?: string;
  authToken: string;
  roomId: string;
  franchiseCode: string;
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
}): Promise<FranchiseAnalysisDetailResponse> {
  return analysisRequest(
    `${apiBase}/api/v1/simulation-rooms/${encodeURIComponent(roomId)}/analysis/franchises/${encodeURIComponent(franchiseCode.toUpperCase())}`,
    { authToken, signal, fetchImpl },
  );
}

export function retryAuctionAnalysis({
  apiBase = DEFAULT_API_BASE,
  authToken,
  roomId,
  forceNewVersion = false,
  fetchImpl,
}: {
  apiBase?: string;
  authToken: string;
  roomId: string;
  forceNewVersion?: boolean;
  fetchImpl?: typeof fetch;
}): Promise<AuctionAnalysisRetryResponse> {
  const qs = forceNewVersion ? "?force_new_version=true" : "";
  return analysisRequest(
    `${apiBase}/api/v1/simulation-rooms/${encodeURIComponent(roomId)}/analysis/retry${qs}`,
    { authToken, method: "POST", fetchImpl },
  );
}

export const CATEGORY_ORDER = [
  "squad_composition",
  "batting_strength",
  "bowling_strength",
  "all_rounder_balance",
  "wicketkeeper_coverage",
  "overseas_balance",
  "squad_depth",
  "purse_utilization",
] as const;

export function describeAiStatusBadge(aiStatus: string): {
  label: string;
  toneClass: string;
} {
  const norm = String(aiStatus || "").toUpperCase();
  if (norm === "COMPLETED") {
    return {
      label: "AI Analysis Completed",
      toneClass: "border-emerald-400/35 bg-emerald-500/10 text-emerald-200",
    };
  }
  if (norm === "PENDING") {
    return {
      label: "Deterministic Ready · AI Pending",
      toneClass: "border-amber-400/35 bg-amber-500/10 text-amber-200",
    };
  }
  return {
    label: "Deterministic Ready · AI Unavailable",
    toneClass: "border-white/20 bg-white/5 text-arena-muted",
  };
}
