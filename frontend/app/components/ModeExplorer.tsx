"use client";

import { useCallback, useEffect, useState } from "react";

type ModeCode = "vintage" | "fiery";

interface FranchiseSummary {
  id: string;
  code: string;
  name: string;
  short_name: string;
  is_custom: boolean;
  status: string;
}

interface ModeFranchiseEntry {
  id: string;
  display_order: number;
  is_active: boolean;
  franchise: FranchiseSummary;
}

interface YearCompleteness {
  year: number;
  edition_code: string;
  season_status: string;
  data_status: string;
  auction_entries_count: number;
  match_players_count: number;
}

interface ModeDetail {
  id: string;
  code: string;
  display_name: string;
  description: string | null;
  pool_start_year: number;
  pool_end_year: number;
  includes_provisional_2027: boolean;
  status: string;
  franchise_count: number;
  franchises: ModeFranchiseEntry[];
  year_completeness: YearCompleteness[];
  total_auction_entries: number;
  verified_entries: number;
  partially_verified_entries: number;
  unverified_entries: number;
}

interface PlayerSummary {
  id: string;
  full_name: string;
  display_name: string;
  nationality_code: string | null;
}

interface ModePlayerPoolItem {
  entry_id: string;
  auction_year: number;
  event_name: string;
  player: PlayerSummary;
  role: string | null;
  auction_status: string;
  base_price_inr: number | null;
  final_price_inr: number | null;
  transaction_type: string;
  original_currency: string | null;
  original_price_unit: string | null;
  original_base_price: string | number | null;
  original_final_price: string | number | null;
  historical_winning_franchise: FranchiseSummary | null;
  source_status: string;
  source_name: string | null;
}

interface ModeFiltersResponse {
  available_auction_years: number[];
  auction_statuses: string[];
  roles: string[];
  historical_winning_franchises: FranchiseSummary[];
  missing_years: number[];
  has_provisional_2027: boolean;
}

interface PaginatedPlayers {
  items: ModePlayerPoolItem[];
  total: number;
  limit: number;
  offset: number;
}

interface DataSourceSummary {
  id: string;
  source_name: string;
  source_url: string | null;
  publisher: string | null;
  license_information: string | null;
  reliability_status: string;
}

interface YearAuctionCompletenessItem {
  year: number;
  edition_code: string;
  mode_code: string;
  season_status: string;
  registered_players: number;
  sold_count: number;
  unsold_count: number;
  withdrawn_count: number;
  verified_count: number;
  partially_verified_count: number;
  missing_data_status: string;
  sources: DataSourceSummary[];
}

interface AuctionCompletenessReport {
  total_years: number;
  total_registered_players: number;
  total_sold: number;
  total_unsold: number;
  total_withdrawn: number;
  total_verified: number;
  total_partially_verified: number;
  years_missing_full_unsold_pool: number[];
  all_sources: DataSourceSummary[];
  years: YearAuctionCompletenessItem[];
}

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const PAGE_SIZE = 12;

function formatAuctionPrice(
  inrAmount: number | null,
  originalCurrency: string | null,
  originalUnit: string | null,
  originalValue: string | number | null
): string {
  if (inrAmount !== null) {
    if (inrAmount >= 10_000_000) {
      return `INR ${(inrAmount / 10_000_000).toFixed(2)} Cr`;
    }
    if (inrAmount >= 100_000) {
      return `INR ${(inrAmount / 100_000).toFixed(1)} L`;
    }
    return `INR ${inrAmount.toLocaleString("en-IN")}`;
  }
  if (originalCurrency === "USD" && originalValue !== null && originalValue !== undefined) {
    const num = Number(originalValue);
    if (!Number.isNaN(num)) {
      if (originalUnit === "USD_THOUSANDS") {
        return `$${(num * 1000).toLocaleString("en-US")} USD`;
      }
      return `$${num.toLocaleString("en-US")} USD`;
    }
  }
  return "Not recorded";
}

function verificationBadgeClasses(status: string): string {
  switch (status) {
    case "VERIFIED":
      return "border-emerald-500/40 bg-emerald-500/10 text-emerald-300";
    case "PARTIALLY_VERIFIED":
      return "border-amber-400/40 bg-amber-400/10 text-amber-200";
    case "UNVERIFIED":
      return "border-orange-400/40 bg-orange-400/10 text-orange-200";
    default:
      return "border-white/15 bg-white/5 text-arena-muted";
  }
}

export default function ModeExplorer() {
  const [selectedMode, setSelectedMode] = useState<ModeCode>("vintage");
  const [modeDetail, setModeDetail] = useState<ModeDetail | null>(null);
  const [filtersMeta, setFiltersMeta] = useState<ModeFiltersResponse | null>(null);
  const [playersPage, setPlayersPage] = useState<PaginatedPlayers | null>(null);
  const [completenessReport, setCompletenessReport] = useState<AuctionCompletenessReport | null>(
    null
  );
  const [showCompleteness, setShowCompleteness] = useState(false);

  const [search, setSearch] = useState("");
  const [auctionYear, setAuctionYear] = useState("");
  const [auctionStatus, setAuctionStatus] = useState("");
  const [franchiseCode, setFranchiseCode] = useState("");
  const [offset, setOffset] = useState(0);

  const [loadingMode, setLoadingMode] = useState(true);
  const [loadingPlayers, setLoadingPlayers] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadModeContext = useCallback(async (mode: ModeCode) => {
    setLoadingMode(true);
    setErrorMsg(null);
    try {
      const [detailRes, filtersRes] = await Promise.all([
        fetch(`${API_BASE}/api/v1/modes/${mode}`),
        fetch(`${API_BASE}/api/v1/modes/${mode}/players/filters`),
      ]);
      if (!detailRes.ok || !filtersRes.ok) {
        throw new Error("Unable to load mode configuration from backend.");
      }
      const detailJson: ModeDetail = await detailRes.json();
      const filtersJson: ModeFiltersResponse = await filtersRes.json();
      setModeDetail(detailJson);
      setFiltersMeta(filtersJson);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to load mode configuration.");
      setModeDetail(null);
      setFiltersMeta(null);
    } finally {
      setLoadingMode(false);
    }
  }, []);

  const loadPlayers = useCallback(
    async (mode: ModeCode, currentOffset: number) => {
      setLoadingPlayers(true);
      setErrorMsg(null);
      try {
        const params = new URLSearchParams({
          limit: String(PAGE_SIZE),
          offset: String(currentOffset),
        });
        if (search.trim()) params.set("player_name", search.trim());
        if (auctionYear) params.set("auction_year", auctionYear);
        if (auctionStatus) params.set("auction_status", auctionStatus);
        if (franchiseCode) params.set("winning_franchise_code", franchiseCode);

        const res = await fetch(`${API_BASE}/api/v1/modes/${mode}/players?${params.toString()}`);
        if (!res.ok) {
          throw new Error("Unable to load mode auction player pool from backend.");
        }
        const json: PaginatedPlayers = await res.json();
        setPlayersPage(json);
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : "Failed to load player pool.");
        setPlayersPage(null);
      } finally {
        setLoadingPlayers(false);
      }
    },
    [search, auctionYear, auctionStatus, franchiseCode]
  );

  useEffect(() => {
    loadModeContext(selectedMode);
  }, [selectedMode, loadModeContext]);

  useEffect(() => {
    loadPlayers(selectedMode, offset);
  }, [selectedMode, offset, loadPlayers]);

  useEffect(() => {
    fetch(`${API_BASE}/api/v1/auction-completeness`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data: AuctionCompletenessReport | null) => {
        if (data) setCompletenessReport(data);
      })
      .catch(() => {
        // Non-blocking audit panel; primary mode error banner handles backend offline state.
      });
  }, []);

  const handleSelectMode = (mode: ModeCode) => {
    if (mode === selectedMode) return;
    setSelectedMode(mode);
    setSearch("");
    setAuctionYear("");
    setAuctionStatus("");
    setFranchiseCode("");
    setOffset(0);
  };

  const totalPlayers = playersPage?.total ?? 0;

  return (
    <section id="mode-explorer" className="mx-auto max-w-7xl px-6 py-14">
      <div className="flex flex-col gap-4 md:flex-row md:items-end md:justify-between">
        <div>
          <p className="text-xs font-bold uppercase tracking-[.3em] text-arena-gold">
            Live backend mode explorer
          </p>
          <h2 className="mt-3 text-3xl font-black">Select Auction Mode &amp; Inspect Data</h2>
        </div>
        <div className="flex flex-wrap gap-3">
          <button
            type="button"
            aria-pressed={selectedMode === "vintage"}
            onClick={() => handleSelectMode("vintage")}
            className={`min-h-[40px] rounded-lg border px-5 py-2.5 text-sm font-bold transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold ${
              selectedMode === "vintage"
                ? "border-arena-gold bg-arena-gold text-black"
                : "border-white/15 bg-arena-panel text-white hover:bg-white/5"
            }`}
          >
            Vintage Mode (2008–2017)
          </button>
          <button
            type="button"
            aria-pressed={selectedMode === "fiery"}
            onClick={() => handleSelectMode("fiery")}
            className={`min-h-[40px] rounded-lg border px-5 py-2.5 text-sm font-bold transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold ${
              selectedMode === "fiery"
                ? "border-arena-gold bg-arena-gold text-black"
                : "border-white/15 bg-arena-panel text-white hover:bg-white/5"
            }`}
          >
            Fiery Mode (2018–2027)
          </button>
        </div>
      </div>

      {errorMsg && (
        <div className="mt-6 flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-red-500/30 bg-red-500/10 p-5 text-sm text-red-200">
          <span>{errorMsg}</span>
          <button
            type="button"
            onClick={() => {
              loadModeContext(selectedMode);
              loadPlayers(selectedMode, offset);
            }}
            className="rounded-lg border border-red-400/40 px-4 py-1.5 text-xs font-bold hover:bg-red-500/20"
          >
            Retry
          </button>
        </div>
      )}

      {loadingMode ? (
        <div className="mt-6 rounded-2xl border border-white/10 bg-arena-panel p-6 text-sm text-arena-muted">
          Loading {selectedMode === "vintage" ? "Vintage Mode" : "Fiery Mode"} configuration...
        </div>
      ) : (
        modeDetail && (
          <div className="mt-6 space-y-6">
            <div className="rounded-2xl border border-white/10 bg-arena-panel p-6">
              <div className="flex flex-wrap items-start justify-between gap-4">
                <div>
                  <div className="flex flex-wrap items-center gap-3">
                    <h3 className="text-xl font-black">{modeDetail.display_name}</h3>
                    <span className="rounded-full border border-arena-gold/30 bg-arena-gold/10 px-3 py-0.5 text-xs font-bold text-arena-gold">
                      {modeDetail.pool_start_year}–{modeDetail.pool_end_year}
                    </span>
                    {modeDetail.includes_provisional_2027 && (
                      <span className="rounded-full border border-orange-400/40 bg-orange-400/10 px-3 py-0.5 text-xs font-semibold text-orange-200">
                        2027 Provisional (Unverified)
                      </span>
                    )}
                  </div>
                  <p className="mt-2 max-w-3xl text-sm text-arena-muted">{modeDetail.description}</p>
                </div>
                <div className="grid grid-cols-2 gap-3 text-right sm:grid-cols-4">
                  <div className="rounded-xl border border-white/10 bg-black/30 px-4 py-2">
                    <div className="text-[11px] text-arena-muted">Simulation Teams</div>
                    <div className="text-lg font-black text-arena-gold">
                      {modeDetail.franchise_count}
                    </div>
                  </div>
                  <div className="rounded-xl border border-white/10 bg-black/30 px-4 py-2">
                    <div className="text-[11px] text-arena-muted">Auction Entries</div>
                    <div className="text-lg font-black">{modeDetail.total_auction_entries}</div>
                  </div>
                  <div className="rounded-xl border border-white/10 bg-black/30 px-4 py-2">
                    <div className="text-[11px] text-arena-muted">Verified</div>
                    <div className="text-lg font-black text-emerald-300">
                      {modeDetail.verified_entries}
                    </div>
                  </div>
                  <div className="rounded-xl border border-white/10 bg-black/30 px-4 py-2">
                    <div className="text-[11px] text-arena-muted">Partial / Unverified</div>
                    <div className="text-lg font-black text-amber-200">
                      {modeDetail.partially_verified_entries + modeDetail.unverified_entries}
                    </div>
                  </div>
                </div>
              </div>

              <div className="mt-6">
                <p className="text-xs font-bold uppercase tracking-[.2em] text-arena-muted">
                  Configured Simulation Franchises ({modeDetail.franchises.length})
                </p>
                <div className="mt-3 grid grid-cols-2 gap-2.5 sm:grid-cols-5">
                  {modeDetail.franchises.map((entry) => (
                    <div
                      key={entry.id}
                      className="rounded-xl border border-white/10 bg-white/[.02] px-3 py-2.5"
                    >
                      <div className="text-sm font-black text-arena-gold">
                        {entry.franchise.code}
                      </div>
                      <div className="text-xs text-arena-muted">{entry.franchise.name}</div>
                    </div>
                  ))}
                </div>
              </div>

              <div className="mt-6 border-t border-white/10 pt-5">
                <p className="text-xs font-bold uppercase tracking-[.2em] text-arena-muted">
                  Season Data Completeness ({modeDetail.pool_start_year}–{modeDetail.pool_end_year})
                </p>
                <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-5 lg:grid-cols-10">
                  {modeDetail.year_completeness.map((yc) => (
                    <div
                      key={yc.year}
                      className="rounded-xl border border-white/10 bg-black/30 p-2.5 text-xs"
                    >
                      <div className="flex items-center justify-between">
                        <span className="font-bold text-white">{yc.year}</span>
                        <span
                          className={`rounded border px-1.5 py-0.5 text-[10px] ${verificationBadgeClasses(
                            yc.data_status
                          )}`}
                        >
                          {yc.data_status === "PARTIALLY_VERIFIED" ? "PARTIAL" : yc.data_status}
                        </span>
                      </div>
                      <div className="mt-1.5 text-[11px] text-arena-muted">
                        Auction: {yc.auction_entries_count}
                      </div>
                      <div className="text-[11px] text-arena-muted">
                        Matches: {yc.match_players_count}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </div>

            <div className="rounded-2xl border border-white/10 bg-arena-panel p-6">
              <div className="flex flex-wrap items-end justify-between gap-4">
                <div>
                  <h4 className="text-lg font-black">Eligible Auction Registration Pool</h4>
                  <p className="mt-1 text-xs text-arena-muted">
                    Displays only auction registrations inside {modeDetail.pool_start_year}–
                    {modeDetail.pool_end_year} with explicit data-verification status. Unverified
                    or missing years are never fabricated.
                  </p>
                </div>
                <div className="grid w-full grid-cols-2 gap-2.5 sm:w-auto sm:grid-cols-4">
                  <input
                    type="search"
                    aria-label="Search players in mode pool"
                    value={search}
                    onChange={(e) => {
                      setSearch(e.target.value);
                      setOffset(0);
                    }}
                    placeholder="Search player name..."
                    className="col-span-2 w-full rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white placeholder:text-arena-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold sm:col-span-1 sm:w-44"
                  />
                  <select
                    aria-label="Filter mode pool by auction year"
                    value={auctionYear}
                    onChange={(e) => {
                      setAuctionYear(e.target.value);
                      setOffset(0);
                    }}
                    className="w-full rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
                  >
                    <option value="">All imported years</option>
                    {(filtersMeta?.available_auction_years ?? []).map((yr) => (
                      <option key={yr} value={String(yr)}>
                        {yr}
                      </option>
                    ))}
                  </select>
                  <select
                    aria-label="Filter mode pool by auction status"
                    value={auctionStatus}
                    onChange={(e) => {
                      setAuctionStatus(e.target.value);
                      setOffset(0);
                    }}
                    className="w-full rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
                  >
                    <option value="">All statuses</option>
                    {(filtersMeta?.auction_statuses ?? []).map((st) => (
                      <option key={st} value={st}>
                        {st}
                      </option>
                    ))}
                  </select>
                  <select
                    aria-label="Filter mode pool by historical team"
                    value={franchiseCode}
                    onChange={(e) => {
                      setFranchiseCode(e.target.value);
                      setOffset(0);
                    }}
                    className="col-span-2 w-full rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold sm:col-span-1"
                  >
                    <option value="">All historical winners</option>
                    {(filtersMeta?.historical_winning_franchises ?? []).map((f) => (
                      <option key={f.id} value={f.code}>
                        {f.code} — {f.name}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              {loadingPlayers ? (
                <div className="mt-6 rounded-xl border border-white/10 bg-black/30 p-6 text-sm text-arena-muted">
                  Loading auction pool from API...
                </div>
              ) : !playersPage || playersPage.items.length === 0 ? (
                <div className="mt-6 rounded-xl border border-white/10 bg-black/30 p-6 text-sm text-arena-muted">
                  <p className="font-semibold text-white">
                    No verified auction registrations match the current filters in{" "}
                    {modeDetail.display_name}.
                  </p>
                  {filtersMeta && filtersMeta.missing_years.length > 0 && (
                    <p className="mt-2 text-xs">
                      Years awaiting licensed auction registration import:{" "}
                      {filtersMeta.missing_years.join(", ")}. Match appearances are tracked
                      separately and are never misrepresented as auction registrations.
                    </p>
                  )}
                  {(search || auctionYear || auctionStatus || franchiseCode) && (
                    <button
                      type="button"
                      onClick={() => {
                        setSearch("");
                        setAuctionYear("");
                        setAuctionStatus("");
                        setFranchiseCode("");
                        setOffset(0);
                      }}
                      className="mt-3 rounded-lg border border-white/15 px-3 py-1.5 text-xs font-semibold text-white hover:bg-white/10"
                    >
                      Clear mode filters
                    </button>
                  )}
                </div>
              ) : (
                <>
                  <div className="mt-5 overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="border-b border-white/10 text-arena-muted">
                        <tr>
                          <th className="py-2.5 pr-4">Player</th>
                          <th className="py-2.5 pr-4">Year</th>
                          <th className="py-2.5 pr-4">Role</th>
                          <th className="py-2.5 pr-4">Status</th>
                          <th className="py-2.5 pr-4">Base Price</th>
                          <th className="py-2.5 pr-4">Final Price</th>
                          <th className="py-2.5 pr-4">Historical Team</th>
                          <th className="py-2.5">Verification</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-white/5">
                        {playersPage.items.map((item) => (
                          <tr key={item.entry_id}>
                            <td className="py-2.5 pr-4 font-semibold text-white">
                              {item.player.full_name}
                            </td>
                            <td className="py-2.5 pr-4 text-arena-muted">{item.auction_year}</td>
                            <td className="py-2.5 pr-4 capitalize text-arena-muted">
                              {item.role ? item.role.replace("_", " ") : "Unknown"}
                            </td>
                            <td className="py-2.5 pr-4 font-bold">{item.auction_status}</td>
                            <td className="py-2.5 pr-4 text-arena-muted">
                              {formatAuctionPrice(
                                item.base_price_inr,
                                item.original_currency,
                                item.original_price_unit,
                                item.original_base_price
                              )}
                            </td>
                            <td className="py-2.5 pr-4 text-arena-gold">
                              {item.auction_status === "SOLD"
                                ? formatAuctionPrice(
                                    item.final_price_inr,
                                    item.original_currency,
                                    item.original_price_unit,
                                    item.original_final_price
                                  )
                                : "—"}
                            </td>
                            <td className="py-2.5 pr-4 text-arena-muted">
                              {item.historical_winning_franchise
                                ? item.historical_winning_franchise.code
                                : "—"}
                            </td>
                            <td className="py-2.5">
                              <span
                                className={`rounded border px-2 py-0.5 text-[10px] font-semibold ${verificationBadgeClasses(
                                  item.source_status
                                )}`}
                              >
                                {item.source_status}
                              </span>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>

                  <div className="mt-4 flex items-center justify-between border-t border-white/10 pt-4 text-xs text-arena-muted">
                    <span>
                      Showing {offset + 1}–{Math.min(offset + PAGE_SIZE, totalPlayers)} of{" "}
                      {totalPlayers} registrations
                    </span>
                    <div className="flex gap-2">
                      <button
                        type="button"
                        disabled={offset === 0}
                        onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
                        className="rounded-lg border border-white/15 px-3 py-1.5 font-semibold disabled:opacity-40"
                      >
                        Previous
                      </button>
                      <button
                        type="button"
                        disabled={offset + PAGE_SIZE >= totalPlayers}
                        onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
                        className="rounded-lg border border-white/15 px-3 py-1.5 font-semibold disabled:opacity-40"
                      >
                        Next
                      </button>
                    </div>
                  </div>
                </>
              )}
            </div>

            {completenessReport && (
              <div className="rounded-2xl border border-white/10 bg-arena-panel p-6">
                <div className="flex flex-wrap items-center justify-between gap-4">
                  <div>
                    <h4 className="text-lg font-black">
                      2008–2027 Auction Data Completeness &amp; Provenance
                    </h4>
                    <p className="mt-1 text-xs text-arena-muted">
                      Total registrations: {completenessReport.total_registered_players} (
                      {completenessReport.total_sold} sold, {completenessReport.total_unsold} unsold
                      ) · Partial/Community verified:{" "}
                      {completenessReport.total_partially_verified}
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => setShowCompleteness((prev) => !prev)}
                    className="rounded-lg border border-white/15 px-4 py-2 text-xs font-semibold hover:bg-white/5"
                  >
                    {showCompleteness ? "Hide year-by-year audit" : "View year-by-year audit"}
                  </button>
                </div>

                {showCompleteness && (
                  <div className="mt-5 space-y-4">
                    <div className="overflow-x-auto">
                      <table className="w-full text-left text-xs">
                        <thead className="border-b border-white/10 text-arena-muted">
                          <tr>
                            <th className="py-2 pr-3">Year</th>
                            <th className="py-2 pr-3">Mode</th>
                            <th className="py-2 pr-3">Registered</th>
                            <th className="py-2 pr-3">Sold</th>
                            <th className="py-2 pr-3">Unsold</th>
                            <th className="py-2 pr-3">Partial</th>
                            <th className="py-2 pr-3">Completeness Status</th>
                            <th className="py-2">License / Source</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-white/5">
                          {completenessReport.years.map((yr) => (
                            <tr key={yr.year}>
                              <td className="py-2 pr-3 font-bold text-white">{yr.year}</td>
                              <td className="py-2 pr-3 capitalize text-arena-gold">
                                {yr.mode_code}
                              </td>
                              <td className="py-2 pr-3">{yr.registered_players}</td>
                              <td className="py-2 pr-3">{yr.sold_count}</td>
                              <td className="py-2 pr-3">{yr.unsold_count}</td>
                              <td className="py-2 pr-3 text-amber-200">
                                {yr.partially_verified_count}
                              </td>
                              <td className="py-2 pr-3 text-arena-muted">
                                {yr.missing_data_status}
                              </td>
                              <td className="py-2 text-arena-muted">
                                {yr.sources.length > 0
                                  ? yr.sources
                                      .map(
                                        (s) =>
                                          `${s.publisher ?? s.source_name} (${
                                            s.license_information ?? "Check license"
                                          })`
                                      )
                                      .join("; ")
                                  : "None (Pending)"}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        )
      )}
    </section>
  );
}
