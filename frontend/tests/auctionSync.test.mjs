import assert from "node:assert/strict";
import test from "node:test";
import {
  advanceMonotonicSequence,
  deduplicatePresence,
  evaluateRealtimeSequence,
  reconcilePresenceUpdate,
  reconcileSnapshotLots,
} from "../app/lib/auctionSync.ts";

test("reconcileSnapshotLots preserves SOLD and WITHDRAWN states instead of fabricating UNSOLD", () => {
  const prevLots = [
    {
      id: "lot-1",
      sequence_number: 1,
      pool_origin: "historical_mode_pool",
      historical_base_price_verified: true,
      provenance_label: "historical_verified_base_price",
      is_overseas: false,
      player_role: "batter",
      base_price_inr: 20_000_000,
      current_highest_bid_inr: 50_000_000,
      min_next_bid_inr: 55_000_000,
      lot_status: "OPEN",
      bid_count: 3,
      sold_price_inr: null,
      timer_deadline_at: "2026-11-27T10:00:00Z",
      paused_remaining_ms: null,
      player: null,
      current_highest_franchise: { code: "CSK", name: "CSK" },
      winning_franchise: null,
    },
    {
      id: "lot-2",
      sequence_number: 2,
      pool_origin: "historical_mode_pool",
      historical_base_price_verified: true,
      provenance_label: "historical_verified_base_price",
      is_overseas: false,
      player_role: "bowler",
      base_price_inr: 10_000_000,
      current_highest_bid_inr: null,
      min_next_bid_inr: 10_000_000,
      lot_status: "PAUSED",
      bid_count: 0,
      sold_price_inr: null,
      timer_deadline_at: null,
      paused_remaining_ms: 15000,
      player: null,
      current_highest_franchise: null,
      winning_franchise: null,
    },
  ];

  const soldLot = { ...prevLots[0], lot_status: "SOLD", sold_price_inr: 50_000_000 };
  const res = reconcileSnapshotLots(prevLots, {
    room: {
      id: "room-1",
      room_code: "R1",
      name: "Room",
      status: "CANCELLED",
      is_private: false,
      retentions_locked: true,
      timer_duration_seconds: 30,
      mode: null,
      rule_profile: { id: "rp", name: "Fiery", version: 1, status: "published" },
    },
    active_lot: null,
    active_lot_bids: [],
    franchises: [
      {
        franchise: { code: "CSK", name: "CSK" },
        initial_purse_inr: 1_200_000_000,
        remaining_purse_inr: 1_150_000_000,
        spent_inr: 50_000_000,
        ledger_reconciled: true,
        retentions_used: 0,
        squad_size: 1,
        overseas_count: 0,
        acquired_lots: [soldLot],
      },
    ],
    latest_sequence: 12,
    missed_events: [
      {
        id: "ev-cancel",
        sequence_number: 12,
        event_type: "AUCTION_CANCELLED",
        from_state: "PAUSED",
        to_state: "CANCELLED",
        reason: "Cancelled",
        created_at: "2026-11-27T10:01:00Z",
        metadata_json: { lot_id: "lot-2" },
      },
    ],
    snapshot_required: false,
    server_timestamp: "2026-11-27T10:01:00Z",
    presence: [],
  });

  assert.equal(res.lots[0].lot_status, "SOLD");
  assert.equal(res.lots[0].sold_price_inr, 50_000_000);
  assert.equal(res.lots[1].lot_status, "WITHDRAWN");
  assert.equal(res.needsLotsRefresh, false);
});

test("reconcilePresenceUpdate applies deltas without clobbering sibling node users and deduplicates", () => {
  const initial = deduplicatePresence([
    {
      user_id: "csk-owner",
      member_role: "participant",
      franchise_code: "CSK",
      connection_count: 1,
      connected_at: "2026-11-27T10:00:00Z",
    },
    {
      user_id: "csk-owner",
      member_role: "participant",
      franchise_code: "CSK",
      connection_count: 2,
      connected_at: "2026-11-27T10:00:00Z",
    },
  ]);
  assert.equal(initial.length, 1);
  assert.equal(initial[0].connection_count, 2);

  // Local-only fallback delta join preserves csk-owner while adding mi-owner
  const afterJoin = reconcilePresenceUpdate(initial, {
    presence_source: "local_only",
    action: "joined",
    delta_user: {
      user_id: "mi-owner",
      member_role: "participant",
      franchise_code: "MI",
    },
  });
  assert.equal(afterJoin.length, 2);

  // Verified distributed snapshot replaces cleanly
  const afterDistributed = reconcilePresenceUpdate(afterJoin, {
    presence_source: "distributed_redis",
    presence: [
      ...afterJoin,
      {
        user_id: "rcb-owner",
        member_role: "participant",
        franchise_code: "RCB",
        connection_count: 1,
        connected_at: "2026-11-27T10:00:05Z",
      },
    ],
  });
  assert.equal(afterDistributed.length, 3);
});

test("evaluateRealtimeSequence and advanceMonotonicSequence block regression, duplicates, and catch gaps", () => {
  assert.equal(advanceMonotonicSequence(15, 11), 15);
  assert.equal(advanceMonotonicSequence(15, 18), 18);

  const seen = new Set(["ev-1", "ev-2"]);
  assert.equal(
    evaluateRealtimeSequence(
      {
        room_id: "r",
        event_id: "ev-2",
        event_type: "BID_ACCEPTED",
        sequence_number: 5,
        is_ephemeral: false,
        server_timestamp: "2026-11-27T10:00:00Z",
        payload: {},
      },
      seen,
      5,
    ).status,
    "ignore_duplicate",
  );
  assert.equal(
    evaluateRealtimeSequence(
      {
        room_id: "r",
        event_id: "ev-old",
        event_type: "BID_ACCEPTED",
        sequence_number: 4,
        is_ephemeral: false,
        server_timestamp: "2026-11-27T10:00:00Z",
        payload: {},
      },
      seen,
      5,
    ).status,
    "ignore_stale",
  );
  const gap = evaluateRealtimeSequence(
    {
      room_id: "r",
      event_id: "ev-7",
      event_type: "BID_ACCEPTED",
      sequence_number: 7,
      is_ephemeral: false,
      server_timestamp: "2026-11-27T10:00:00Z",
      payload: {},
    },
    seen,
    5,
  );
  assert.deepEqual(gap, { status: "gap_detected", gapFrom: 6, gapTo: 7 });
});
