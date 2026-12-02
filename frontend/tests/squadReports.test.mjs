import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import test from "node:test";
import vm from "node:vm";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

import {
  advanceMonotonicSequence,
  createRefreshCoordinator,
  evaluateRealtimeSequence,
  mapRealtimeEventToInvalidations,
  rememberBoundedEventId,
} from "../app/lib/auctionSync.ts";
import {
  SquadApiError,
  buildReportExportUrl,
  buildSquadQueryString,
  classifyApiError,
  createStaleRequestGuard,
  describePlayerNationality,
  describePlayerRole,
  downloadReportFile,
  extractFilenameFromDisposition,
  fetchAuctionWideReport,
  fetchFranchisePurse,
  fetchFranchisePurseReport,
  fetchFranchisePurseTransactions,
  fetchFranchiseSquad,
  fetchFranchiseSquadReport,
  fetchFranchiseSquadSummary,
  fetchFranchiseSquadValidation,
  fetchRoomSyncStatus,
  formatInrCroresSymbol,
  formatInrSignedCroresSymbol,
  getAcquisitionBadgeMeta,
  getPlayerInitials,
} from "../app/lib/squadReportsApi.ts";

const FRONTEND_ROOT = path.resolve(import.meta.dirname, "..");

function loadTsxModule(relativePath) {
  const requireFromRoot = createRequire(path.join(FRONTEND_ROOT, "package.json"));
  const cache = new Map();

  function loadFile(absPath) {
    if (cache.has(absPath)) {
      return cache.get(absPath).exports;
    }
    const source = fs.readFileSync(absPath, "utf8");
    const transpiled = ts.transpileModule(source, {
      fileName: absPath,
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2020,
        jsx: ts.JsxEmit.ReactJSX,
        esModuleInterop: true,
      },
    });
    const mod = { exports: {} };
    cache.set(absPath, mod);

    const localRequire = (specifier) => {
      if (specifier.startsWith(".")) {
        const base = path.resolve(path.dirname(absPath), specifier);
        const candidates = [base, `${base}.tsx`, `${base}.ts`, path.join(base, "index.tsx"), path.join(base, "index.ts")];
        for (const candidate of candidates) {
          if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
            return loadFile(candidate);
          }
        }
      }
      return requireFromRoot(specifier);
    };

    const wrapper = vm.runInThisContext(
      `(function (exports, require, module, __filename, __dirname) {\n${transpiled.outputText}\n})`,
      { filename: absPath },
    );
    wrapper(mod.exports, localRequire, mod, absPath, path.dirname(absPath));
    return mod.exports;
  }

  return loadFile(path.resolve(FRONTEND_ROOT, relativePath));
}

const SquadReportsPanel = loadTsxModule("app/components/SquadReportsPanel.tsx").default;
const arenaWorkspaceMod = loadTsxModule("app/components/ArenaWorkspace.tsx");
const ArenaWorkspace = arenaWorkspaceMod.default;
const parseWorkspaceViewParam = arenaWorkspaceMod.parseWorkspaceViewParam;
const AuctionAnalysisPanel = loadTsxModule("app/components/AuctionAnalysisPanel.tsx").default;
const {
  CATEGORY_ORDER,
  describeAiStatusBadge,
  fetchAuctionAnalysisLeaderboard,
  fetchCompleteAuctionAnalysis,
  fetchFranchiseAnalysisDetail,
  retryAuctionAnalysis,
} = loadTsxModule("app/lib/auctionAnalysisApi.ts");
const ModeExplorer = loadTsxModule("app/components/ModeExplorer.tsx").default;
const RulesPanel = loadTsxModule("app/components/RulesPanel.tsx").default;

function buildSamplePayloads() {
  const csk = {
    id: "fr-csk",
    code: "CSK",
    name: "Chennai Super Kings",
    short_name: "CSK",
    is_custom: false,
    status: "active",
  };
  const purse = {
    room_id: "room-1",
    room_code: "FIERY-01",
    franchise: csk,
    initial_purse_inr: 1_200_000_000,
    retention_deductions_inr: 180_000_000,
    auction_spending_inr: 95_000_000,
    refunds_inr: 40_000_000,
    adjustments_inr: 0,
    total_spent_inr: 235_000_000,
    remaining_purse_inr: 965_000_000,
    ledger_sum_inr: 965_000_000,
    ledger_reconciled: true,
    spending_percentage: "19.58",
    rtm_cards_remaining: 1,
  };
  const validation = {
    valid: false,
    errors: ["Squad size (3) is below pinned min_squad_size (18)."],
    warnings: [
      "Nationality is missing for 1 player(s); overseas/domestic validation is incomplete.",
      "Player role is unverified for 1 player(s); composition counts are partial.",
    ],
    squad_size: 3,
    min_squad_size: 18,
    max_squad_size: 25,
    overseas_count: 1,
    max_overseas_players: 8,
    playing_xi_size: 11,
    max_overseas_in_xi: 4,
    domestic_count: 1,
    unverified_nationality_count: 1,
    unverified_role_count: 1,
    remaining_purse: 965_000_000,
    ledger_reconciled: true,
    duplicate_player_ids: [],
    rule_profile_id: "rp-1",
    rule_profile_name: "Fiery Mode Simulation Preset v1",
    rule_profile_version: 1,
    rule_profile_status: "published",
  };
  const summary = {
    room_id: "room-1",
    room_code: "FIERY-01",
    room_status: "LIVE",
    mode_code: "fiery",
    mode_display_name: "Fiery Mode (2018–2027)",
    rule_profile_id: "rp-1",
    rule_profile_name: "Fiery Mode Simulation Preset v1",
    rule_profile_version: 1,
    rule_profile_status: "published",
    franchise: csk,
    composition: {
      wicketkeepers: 1,
      batters: 0,
      all_rounders: 1,
      bowlers: 0,
      unknown_unclassified: 1,
      total_players: 3,
      retained_count: 1,
      auction_purchased_count: 1,
      rtm_purchased_count: 1,
      overseas_count: 1,
      domestic_count: 1,
      unverified_nationality_count: 1,
      unverified_role_count: 1,
    },
    purse_summary: purse,
    validation,
  };
  const players = [
    {
      player_id: "pl-1",
      full_name: "MS Dhoni",
      display_name: "MS Dhoni",
      nationality_code: "IN",
      image_url: null,
      role: "wicket_keeper",
      role_display: "Wicketkeeper",
      acquisition_type: "retained",
      acquisition_source_id: "ret-1",
      slot_order: 1,
      lot_sequence_number: null,
      acquisition_price_inr: 180_000_000,
      base_price_inr: null,
      is_overseas: false,
      is_overseas_in_room: false,
      is_capped: true,
      pool_origin: null,
      attributes_verified: true,
      verification_warnings: [],
      simulation_franchise_code: "CSK",
      simulation_franchise_name: "Chennai Super Kings",
      historical_context: {
        total_historical_appearances: 250,
        historical_franchises: ["CSK (2024)"],
        auction_year: 2024,
        event_name: "IPL 2024 Auction",
        transaction_type: "retained",
        original_currency: "INR",
        original_price_unit: "INR_CRORES",
        original_base_price: null,
        original_final_price: "12.00",
        source_status: "VERIFIED",
        source_name: "IPL Official",
      },
    },
    {
      player_id: "pl-2",
      full_name: "Glenn Maxwell",
      display_name: "G Maxwell",
      nationality_code: "AU",
      image_url: null,
      role: "all_rounder",
      role_display: "All-rounder",
      acquisition_type: "rtm_purchase",
      acquisition_source_id: "lot-2",
      slot_order: null,
      lot_sequence_number: 4,
      acquisition_price_inr: 90_000_000,
      base_price_inr: 20_000_000,
      is_overseas: true,
      is_overseas_in_room: true,
      is_capped: true,
      pool_origin: "historical_mode_pool",
      attributes_verified: true,
      verification_warnings: [],
      simulation_franchise_code: "CSK",
      simulation_franchise_name: "Chennai Super Kings",
      historical_context: {
        total_historical_appearances: 130,
        historical_franchises: ["RCB (2024)", "PBKS (2020)"],
        auction_year: 2024,
        event_name: "IPL 2024 Mega Auction",
        transaction_type: "rtm_purchase",
        original_currency: "USD",
        original_price_unit: "USD_THOUSANDS",
        original_base_price: "500",
        original_final_price: "1100",
        source_status: "VERIFIED",
        source_name: "Wikipedia Auction",
      },
    },
    {
      player_id: "pl-3",
      full_name: "Mystery Prospect",
      display_name: "Mystery Prospect",
      nationality_code: null,
      image_url: null,
      role: null,
      role_display: "Role not verified",
      acquisition_type: "auction_purchase",
      acquisition_source_id: "lot-3",
      slot_order: null,
      lot_sequence_number: 8,
      acquisition_price_inr: 5_000_000,
      base_price_inr: 5_000_000,
      is_overseas: null,
      is_overseas_in_room: false,
      is_capped: false,
      pool_origin: "custom_simulation",
      attributes_verified: false,
      verification_warnings: [
        "Nationality unverified; domestic/overseas classification incomplete.",
        "Role not verified in historical dataset.",
      ],
      simulation_franchise_code: "CSK",
      simulation_franchise_name: "Chennai Super Kings",
      historical_context: {
        total_historical_appearances: 0,
        historical_franchises: [],
        auction_year: null,
        event_name: null,
        transaction_type: null,
        original_currency: null,
        original_price_unit: null,
        original_base_price: null,
        original_final_price: null,
        source_status: "PARTIALLY_VERIFIED",
        source_name: "Custom Pool",
      },
    },
  ];
  const purseTransactions = {
    purse,
    total_transactions: 4,
    transactions: [
      {
        id: "tx-1",
        entry_type: "INITIAL_PURSE_CREDIT",
        category_label: "Initial Purse Allocation",
        player_id: null,
        player_name: null,
        amount_inr: 1_200_000_000,
        balance_after_inr: 1_200_000_000,
        reference_id: null,
        description: "Initial purse allocation for Fiery Mode",
        idempotency_key: "init-csk",
        transaction_status: "COMMITTED",
        created_at: "2026-11-27T09:00:00Z",
      },
      {
        id: "tx-2",
        entry_type: "RETENTION_DEDUCTION",
        category_label: "Retention Deduction",
        player_id: "pl-1",
        player_name: "MS Dhoni",
        amount_inr: -180_000_000,
        balance_after_inr: 1_020_000_000,
        reference_id: "ret-1",
        description: "Slot #1 retention deduction (MS Dhoni)",
        idempotency_key: "ret-csk-1",
        transaction_status: "COMMITTED",
        created_at: "2026-11-27T09:05:00Z",
      },
      {
        id: "tx-ref",
        entry_type: "RETENTION_RELEASE_REFUND",
        category_label: "Retention Release Refund",
        player_id: null,
        player_name: "Released Batter",
        amount_inr: 40_000_000,
        balance_after_inr: 1_055_000_000,
        reference_id: "rel-1",
        description: "Released slot refund",
        idempotency_key: "rel-csk-1",
        transaction_status: "COMMITTED",
        created_at: "2026-11-27T09:10:00Z",
      },
      {
        id: "tx-3",
        entry_type: "AUCTION_PURCHASE",
        category_label: "Auction Purchase",
        player_id: "pl-2",
        player_name: "Glenn Maxwell",
        amount_inr: -90_000_000,
        balance_after_inr: 965_000_000,
        reference_id: "lot-2",
        description: "SOLD: Glenn Maxwell to CSK",
        idempotency_key: "sold-lot-2",
        transaction_status: "COMMITTED",
        created_at: "2026-11-27T09:15:00Z",
      },
    ],
  };
  const selectedRoom = {
    id: "room-1",
    room_code: "FIERY-01",
    name: "Fiery Auction Room",
    status: "LIVE",
    is_private: false,
    retentions_locked: true,
    timer_duration_seconds: 30,
    mode: { code: "fiery", display_name: "Fiery Mode (2018–2027)" },
    rule_profile: {
      id: "rp-1",
      name: "Fiery Mode Simulation Preset v1",
      version: 1,
      status: "published",
    },
  };
  const franchises = [
    {
      franchise: { code: "CSK", name: "Chennai Super Kings" },
      initial_purse_inr: 1_200_000_000,
      remaining_purse_inr: 965_000_000,
      spent_inr: 235_000_000,
      ledger_reconciled: true,
      retentions_used: 1,
      squad_size: 3,
      overseas_count: 1,
    },
  ];
  const dataQuality = {
    verified_records: 2,
    partially_verified_records: 1,
    unverified_or_missing_records: 0,
    unverified_nationality_count: 1,
    unverified_role_count: 1,
    notes: [
      "1 player(s) have unverified nationality and remain excluded from automatic domestic/overseas classification.",
      "Historical auction registrations reflect available coverage only.",
    ],
  };
  const franchiseSquadReport = {
    report_type: "franchise_squad_report",
    generated_at: "2026-11-27T09:30:00Z",
    report_provenance: "PostgreSQL snapshot over RetentionChoice and SOLD lots.",
    financial_status: "RECONCILED",
    room_id: "room-1",
    room_code: "FIERY-01",
    room_name: "Fiery Auction Room",
    room_status: "LIVE",
    mode_code: "fiery",
    mode_display_name: "Fiery Mode (2018–2027)",
    season_year: 2025,
    rule_profile_id: "rp-1",
    rule_profile_name: "Fiery Mode Simulation Preset v1",
    rule_profile_version: 1,
    rule_profile_status: "published",
    franchise: csk,
    summary,
    retained_players: [players[0]],
    direct_auction_purchases: [players[2]],
    rtm_purchases: [players[1]],
    players,
    validation,
    data_quality: dataQuality,
  };
  const franchisePurseReport = {
    report_type: "franchise_purse_report",
    generated_at: "2026-11-27T09:30:00Z",
    report_provenance: "PostgreSQL snapshot over immutable FranchisePurseLedger.",
    financial_status: "RECONCILED",
    reconciliation_warning: null,
    room_id: "room-1",
    room_code: "FIERY-01",
    room_name: "Fiery Auction Room",
    room_status: "LIVE",
    mode_code: "fiery",
    mode_display_name: "Fiery Mode (2018–2027)",
    season_year: 2025,
    rule_profile_id: "rp-1",
    rule_profile_name: "Fiery Mode Simulation Preset v1",
    rule_profile_version: 1,
    rule_profile_status: "published",
    purse,
    transaction_count: purseTransactions.transactions.length,
    transactions: purseTransactions.transactions,
    data_quality: dataQuality,
  };
  const auctionReport = {
    report_type: "auction_wide_report",
    generated_at: "2026-11-27T09:30:00Z",
    report_provenance: "PostgreSQL snapshot over room lots and ledger.",
    financial_status: "RECONCILED",
    reconciliation_warning: null,
    room_id: "room-1",
    room_code: "FIERY-01",
    room_name: "Fiery Auction Room",
    room_status: "LIVE",
    is_private: false,
    strict_completion_checks: true,
    retentions_locked: true,
    mode_code: "fiery",
    mode_display_name: "Fiery Mode (2018–2027)",
    season_year: 2025,
    rule_profile_id: "rp-1",
    rule_profile_name: "Fiery Mode Simulation Preset v1",
    rule_profile_version: 1,
    rule_profile_status: "published",
    min_squad_size: 18,
    max_squad_size: 25,
    max_overseas_players: 8,
    activity: {
      total_lots_generated: 4,
      sold_lots: 2,
      unsold_lots: 1,
      withdrawn_lots: 0,
      pending_lots: 1,
      open_or_paused_lots: 0,
      total_bid_attempts: 5,
      accepted_bids: 4,
      rejected_bids: 1,
      total_completed_auction_spend_inr: 95_000_000,
      highest_sold_lot_price_inr: 90_000_000,
      highest_sold_player_name: "Glenn Maxwell",
      recent_events_count: 10,
    },
    participating_franchises: [
      {
        franchise: csk,
        initial_purse_inr: 1_200_000_000,
        remaining_purse_inr: 965_000_000,
        retention_deductions_inr: 180_000_000,
        auction_spending_inr: 95_000_000,
        refunds_inr: 40_000_000,
        adjustments_inr: 0,
        total_spent_inr: 235_000_000,
        spending_percentage: "19.58",
        ledger_reconciled: true,
        squad_size: 3,
        retained_count: 1,
        auction_purchased_count: 1,
        rtm_purchased_count: 1,
        overseas_count: 1,
        domestic_count: 1,
        unverified_nationality_count: 1,
        rtm_cards_remaining: 1,
      },
    ],
    sold_players: [
      {
        lot_id: "lot-2",
        sequence_number: 4,
        player_id: "pl-2",
        full_name: "Glenn Maxwell",
        nationality_code: "AU",
        is_overseas: true,
        role: "all_rounder",
        role_display: "All-rounder",
        acquisition_type: "rtm_purchase",
        winning_franchise: csk,
        base_price_inr: 20_000_000,
        sold_price_inr: 90_000_000,
        bid_count: 3,
        accepted_bid_count: 3,
        pool_origin: "historical_mode_pool",
        source_status: "VERIFIED",
        attributes_verified: true,
      },
    ],
    all_lots: [
      {
        lot_id: "lot-2",
        sequence_number: 4,
        player_id: "pl-2",
        full_name: "Glenn Maxwell",
        nationality_code: "AU",
        is_overseas: true,
        role: "all_rounder",
        role_display: "All-rounder",
        lot_status: "SOLD",
        acquisition_type: "rtm_purchase",
        winning_franchise_code: "CSK",
        winning_franchise_name: "Chennai Super Kings",
        base_price_inr: 20_000_000,
        sold_price_inr: 90_000_000,
        accepted_bid_count: 3,
        pool_origin: "historical_mode_pool",
        source_status: "VERIFIED",
        attributes_verified: true,
      },
      {
        lot_id: "lot-5",
        sequence_number: 5,
        player_id: "pl-5",
        full_name: "Pending Unopened Bowler",
        nationality_code: "IN",
        is_overseas: false,
        role: "bowler",
        role_display: "Bowler",
        lot_status: "PENDING",
        acquisition_type: null,
        winning_franchise_code: null,
        winning_franchise_name: null,
        base_price_inr: 10_000_000,
        sold_price_inr: null,
        accepted_bid_count: 0,
        pool_origin: "historical_mode_pool",
        source_status: "VERIFIED",
        attributes_verified: true,
      },
    ],
    data_quality: dataQuality,
  };
  return {
    csk,
    purse,
    validation,
    summary,
    players,
    purseTransactions,
    selectedRoom,
    franchises,
    franchiseSquadReport,
    franchisePurseReport,
    auctionReport,
  };
}

test("API client serializes search/filters, passes bearer JWT, and fetches all Phase 6.1 endpoints", async () => {
  const calls = [];
  const fakeFetch = async (url, init) => {
    calls.push({ url: String(url), headers: init?.headers ?? {} });
    return new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  await fetchFranchiseSquad({
    apiBase: "http://api.local",
    authToken: "jwt-abc",
    roomId: "room-1",
    franchiseCode: "CSK",
    filters: {
      search: "Dhoni",
      acquisition_type: "retained",
      role: "wicket_keeper",
      nationality_filter: "domestic",
    },
    fetchImpl: fakeFetch,
  });
  await fetchFranchiseSquadSummary({
    apiBase: "http://api.local",
    authToken: "jwt-abc",
    roomId: "room-1",
    franchiseCode: "CSK",
    fetchImpl: fakeFetch,
  });
  await fetchFranchiseSquadValidation({
    apiBase: "http://api.local",
    authToken: "jwt-abc",
    roomId: "room-1",
    franchiseCode: "CSK",
    fetchImpl: fakeFetch,
  });
  await fetchFranchisePurse({
    apiBase: "http://api.local",
    authToken: "jwt-abc",
    roomId: "room-1",
    franchiseCode: "CSK",
    fetchImpl: fakeFetch,
  });
  await fetchFranchisePurseTransactions({
    apiBase: "http://api.local",
    authToken: "jwt-abc",
    roomId: "room-1",
    franchiseCode: "CSK",
    fetchImpl: fakeFetch,
  });

  assert.equal(calls.length, 5);
  assert.equal(
    calls[0].url,
    "http://api.local/api/v1/simulation-rooms/room-1/franchises/CSK/squad?search=Dhoni&acquisition_type=retained&role=wicket_keeper&nationality_filter=domestic",
  );
  assert.equal(calls[0].headers.Authorization, "Bearer jwt-abc");
  assert.equal(calls[1].url, "http://api.local/api/v1/simulation-rooms/room-1/franchises/CSK/squad/summary");
  assert.equal(calls[2].url, "http://api.local/api/v1/simulation-rooms/room-1/franchises/CSK/squad/validate");
  assert.equal(calls[3].url, "http://api.local/api/v1/simulation-rooms/room-1/franchises/CSK/purse");
  assert.equal(calls[4].url, "http://api.local/api/v1/simulation-rooms/room-1/franchises/CSK/purse/transactions");
  assert.equal(buildSquadQueryString({}), "");
});

test("API error handling classifies HTTP 401, 403, 404, 500 and network errors cleanly", async () => {
  for (const [status, kind] of [
    [401, "unauthorized"],
    [403, "forbidden"],
    [404, "not_found"],
    [500, "server"],
  ]) {
    const err = classifyApiError(status, `ERR-${status}`);
    assert.equal(err instanceof SquadApiError, true);
    assert.equal(err.status, status);
    assert.equal(err.kind, kind);
    assert.equal(err.detail, `ERR-${status}`);
  }

  await assert.rejects(
    () =>
      fetchFranchisePurse({
        apiBase: "http://api.local",
        authToken: "",
        roomId: "room-1",
        franchiseCode: "CSK",
        fetchImpl: async () =>
          new Response(JSON.stringify({ detail: "Cross-franchise forbidden" }), { status: 403 }),
      }),
    (err) => err instanceof SquadApiError && err.status === 403 && err.kind === "forbidden",
  );

  await assert.rejects(
    () =>
      fetchFranchisePurse({
        apiBase: "http://api.local",
        authToken: "tok",
        roomId: "room-1",
        franchiseCode: "CSK",
        fetchImpl: async () => {
          throw new TypeError("Failed to fetch");
        },
      }),
    (err) => err instanceof SquadApiError && err.kind === "network",
  );
});

test("Stale response protection aborts superseded requests and rejects outdated completions", () => {
  const guard = createStaleRequestGuard();
  const first = guard.begin("section:squad");
  assert.equal(first.signal.aborted, false);
  assert.equal(first.isLatest(), true);

  const second = guard.begin("section:squad");
  assert.equal(first.signal.aborted, true);
  assert.equal(first.isLatest(), false);
  assert.equal(second.signal.aborted, false);
  assert.equal(second.isLatest(), true);
});

test("Currency formatting and missing attribute helpers handle INR Crores and unverified values", () => {
  assert.equal(formatInrCroresSymbol(1_200_000_000), "₹120.00 Cr");
  assert.equal(formatInrSignedCroresSymbol(-180_000_000), "-₹18.00 Cr");
  assert.equal(formatInrSignedCroresSymbol(40_000_000), "+₹4.00 Cr");
  assert.equal(getPlayerInitials("MS Dhoni"), "MD");

  assert.equal(describePlayerRole({ role: null, role_display: "" }), "Role not verified");
  assert.deepEqual(describePlayerNationality({ nationality_code: null, is_overseas: null }), {
    label: "Nationality not verified",
    category: "unverified",
  });
  assert.deepEqual(describePlayerNationality({ nationality_code: "IN", is_overseas: false }), {
    label: "Domestic (IN)",
    category: "domestic",
  });
  assert.deepEqual(describePlayerNationality({ nationality_code: "AU", is_overseas: true }), {
    label: "Overseas (AU)",
    category: "overseas",
  });

  assert.equal(getAcquisitionBadgeMeta("retained").label, "Retained");
  assert.equal(getAcquisitionBadgeMeta("auction_purchase").label, "Auction Purchased");
  assert.equal(getAcquisitionBadgeMeta("rtm_purchase").label, "RTM Purchase");
});

test("Overview Dashboard renders room context, Vintage/Fiery mode, metrics, and ₹120.00 Cr formatting", () => {
  const { summary, validation, selectedRoom, franchises } = buildSamplePayloads();
  const html = renderToStaticMarkup(
    React.createElement(SquadReportsPanel, {
      authToken: "jwt-1",
      selectedRoom,
      franchises,
      selectedFranchiseCode: "CSK",
      viewerIdentity: { user_id: "u1", member_role: "participant", franchise_code: "CSK" },
      lastSequence: 19,
      activeSection: "overview",
      initialState: { summary, validation },
    }),
  );

  assert.match(html, /Chennai Super Kings \(CSK\)/);
  assert.match(html, /FIERY-01/);
  assert.match(html, /Fiery Mode/);
  assert.match(html, /Fiery Mode Simulation Preset v1/);
  assert.match(html, /₹96\.50 Cr/);
  assert.match(html, /₹120\.00 Cr/);
  assert.match(html, /₹18\.00 Cr/);
  assert.match(html, /₹9\.50 Cr/);
  assert.match(html, /Sync Seq #19/);
  assert.match(html, /grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4/);
});

test("My Squad section renders search, filters, acquisition badges, missing attributes, composition, and responsive cards", () => {
  const { summary, validation, players, selectedRoom, franchises } = buildSamplePayloads();
  const html = renderToStaticMarkup(
    React.createElement(SquadReportsPanel, {
      authToken: "jwt-1",
      selectedRoom,
      franchises,
      selectedFranchiseCode: "CSK",
      viewerIdentity: null,
      activeSection: "squad",
      initialState: {
        summary,
        validation,
        squad: { summary, total_matching: players.length, players },
      },
    }),
  );

  assert.match(html, /Search squad players by name/);
  assert.match(html, /Filter by acquisition type/);
  assert.match(html, /Filter by role/);
  assert.match(html, /Filter by nationality/);
  assert.match(html, /MS Dhoni/);
  assert.match(html, /Glenn Maxwell/);
  assert.match(html, /Mystery Prospect/);
  assert.match(html, /Retained/);
  assert.match(html, /RTM Purchase/);
  assert.match(html, /Auction Purchased/);
  assert.match(html, /Role not verified/);
  assert.match(html, /Nationality not verified/);
  assert.match(html, /MD/);
  assert.match(html, /GM/);
  assert.match(html, /Role Composition/);
  assert.match(html, /Nationality Breakdown/);
  // Responsive desktop table + mobile card fallback
  assert.match(html, /hidden overflow-x-auto md:block/);
  assert.match(html, /grid gap-3 md:hidden/);
  // Ensure no fabricated <img> URLs exist
  assert.equal(html.includes("<img"), false);
});

test("Player detail modal separates historical franchises from simulation ownership", () => {
  const { summary, validation, players, selectedRoom, franchises } = buildSamplePayloads();
  const html = renderToStaticMarkup(
    React.createElement(SquadReportsPanel, {
      authToken: "jwt-1",
      selectedRoom,
      franchises,
      selectedFranchiseCode: "CSK",
      viewerIdentity: null,
      activeSection: "squad",
      initialState: {
        summary,
        validation,
        squad: { summary, total_matching: players.length, players },
        selectedPlayer: players[1],
      },
    }),
  );

  assert.match(html, /role="dialog"/);
  assert.match(html, /Simulation Room Ownership \(Current\)/);
  assert.match(html, /Chennai Super Kings \(CSK\)/);
  assert.match(html, /Historical IPL Context \(Separate from Simulation Ownership\)/);
  assert.match(html, /RCB \(2024\)/);
  assert.match(html, /PBKS \(2020\)/);
  assert.match(html, /130/);
  assert.match(html, /IPL 2024 Mega Auction/);
});

test("Squad Validation renders distinct green valid state, red blocking errors, and amber warnings without bypass", () => {
  const { summary, validation, selectedRoom, franchises } = buildSamplePayloads();

  const invalidHtml = renderToStaticMarkup(
    React.createElement(SquadReportsPanel, {
      authToken: "jwt-1",
      selectedRoom,
      franchises,
      selectedFranchiseCode: "CSK",
      viewerIdentity: null,
      activeSection: "validation",
      initialState: { summary, validation },
    }),
  );
  assert.match(invalidHtml, /Squad Validation Failed/);
  assert.match(invalidHtml, /Blocking Errors \(1\)/);
  assert.match(invalidHtml, /Squad size \(3\) is below pinned min_squad_size \(18\)/);
  assert.match(invalidHtml, /Advisories &amp; Warnings \(2\)/);
  assert.match(invalidHtml, /Min: 18 · Max: 25/);
  assert.match(invalidHtml, /1 \/ 8/);
  assert.match(invalidHtml, /Refresh Validation/);
  assert.equal(invalidHtml.toLowerCase().includes("bypass"), false);

  const validResult = { ...validation, valid: true, errors: [], warnings: [] };
  const validHtml = renderToStaticMarkup(
    React.createElement(SquadReportsPanel, {
      authToken: "jwt-1",
      selectedRoom,
      franchises,
      selectedFranchiseCode: "CSK",
      viewerIdentity: null,
      activeSection: "validation",
      initialState: { summary: { ...summary, validation: validResult }, validation: validResult },
    }),
  );
  assert.match(validHtml, /Squad Meets All Pinned Rule Constraints/);
  assert.match(validHtml, /border-emerald-400\/40/);
});

test("Purse & Transactions renders full INR Cr summary and read-only transaction history", () => {
  const { summary, purseTransactions, selectedRoom, franchises } = buildSamplePayloads();
  const html = renderToStaticMarkup(
    React.createElement(SquadReportsPanel, {
      authToken: "jwt-1",
      selectedRoom,
      franchises,
      selectedFranchiseCode: "CSK",
      viewerIdentity: null,
      activeSection: "purse",
      initialState: { summary, purseTransactions },
    }),
  );

  assert.match(html, /₹120\.00 Cr/);
  assert.match(html, /-₹18\.00 Cr/);
  assert.match(html, /\+₹4\.00 Cr/);
  assert.match(html, /19\.58%/);
  assert.match(html, /Immutable Purse Ledger \(4 entries\)/);
  assert.match(html, /Initial Purse Allocation/);
  assert.match(html, /Retention Deduction/);
  assert.match(html, /Auction Purchase/);
  assert.match(html, /MS Dhoni/);
  assert.match(html, /Glenn Maxwell/);
  assert.match(html, /Ledger Reconciled/);
});

test("Loading, Empty, Error (401/403), Phase 6.3 Placeholders, and ArenaWorkspace navigation render cleanly", () => {
  const { selectedRoom, franchises, summary } = buildSamplePayloads();

  const loadingHtml = renderToStaticMarkup(
    React.createElement(SquadReportsPanel, {
      authToken: "jwt-1",
      selectedRoom,
      franchises,
      selectedFranchiseCode: "CSK",
      viewerIdentity: null,
      activeSection: "overview",
      initialState: { loading: true },
    }),
  );
  assert.match(loadingHtml, /aria-busy="true"/);

  const emptyRoomHtml = renderToStaticMarkup(
    React.createElement(SquadReportsPanel, {
      authToken: "",
      selectedRoom: null,
      franchises: [],
      selectedFranchiseCode: "",
      viewerIdentity: null,
      activeSection: "overview",
      initialState: {},
    }),
  );
  assert.match(emptyRoomHtml, /No Simulation Room Selected/);

  const emptySearchHtml = renderToStaticMarkup(
    React.createElement(SquadReportsPanel, {
      authToken: "jwt-1",
      selectedRoom,
      franchises,
      selectedFranchiseCode: "CSK",
      viewerIdentity: null,
      activeSection: "squad",
      initialState: {
        summary,
        squad: { summary, total_matching: 0, players: [] },
        filters: { search: "NonExistent", acquisition_type: "all", role: "all", nationality_filter: "all" },
      },
    }),
  );
  assert.match(emptySearchHtml, /No squad players match your current search and filter criteria/);
  assert.match(emptySearchHtml, /Reset Filters/);

  const error403Html = renderToStaticMarkup(
    React.createElement(SquadReportsPanel, {
      authToken: "jwt-1",
      selectedRoom,
      franchises,
      selectedFranchiseCode: "MI",
      viewerIdentity: null,
      activeSection: "purse",
      initialState: { error: classifyApiError(403, "Cross-franchise access blocked") },
    }),
  );
  assert.match(error403Html, /Franchise Access Restricted \(HTTP 403\)/);
  assert.match(error403Html, /Retry/);

  const error401Html = renderToStaticMarkup(
    React.createElement(SquadReportsPanel, {
      authToken: "",
      selectedRoom,
      franchises,
      selectedFranchiseCode: "CSK",
      viewerIdentity: null,
      activeSection: "franchise_report",
      onReturnToAuctionRoom: () => {},
      initialState: { error: classifyApiError(401, "Missing bearer token") },
    }),
  );
  assert.match(error401Html, /Authentication Required \(HTTP 401\)/);
  assert.match(error401Html, /Open Auth Bar/);

  const workspaceHtml = renderToStaticMarkup(React.createElement(ArenaWorkspace));
  assert.match(workspaceHtml, /Live Auction Room/);
  assert.match(workspaceHtml, /Squad Builder/);
  assert.match(workspaceHtml, /Squad Validation/);
  assert.match(workspaceHtml, /Purse Dashboard/);
});

test("Franchise Report and Auction Report sections render full tables, data quality, and export actions", async () => {
  const {
    selectedRoom,
    franchises,
    franchiseSquadReport,
    franchisePurseReport,
    auctionReport,
  } = buildSamplePayloads();

  const franchiseHtml = renderToStaticMarkup(
    React.createElement(SquadReportsPanel, {
      authToken: "jwt-1",
      selectedRoom,
      franchises,
      selectedFranchiseCode: "CSK",
      viewerIdentity: null,
      activeSection: "franchise_report",
      initialState: { franchiseSquadReport, franchisePurseReport },
    }),
  );
  assert.match(franchiseHtml, /Franchise Report — Chennai Super Kings \(CSK\)/);
  assert.match(franchiseHtml, /Export Squad CSV/);
  assert.match(franchiseHtml, /Export Squad PDF/);
  assert.match(franchiseHtml, /Export Purse CSV/);
  assert.match(franchiseHtml, /Export Purse PDF/);
  assert.match(franchiseHtml, /RECONCILED \(4\)/);
  assert.match(franchiseHtml, /Data Quality &amp; Provenance Audit/);
  assert.match(franchiseHtml, /MS Dhoni/);

  const auctionHtml = renderToStaticMarkup(
    React.createElement(SquadReportsPanel, {
      authToken: "jwt-1",
      selectedRoom,
      franchises,
      selectedFranchiseCode: "CSK",
      viewerIdentity: null,
      activeSection: "auction_report",
      initialState: { auctionReport },
    }),
  );
  assert.match(auctionHtml, /Auction Room Summary — Fiery Auction Room \(FIERY-01\)/);
  assert.match(auctionHtml, /Export Auction Results CSV/);
  assert.match(auctionHtml, /Export Franchise Summary CSV/);
  assert.match(auctionHtml, /Export Auction PDF/);
  assert.match(auctionHtml, /Sold 2 · Unsold 1/);
  assert.match(auctionHtml, /Pending Unopened Bowler/);
  assert.match(auctionHtml, /4 \/ 1/);

  // Empty & Failed export state check (never displays success on failed export)
  const failedExportHtml = renderToStaticMarkup(
    React.createElement(SquadReportsPanel, {
      authToken: "jwt-1",
      selectedRoom,
      franchises,
      selectedFranchiseCode: "CSK",
      viewerIdentity: null,
      activeSection: "franchise_report",
      initialState: {
        franchiseSquadReport: { ...franchiseSquadReport, players: [] },
        franchisePurseReport,
        exportBusyKey: "franchise_squad_pdf",
        exportError: classifyApiError(403, "Export denied"),
        exportSuccess: "Should stay suppressed",
      },
    }),
  );
  assert.match(failedExportHtml, /Export Failed \(HTTP 403\): Export denied/);
  assert.match(failedExportHtml, /Exporting\.\.\./);
  assert.equal(failedExportHtml.includes("Should stay suppressed"), false);

  // API client report fetches + CSV/PDF binary download & 401/403 failure check
  const calls = [];
  const sampleCsv = "room_code,full_name\r\nFIERY-01,MS Dhoni\r\n";
  const fakeFetch = async (url, init) => {
    calls.push({ url: String(url), headers: init?.headers ?? {} });
    if (String(url).endsWith(".pdf")) {
      return new Response(new Uint8Array([0x25, 0x50, 0x44, 0x46, 0x2d]), {
        status: 200,
        headers: {
          "Content-Type": "application/pdf",
          "Content-Disposition": 'attachment; filename="arena-csk-squad.pdf"',
        },
      });
    }
    if (String(url).endsWith(".csv")) {
      return new Response(sampleCsv, {
        status: 200,
        headers: {
          "Content-Type": "text/csv; charset=utf-8",
          "Content-Disposition": 'attachment; filename="arena-csk-squad.csv"',
        },
      });
    }
    return new Response(JSON.stringify({ ok: true }), { status: 200 });
  };

  await fetchFranchiseSquadReport({
    apiBase: "http://api.local",
    authToken: "jwt-r",
    roomId: "room-1",
    franchiseCode: "CSK",
    fetchImpl: fakeFetch,
  });
  await fetchFranchisePurseReport({
    apiBase: "http://api.local",
    authToken: "jwt-r",
    roomId: "room-1",
    franchiseCode: "CSK",
    fetchImpl: fakeFetch,
  });
  await fetchAuctionWideReport({
    apiBase: "http://api.local",
    authToken: "jwt-r",
    roomId: "room-1",
    fetchImpl: fakeFetch,
  });
  const csvDl = await downloadReportFile({
    kind: "franchise_squad_csv",
    apiBase: "http://api.local",
    authToken: "jwt-r",
    roomId: "room-1",
    franchiseCode: "CSK",
    fetchImpl: fakeFetch,
    triggerBrowserSave: false,
  });
  const pdfDl = await downloadReportFile({
    kind: "auction_pdf",
    apiBase: "http://api.local",
    authToken: "jwt-r",
    roomId: "room-1",
    fetchImpl: fakeFetch,
    triggerBrowserSave: false,
  });

  assert.equal(csvDl.filename, "arena-csk-squad.csv");
  assert.equal(pdfDl.filename, "arena-csk-squad.pdf");
  assert.equal(pdfDl.contentType, "application/pdf");
  assert.equal(calls.length, 5);
  assert.equal(
    buildReportExportUrl("auction_franchises_csv", { apiBase: "http://api.local", roomId: "r1" }).url,
    "http://api.local/api/v1/simulation-rooms/r1/reports/auction-franchises.csv",
  );
  assert.equal(extractFilenameFromDisposition('attachment; filename="rep.pdf"', "d.pdf"), "rep.pdf");

  await assert.rejects(
    () =>
      downloadReportFile({
        kind: "franchise_purse_pdf",
        apiBase: "http://api.local",
        authToken: "",
        roomId: "room-1",
        franchiseCode: "CSK",
        fetchImpl: async () => new Response(JSON.stringify({ detail: "Missing JWT" }), { status: 401 }),
        triggerBrowserSave: false,
      }),
    (err) => err instanceof SquadApiError && err.status === 401 && err.kind === "unauthorized",
  );
});

test("Phase 6.4 realtime invalidation mapping enforces exact event-to-dashboard separation", () => {
  // BID_ACCEPTED updates live_auction and timer ONLY; never squad or purse
  const bidPlan = mapRealtimeEventToInvalidations(
    { event_type: "BID_ACCEPTED", payload: { metadata: { franchise_code: "CSK", bid_amount_inr: 50_000_000 } } },
    "CSK",
  );
  assert.equal(bidPlan.scopes.has("live_auction"), true);
  assert.equal(bidPlan.scopes.has("timer"), true);
  assert.equal(bidPlan.scopes.has("purse"), false);
  assert.equal(bidPlan.scopes.has("squad"), false);
  assert.equal(bidPlan.scopes.has("validation"), false);

  // BID_REJECTED never invalidates any dashboard section
  const rejPlan = mapRealtimeEventToInvalidations({ event_type: "BID_REJECTED" }, "CSK");
  assert.equal(rejPlan.scopes.size, 0);

  // RETENTION_APPLIED / RETENTION_RELEASED invalidate franchise + auction reports
  const retPlan = mapRealtimeEventToInvalidations(
    { event_type: "RETENTION_APPLIED", payload: { metadata: { franchise_code: "CSK" } } },
    "CSK",
  );
  assert.equal(retPlan.affectsActiveFranchise, true);
  assert.equal(retPlan.scopes.has("squad"), true);
  assert.equal(retPlan.scopes.has("purse"), true);
  assert.equal(retPlan.scopes.has("transactions"), true);
  assert.equal(retPlan.scopes.has("franchise_report"), true);
  assert.equal(retPlan.scopes.has("auction_report"), true);

  // Cross-franchise LOT_SOLD (MI wins) keeps CSK franchise unaffected but invalidates auction_report
  const otherSold = mapRealtimeEventToInvalidations(
    { event_type: "LOT_SOLD", payload: { metadata: { winning_franchise_code: "MI" } } },
    "CSK",
  );
  assert.equal(otherSold.affectsActiveFranchise, false);
  assert.equal(otherSold.scopes.has("auction_report"), true);

  // Matching franchise LOT_SOLD invalidates CSK squad, validation, purse, transactions & reports
  const cskSold = mapRealtimeEventToInvalidations(
    { event_type: "LOT_SOLD", payload: { metadata: { winning_franchise_code: "CSK" } } },
    "CSK",
  );
  assert.equal(cskSold.affectsActiveFranchise, true);
  assert.equal(cskSold.scopes.has("purse"), true);
  assert.equal(cskSold.scopes.has("squad"), true);

  // LOT_UNSOLD / LOT_WITHDRAWN / LOT_RECOVERED update auction_report & live_auction ONLY
  for (const evType of ["LOT_UNSOLD", "LOT_WITHDRAWN", "LOT_RECOVERED"]) {
    const p = mapRealtimeEventToInvalidations({ event_type: evType }, "CSK");
    assert.equal(p.scopes.has("auction_report"), true);
    assert.equal(p.scopes.has("purse"), false);
    assert.equal(p.scopes.has("squad"), false);
  }

  // TIMER_UPDATED updates timer ONLY
  const timerPlan = mapRealtimeEventToInvalidations({ event_type: "TIMER_UPDATED" }, "CSK");
  assert.deepEqual(Array.from(timerPlan.scopes), ["timer"]);

  // AUCTION_COMPLETED / AUCTION_CANCELLED invalidate full room & franchise dashboards
  const completedPlan = mapRealtimeEventToInvalidations({ event_type: "AUCTION_COMPLETED" }, "CSK");
  assert.equal(completedPlan.affectsActiveFranchise, true);
  assert.equal(completedPlan.scopes.has("auction_report"), true);
  assert.equal(completedPlan.scopes.has("franchise_report"), true);
});

test("Phase 6.4 bounded deduplication, out-of-order rejection, gap detection, coordinator debounce & sync-status", async () => {
  // Bounded Set eviction
  const seen = new Set();
  for (let i = 0; i < 10; i++) {
    rememberBoundedEventId(seen, `ev-${i}`, 5);
  }
  assert.equal(seen.size, 5);
  assert.equal(seen.has("ev-0"), false);
  assert.equal(seen.has("ev-9"), true);

  // Sequence rules including enforceZeroGap
  const envGapFromZero = {
    room_id: "r1",
    event_id: "e-2",
    event_type: "RETENTION_APPLIED",
    sequence_number: 2,
    is_ephemeral: false,
    server_timestamp: "2026-11-27T10:00:00Z",
    payload: {},
  };
  assert.deepEqual(
    evaluateRealtimeSequence(envGapFromZero, seen, 0, { enforceZeroGap: true }),
    { status: "gap_detected", gapFrom: 1, gapTo: 2 },
  );
  assert.equal(
    evaluateRealtimeSequence({ ...envGapFromZero, sequence_number: 1, event_id: "ev-9" }, seen, 5).status,
    "ignore_duplicate",
  );
  assert.equal(
    evaluateRealtimeSequence({ ...envGapFromZero, sequence_number: 4, event_id: "fresh-stale" }, seen, 5).status,
    "ignore_stale",
  );
  assert.equal(advanceMonotonicSequence(5, 3), 5);

  // Coordinator coalesces burst invalidations and bumps epoch cleanly on resetContext
  const executedBatches = [];
  const seenEpochs = [];
  const coordinator = createRefreshCoordinator(
    async (scopes, epoch) => {
      seenEpochs.push(epoch);
      executedBatches.push(Array.from(scopes).sort());
    },
    { debounceMs: 20 },
  );
  coordinator.schedule(["squad"]);
  coordinator.schedule(["purse", "validation"]);
  await new Promise((r) => setTimeout(r, 60));
  assert.equal(executedBatches.length, 1);
  assert.deepEqual(executedBatches[0], ["purse", "squad", "validation"]);
  const nextEpoch = coordinator.resetContext();
  assert.equal(nextEpoch, 1);
  coordinator.dispose();

  // fetchRoomSyncStatus serializes since_sequence cleanly
  let requestedUrl = "";
  const syncRes = await fetchRoomSyncStatus({
    apiBase: "http://api.local",
    authToken: "jwt-1",
    roomId: "room-1",
    sinceSequence: 12,
    fetchImpl: async (url) => {
      requestedUrl = String(url);
      return new Response(
        JSON.stringify({
          room_id: "room-1",
          room_status: "LIVE",
          retentions_locked: true,
          latest_sequence: 12,
          missed_events: [],
          snapshot_required: false,
          server_timestamp: "2026-11-27T10:05:00Z",
        }),
        { status: 200 },
      );
    },
  });
  assert.equal(requestedUrl, "http://api.local/api/v1/simulation-rooms/room-1/sync-status?since_sequence=12");
  assert.equal(syncRes.snapshot_required, false);
});

test("Phase 6.4 connection status UI, preserved data during background refresh & single-WebSocket architecture", () => {
  const { summary, validation, selectedRoom, franchises } = buildSamplePayloads();

  // Synchronizing badge & non-flashing confirmed table preserved during refreshing=true
  const syncingHtml = renderToStaticMarkup(
    React.createElement(SquadReportsPanel, {
      authToken: "jwt-1",
      selectedRoom,
      franchises,
      selectedFranchiseCode: "CSK",
      viewerIdentity: null,
      activeSection: "overview",
      initialState: {
        summary,
        validation,
        refreshing: true,
        realtimeSync: {
          wsState: "CONNECTED",
          syncPhase: "synchronizing",
          isSynchronizing: true,
          isStale: false,
          lastSnapshotAt: "2026-11-27T10:00:00Z",
          syncError: null,
          lastSignal: null,
        },
      },
    }),
  );
  assert.match(syncingHtml, /Synchronizing dashboard\.\.\./);
  assert.match(syncingHtml, /Chennai Super Kings \(CSK\)/);
  assert.equal(syncingHtml.includes('aria-busy="true"'), false);

  // Stale & Reconcile Now fallback button + Reconnecting / Offline indicators
  const staleHtml = renderToStaticMarkup(
    React.createElement(SquadReportsPanel, {
      authToken: "jwt-1",
      selectedRoom,
      franchises,
      selectedFranchiseCode: "CSK",
      viewerIdentity: null,
      activeSection: "overview",
      initialState: {
        summary,
        validation,
        realtimeSync: {
          wsState: "RECONNECTING",
          syncPhase: "reconnecting",
          isSynchronizing: false,
          isStale: true,
          lastSnapshotAt: null,
          syncError: "Sync sequence check timed out.",
          lastSignal: null,
          onReconcileNow: () => {},
        },
      },
    }),
  );
  assert.match(staleHtml, /Reconnecting/);
  assert.match(staleHtml, /Sync sequence check timed out\./);
  assert.match(staleHtml, /Reconcile Now/);

  // Single WebSocket architecture check: SquadReportsPanel and ArenaWorkspace never instantiate WebSocket directly
  const squadSrc = fs.readFileSync(path.join(FRONTEND_ROOT, "app/components/SquadReportsPanel.tsx"), "utf8");
  const workspaceSrc = fs.readFileSync(path.join(FRONTEND_ROOT, "app/components/ArenaWorkspace.tsx"), "utf8");
  const roomSrc = fs.readFileSync(path.join(FRONTEND_ROOT, "app/components/AuctionRoomPanel.tsx"), "utf8");
  assert.equal(squadSrc.includes("new WebSocket"), false);
  assert.equal(workspaceSrc.includes("new WebSocket"), false);
  assert.equal(roomSrc.includes("new WebSocket"), true);
  assert.match(workspaceSrc, /visibilitychange/);
  assert.match(workspaceSrc, /25_000/);
});

test("Phase 6.5 UX polish: Back/Forward view URL sync, empty-room guidance, session reset & accessibility", () => {
  assert.equal(parseWorkspaceViewParam(""), "auction");
  assert.equal(parseWorkspaceViewParam("?view=overview"), "overview");
  assert.equal(parseWorkspaceViewParam("?view=validation"), "validation");
  assert.equal(parseWorkspaceViewParam("?view=purse"), "purse");
  assert.equal(parseWorkspaceViewParam("?view=franchise_report"), "franchise_report");
  assert.equal(parseWorkspaceViewParam("?view=auction_report"), "auction_report");
  assert.equal(parseWorkspaceViewParam("?view=invalid_view"), "auction");

  const workspaceHtml = renderToStaticMarkup(React.createElement(ArenaWorkspace));
  assert.match(workspaceHtml, /aria-label="Workspace Views"/);
  assert.match(workspaceHtml, /No simulation rooms loaded yet/);
  assert.match(workspaceHtml, /Join Room by UUID/);
  assert.match(workspaceHtml, /aria-label="Verified Bearer JWT \(Supabase Auth\)"/);
  assert.match(workspaceHtml, /aria-label="Room Code"/);

  const auctionRoomSrc = fs.readFileSync(
    path.join(FRONTEND_ROOT, "app/components/AuctionRoomPanel.tsx"),
    "utf8",
  );
  assert.match(auctionRoomSrc, /Sign Out \/ Clear Session/);
  assert.match(auctionRoomSrc, /Pre-Lock Retentions/);
  assert.match(auctionRoomSrc, /Release Retention/);
  assert.match(auctionRoomSrc, /Controller Member/);
  assert.match(auctionRoomSrc, /formatInrCroresSymbol/);
  assert.equal(auctionRoomSrc.includes("INR ${(amount"), false);

  const modeHtml = renderToStaticMarkup(React.createElement(ModeExplorer));
  assert.match(modeHtml, /Vintage Mode/);
  assert.match(modeHtml, /Fiery Mode/);
  assert.match(modeHtml, /aria-pressed="true"/);

  const modeExplorerSrc = fs.readFileSync(
    path.join(FRONTEND_ROOT, "app/components/ModeExplorer.tsx"),
    "utf8",
  );
  assert.match(modeExplorerSrc, /aria-label="Search players in mode pool"/);
  assert.match(modeExplorerSrc, /aria-label="Filter mode pool by auction status"/);
  assert.match(modeExplorerSrc, /Clear mode filters/);

  const rulesHtml = renderToStaticMarkup(React.createElement(RulesPanel));
  assert.match(rulesHtml, /Create custom rule version/);

  const rulesSrc = fs.readFileSync(
    path.join(FRONTEND_ROOT, "app/components/RulesPanel.tsx"),
    "utf8",
  );
  assert.match(rulesSrc, /htmlFor="rule-season-select"/);
  assert.match(rulesSrc, /role="alert"/);
  assert.match(rulesSrc, /Retry/);

  const pageSrc = fs.readFileSync(path.join(FRONTEND_ROOT, "app/page.tsx"), "utf8");
  assert.match(pageSrc, /overflow-x-hidden/);
  assert.equal(pageSrc.includes('className="min-h-screen overflow-hidden"'), false);
});

test("Phase 6.6 AI Auction Analysis UI, leaderboard, ties, states, comparison & WS sync", async () => {
  assert.equal(parseWorkspaceViewParam("?view=analysis"), "analysis");

  // 1. WS event mapping covers AUCTION_ANALYSIS_* without duplicate WS instantiation
  const startedPlan = mapRealtimeEventToInvalidations(
    { event_type: "AUCTION_ANALYSIS_STARTED" },
    "MI",
  );
  assert.equal(startedPlan.scopes.has("auction_analysis"), true);
  assert.equal(startedPlan.affectsActiveFranchise, true);

  const completedPlan = mapRealtimeEventToInvalidations(
    { event_type: "AUCTION_ANALYSIS_COMPLETED" },
    "MI",
  );
  assert.equal(completedPlan.scopes.has("auction_analysis"), true);
  assert.equal(completedPlan.scopes.has("room_metadata"), true);

  const analysisSrc = fs.readFileSync(
    path.join(FRONTEND_ROOT, "app/components/AuctionAnalysisPanel.tsx"),
    "utf8",
  );
  assert.equal(analysisSrc.includes("new WebSocket"), false);

  const { selectedRoom } = buildSamplePayloads();
  const completedRoom = { ...selectedRoom, status: "COMPLETED" };

  const makeCategories = (baseScore) =>
    Object.fromEntries(
      CATEGORY_ORDER.map((k, idx) => [
        k,
        {
          key: k,
          label: `Category ${k}`,
          score: baseScore - idx * 0.25,
          max_weight: k === "squad_composition" || k === "bowling_strength" ? 20 : k === "batting_strength" ? 15 : k === "wicketkeeper_coverage" ? 5 : 10,
          coverage_ratio: 1,
          confidence: "HIGH",
          notes: [`Verified metric note for ${k}`],
        },
      ]),
    );

  const sampleCompleteData = {
    analysis_available: true,
    mode_code: "fiery",
    mode_display_name: "Fiery Mode (2018–2027)",
    rule_profile_name: "IPL Fiery Rules",
    rule_profile_version: 1,
    run: {
      id: "run-1",
      room_id: completedRoom.id,
      room_code: completedRoom.room_code,
      room_status: "COMPLETED",
      scoring_profile_version: 1,
      scoring_profile_name: "default_balanced_ipl_v1",
      scoring_weights: { squad_composition: 20, batting_strength: 15, bowling_strength: 20, all_rounder_balance: 10, wicketkeeper_coverage: 5, overseas_balance: 10, squad_depth: 10, purse_utilization: 10 },
      analysis_version: 1,
      status: "COMPLETED",
      ai_overall_status: "PARTIAL",
      tie_breaker_policy: "deterministic_score_desc,shared_rank_on_tie",
      triggered_at: "2026-11-27T15:00:00Z",
      started_at: "2026-11-27T15:00:01Z",
      completed_at: "2026-11-27T15:00:05Z",
      failure_reason: null,
    },
    leaderboard: [
      {
        final_rank: 1,
        is_tied: false,
        franchise: { id: "fr-mi", code: "MI", name: "Mumbai Indians", short_name: "MI", is_custom: false, status: "active" },
        deterministic_score: "88.50",
        rule_compliant: true,
        squad_size: 18,
        overseas_count: 6,
        retained_count: 3,
        auction_purchased_count: 14,
        rtm_purchased_count: 1,
        remaining_purse_inr: 120_000_000,
        total_spent_inr: 1_080_000_000,
        category_scores: makeCategories(10),
        data_coverage: {
          total_players: 18,
          verified_roles_count: 18,
          verified_nationalities_count: 18,
          players_with_season_stats_count: 15,
          role_coverage_pct: "100.00",
          nationality_coverage_pct: "100.00",
          stats_coverage_pct: "83.33",
          limitations: ["Historical stats missing for 3 uncapped squad members."],
        },
        ai_status: "COMPLETED",
        ai_model: "gemini-2.5-flash",
        ai_error: null,
        ai_analysis: {
          overall_assessment: "MI assembled a balanced championship roster.",
          key_strengths: ["Strong bowling variety", "Disciplined retention spine"],
          key_weaknesses: ["Thin backup keeping"],
          batting_assessment: "Explosive top 5.",
          bowling_assessment: "Effective powerplay and death options.",
          squad_balance_assessment: "Well-covered all-rounder depth.",
          auction_strategy_assessment: "Smart RTM timing.",
          purse_utilization_assessment: "Efficient ₹108 Cr spend.",
          improvement_recommendations: ["Add backup keeper"],
          ranking_explanation: "Ranked #1 on overall balance.",
        },
      },
      {
        final_rank: 2,
        is_tied: true,
        franchise: { id: "fr-csk", code: "CSK", name: "Chennai Super Kings", short_name: "CSK", is_custom: false, status: "active" },
        deterministic_score: "76.00",
        rule_compliant: true,
        squad_size: 18,
        overseas_count: 5,
        retained_count: 2,
        auction_purchased_count: 16,
        rtm_purchased_count: 0,
        remaining_purse_inr: 150_000_000,
        total_spent_inr: 1_050_000_000,
        category_scores: makeCategories(8),
        data_coverage: {
          total_players: 18,
          verified_roles_count: 18,
          verified_nationalities_count: 18,
          players_with_season_stats_count: 10,
          role_coverage_pct: "100.00",
          nationality_coverage_pct: "100.00",
          stats_coverage_pct: "55.56",
          limitations: [],
        },
        ai_status: "UNAVAILABLE",
        ai_model: null,
        ai_error: "Gemini API key not configured.",
        ai_analysis: null,
      },
    ],
    analyses: [],
    notice: null,
  };

  // Completed leaderboard, My Team Analysis, comparison, and AI narrative render cleanly
  const readyHtml = renderToStaticMarkup(
    React.createElement(AuctionAnalysisPanel, {
      authToken: "jwt-mi",
      selectedRoom: completedRoom,
      selectedFranchiseCode: "MI",
      viewerIdentity: { user_id: "u-mi", member_role: "participant", franchise_code: "MI" },
      lastSequence: 42,
      initialState: { completeData: sampleCompleteData, selectedFranchiseCode: "MI", compareFranchiseCode: "CSK" },
    }),
  );
  assert.match(readyHtml, /Final Team Leaderboard/);
  assert.match(readyHtml, /My Team Analysis \(MI\)/);
  assert.match(readyHtml, /88\.50/);
  assert.match(readyHtml, /Tied/);
  assert.match(readyHtml, /MI assembled a balanced championship roster\./);
  assert.match(readyHtml, /Head-to-Head Category Comparison/);
  assert.match(readyHtml, /Data Coverage &amp; Limitations/);

  // Unavailable AI state renders deterministic metrics cleanly without leaking keys/secrets
  const unavailableHtml = renderToStaticMarkup(
    React.createElement(AuctionAnalysisPanel, {
      authToken: "jwt-csk",
      selectedRoom: completedRoom,
      selectedFranchiseCode: "CSK",
      viewerIdentity: { user_id: "u-csk", member_role: "participant", franchise_code: "CSK" },
      initialState: { completeData: sampleCompleteData, selectedFranchiseCode: "CSK" },
    }),
  );
  assert.match(unavailableHtml, /AI Narrative Analysis Unavailable/);
  assert.match(unavailableHtml, /76\.00/);
  assert.equal(unavailableHtml.includes("GEMINI_API_KEY"), false);

  // Pending state displays loading UI without misleading scores
  const pendingHtml = renderToStaticMarkup(
    React.createElement(AuctionAnalysisPanel, {
      authToken: "jwt-mi",
      selectedRoom: completedRoom,
      selectedFranchiseCode: "MI",
      viewerIdentity: null,
      initialState: {
        completeData: { ...sampleCompleteData, analysis_available: false, leaderboard: [], run: { ...sampleCompleteData.run, status: "PENDING" } },
      },
    }),
  );
  assert.match(pendingHtml, /Analyzing Completed Auction Squads\.\.\./);
  assert.equal(pendingHtml.includes("88.50"), false);

  // API client URL & auth headers check
  const seenUrls = [];
  const fakeFetch = async (url) => {
    seenUrls.push(String(url));
    return new Response(JSON.stringify({ ok: true }), { status: 200 });
  };
  await fetchAuctionAnalysisLeaderboard({ apiBase: "http://api.local", authToken: "t1", roomId: "r1", fetchImpl: fakeFetch });
  await fetchCompleteAuctionAnalysis({ apiBase: "http://api.local", authToken: "t1", roomId: "r1", fetchImpl: fakeFetch });
  await fetchFranchiseAnalysisDetail({ apiBase: "http://api.local", authToken: "t1", roomId: "r1", franchiseCode: "mi", fetchImpl: fakeFetch });
  await retryAuctionAnalysis({ apiBase: "http://api.local", authToken: "t1", roomId: "r1", forceNewVersion: true, fetchImpl: fakeFetch });
  assert.deepEqual(seenUrls, [
    "http://api.local/api/v1/simulation-rooms/r1/analysis/leaderboard",
    "http://api.local/api/v1/simulation-rooms/r1/analysis",
    "http://api.local/api/v1/simulation-rooms/r1/analysis/franchises/MI",
    "http://api.local/api/v1/simulation-rooms/r1/analysis/retry?force_new_version=true",
  ]);
  assert.equal(describeAiStatusBadge("COMPLETED").label, "AI Analysis Completed");
  assert.equal(describeAiStatusBadge("PENDING").label, "Deterministic Ready · AI Pending");
  assert.equal(describeAiStatusBadge("UNAVAILABLE").label, "Deterministic Ready · AI Unavailable");
});

test("Phase 6.8 Scoring V2 UI renders profile identification, overall/role/stats/nat coverage, and insufficient evidence notice", async () => {
  const { selectedRoom } = buildSamplePayloads();
  const completedRoom = { ...selectedRoom, status: "COMPLETED" };
  const makeCats = () =>
    Object.fromEntries(
      CATEGORY_ORDER.map((k) => [
        k,
        {
          key: k,
          label: `Category ${k}`,
          score: 7.5,
          max_weight: 10,
          coverage_ratio: 0.4,
          confidence: "MODERATE",
          notes: ["Coverage adjusted cleanly."],
        },
      ]),
    );
  const v2Payload = {
    analysis_available: true,
    mode_code: "fiery",
    mode_display_name: "Fiery Mode",
    rule_profile_name: "IPL 2025 Simulation",
    rule_profile_version: 2,
    notice: null,
    run: {
      id: "run-v2",
      room_id: completedRoom.id,
      room_code: completedRoom.room_code,
      room_status: "COMPLETED",
      scoring_profile_version: 2,
      scoring_profile_name: "default_balanced_ipl_v2",
      scoring_weights: {
        squad_composition: 20,
        batting_strength: 15,
        bowling_strength: 20,
        all_rounder_balance: 10,
        wicketkeeper_coverage: 5,
        overseas_balance: 10,
        squad_depth: 10,
        purse_utilization: 10,
      },
      analysis_version: 2,
      status: "COMPLETED",
      ai_overall_status: "COMPLETED",
      tie_breaker_policy: "deterministic_score_desc,shared_rank_on_tie",
      triggered_at: "2026-12-02T09:00:00Z",
      started_at: "2026-12-02T09:00:01Z",
      completed_at: "2026-12-02T09:00:03Z",
      failure_reason: null,
    },
    leaderboard: [
      {
        final_rank: 1,
        is_tied: false,
        franchise: { id: "fr-csk", code: "CSK", name: "Chennai Super Kings", short_name: "CSK", is_custom: false, status: "active" },
        deterministic_score: "84.20",
        rule_compliant: false,
        squad_size: 18,
        overseas_count: 5,
        retained_count: 2,
        auction_purchased_count: 15,
        rtm_purchased_count: 1,
        remaining_purse_inr: 120000000,
        total_spent_inr: 1080000000,
        category_scores: makeCats(),
        data_coverage: {
          total_players: 18,
          verified_roles_count: 12,
          verified_nationalities_count: 10,
          players_with_season_stats_count: 6,
          role_coverage_pct: "66.67",
          nationality_coverage_pct: "55.56",
          stats_coverage_pct: "33.33",
          overall_coverage_pct: "52.78",
          confidence_tier: "LIMITED",
          evidence_sufficient: false,
          limitations: ["Player role unverified for 6 squad member(s); conservative 0.30 pro-rated allocation applied without fabricating roles."],
        },
        ai_status: "COMPLETED",
        ai_model: "gemini-3.1-flash-lite",
        ai_error: null,
        ai_analysis: {
          overall_assessment: "CSK assembled a competitive squad with conservative uncertainty disclosure.",
          key_strengths: ["Strong top-order depth"],
          key_weaknesses: ["Lower stats verification rate"],
          batting_assessment: "Balanced scoring options.",
          bowling_assessment: "Varied pace and spin mix.",
          squad_balance_assessment: "Solid all-round composition.",
          auction_strategy_assessment: "Disciplined mid-round value.",
          purse_utilization_assessment: "90% purse deployed cleanly.",
          improvement_recommendations: ["Prioritize verified death bowling cover."],
          ranking_explanation: "Rank #1 by authoritative 84.20 deterministic V2 score.",
        },
      },
    ],
    analyses: [],
  };

  const html = renderToStaticMarkup(
    React.createElement(AuctionAnalysisPanel, {
      authToken: "jwt-csk",
      selectedRoom: completedRoom,
      selectedFranchiseCode: "CSK",
      viewerIdentity: { user_id: "u-csk", member_role: "participant", franchise_code: "CSK" },
      initialState: { completeData: v2Payload, selectedFranchiseCode: "CSK" },
    }),
  );
  assert.match(html, /default_balanced_ipl_v2 \(v2\)/);
  assert.match(html, /V2 Methodology:/);
  assert.match(html, /Data Cov: 52\.78% · Role 66\.67% · Stats 33\.33% · Nat 55\.56%/);
  assert.match(html, /Confidence: LIMITED/);
  assert.match(html, /Incomplete or sparse squad evidence/);

  const seenRetryUrls = [];
  await retryAuctionAnalysis({
    apiBase: "http://api.local",
    authToken: "t2",
    roomId: "r2",
    forceNewVersion: true,
    scoringProfileName: "default_balanced_ipl_v2",
    scoringProfileVersion: 2,
    fetchImpl: async (url) => {
      seenRetryUrls.push(String(url));
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    },
  });
  assert.equal(
    seenRetryUrls[0],
    "http://api.local/api/v1/simulation-rooms/r2/analysis/retry?force_new_version=true&scoring_profile_name=default_balanced_ipl_v2&scoring_profile_version=2",
  );
});
