export interface FranchiseItem {
  code: string;
  name: string;
}

export interface AuctionLotItem {
  id: string;
  sequence_number: number;
  pool_origin: string;
  historical_base_price_verified: boolean;
  provenance_label: string;
  is_overseas: boolean;
  player_role: string | null;
  base_price_inr: number;
  current_highest_bid_inr: number | null;
  min_next_bid_inr: number | null;
  lot_status: string;
  bid_count: number;
  sold_price_inr: number | null;
  timer_deadline_at: string | null;
  paused_remaining_ms: number | null;
  player: { id: string; full_name: string; nationality_code: string | null } | null;
  current_highest_franchise: FranchiseItem | null;
  winning_franchise: FranchiseItem | null;
}

export interface FranchiseSummaryRow {
  franchise: FranchiseItem;
  initial_purse_inr: number;
  remaining_purse_inr: number;
  spent_inr: number;
  ledger_reconciled: boolean;
  retentions_used: number;
  squad_size: number;
  overseas_count: number;
  acquired_lots?: AuctionLotItem[];
}

export interface BidHistoryItem {
  id: string;
  bid_amount_inr: number;
  bid_status: string;
  rejection_reason: string | null;
  created_at: string;
  franchise: FranchiseItem | null;
}

export interface RoomEventItem {
  id: string;
  sequence_number?: number;
  event_type: string;
  from_state: string | null;
  to_state: string | null;
  reason: string;
  created_at: string;
  metadata_json?: Record<string, unknown>;
}

export interface RoomListItem {
  id: string;
  room_code: string;
  name: string;
  status: string;
  is_private: boolean;
  retentions_locked: boolean;
  timer_duration_seconds: number;
  mode: { code: string; display_name: string } | null;
  rule_profile: { id: string; name: string; version: number; status: string };
}

export interface PresenceMember {
  user_id: string;
  member_role: string;
  franchise_code: string | null;
  connection_count: number;
  connected_at: string;
}

export interface ViewerIdentity {
  user_id: string;
  member_role: string;
  franchise_code: string | null;
}

export interface SnapshotPayload {
  room: RoomListItem;
  active_lot: AuctionLotItem | null;
  active_lot_bids: BidHistoryItem[];
  franchises: FranchiseSummaryRow[];
  latest_sequence: number;
  missed_events: RoomEventItem[];
  snapshot_required: boolean;
  server_timestamp: string;
  presence: PresenceMember[];
  presence_source?: string;
  viewer_identity?: ViewerIdentity;
}

export interface RealtimeEnvelope {
  room_id: string;
  event_id: string;
  event_type: string;
  sequence_number: number | null;
  is_ephemeral: boolean;
  server_timestamp: string;
  payload: Record<string, unknown>;
}

export function deduplicatePresence(list: PresenceMember[]): PresenceMember[] {
  const byUser = new Map<string, PresenceMember>();
  for (const item of list) {
    const existing = byUser.get(item.user_id);
    if (!existing) {
      byUser.set(item.user_id, { ...item });
    } else {
      existing.connection_count = Math.max(existing.connection_count, item.connection_count);
      if (!existing.franchise_code && item.franchise_code) {
        existing.franchise_code = item.franchise_code;
      }
      if (item.member_role === "controller") {
        existing.member_role = "controller";
      }
    }
  }
  return Array.from(byUser.values());
}

export function reconcilePresenceUpdate(
  current: PresenceMember[],
  payload: Record<string, unknown>,
): PresenceMember[] {
  const source = String(payload.presence_source ?? "");
  const fullList = payload.presence as PresenceMember[] | undefined;
  if (source === "distributed_redis" && Array.isArray(fullList)) {
    return deduplicatePresence(fullList);
  }

  // Fallback delta mode: update only the affected user without overwriting sibling instances.
  const action = String(payload.action ?? "");
  const deltaUser = payload.delta_user as Partial<PresenceMember> | undefined;
  const uid = String(deltaUser?.user_id ?? payload.user_id ?? "");
  if (!uid) {
    return current;
  }
  if (action === "joined") {
    const exists = current.some((p) => p.user_id === uid);
    if (exists) {
      return current;
    }
    return deduplicatePresence([
      ...current,
      {
        user_id: uid,
        member_role: String(deltaUser?.member_role ?? payload.member_role ?? "viewer"),
        franchise_code: (deltaUser?.franchise_code ?? payload.franchise_code ?? null) as string | null,
        connection_count: 1,
        connected_at: String(deltaUser?.connected_at ?? new Date().toISOString()),
      },
    ]);
  }
  if (action === "left") {
    return current.filter((p) => p.user_id !== uid);
  }
  return current;
}

export function reconcileSnapshotLots(
  prevLots: AuctionLotItem[],
  snap: SnapshotPayload,
): { lots: AuctionLotItem[]; needsLotsRefresh: boolean } {
  if (snap.active_lot) {
    const incoming = snap.active_lot;
    const exists = prevLots.some((l) => l.id === incoming.id);
    const lots = exists
      ? prevLots.map((l) => (l.id === incoming.id ? incoming : l))
      : [incoming, ...prevLots];
    return { lots, needsLotsRefresh: false };
  }

  // active_lot === null: NEVER fabricate UNSOLD. Resolve from authoritative acquired_lots or missed_events.
  const soldById = new Map<string, AuctionLotItem>();
  for (const f of snap.franchises ?? []) {
    for (const acquired of f.acquired_lots ?? []) {
      soldById.set(acquired.id, acquired);
    }
  }

  const eventStatusByLot = new Map<string, string>();
  for (const ev of snap.missed_events ?? []) {
    const lotId = String(ev.metadata_json?.lot_id ?? "");
    if (!lotId) continue;
    if (ev.event_type === "LOT_SOLD") eventStatusByLot.set(lotId, "SOLD");
    else if (ev.event_type === "LOT_UNSOLD") eventStatusByLot.set(lotId, "UNSOLD");
    else if (ev.event_type === "LOT_RECOVERED" && ev.to_state) {
      eventStatusByLot.set(lotId, ev.to_state);
    } else if (ev.event_type === "AUCTION_CANCELLED") {
      eventStatusByLot.set(lotId, "WITHDRAWN");
    }
  }

  let needsLotsRefresh = false;
  const updated = prevLots.map((l) => {
    const soldMatch = soldById.get(l.id);
    if (soldMatch) {
      return soldMatch;
    }
    const evStatus = eventStatusByLot.get(l.id);
    if (evStatus) {
      return {
        ...l,
        lot_status: evStatus,
        timer_deadline_at: null,
        paused_remaining_ms: null,
      };
    }
    if (l.lot_status === "OPEN" || l.lot_status === "PAUSED") {
      // Previously active lot closed/withdrawn without matching event metadata in this slice: trigger refresh.
      needsLotsRefresh = true;
    }
    return l;
  });

  return { lots: updated, needsLotsRefresh };
}

export function advanceMonotonicSequence(currentSeq: number, candidateSeq: number): number {
  return Math.max(currentSeq, candidateSeq);
}

export function rememberBoundedEventId(
  seenEventIds: Set<string>,
  eventId: string,
  maxEntries = 4096,
): void {
  if (!eventId) return;
  if (seenEventIds.has(eventId)) {
    seenEventIds.delete(eventId);
  }
  seenEventIds.add(eventId);
  while (seenEventIds.size > maxEntries) {
    const oldest = seenEventIds.values().next().value;
    if (oldest === undefined) break;
    seenEventIds.delete(oldest);
  }
}

export type SequenceDecision =
  | { status: "apply"; nextSequence: number }
  | { status: "ignore_duplicate" | "ignore_stale" }
  | { status: "gap_detected"; gapFrom: number; gapTo: number };

export function evaluateRealtimeSequence(
  envelope: RealtimeEnvelope,
  seenEventIds: Set<string>,
  currentSequence: number,
  options: { enforceZeroGap?: boolean } = {},
): SequenceDecision {
  if (seenEventIds.has(envelope.event_id)) {
    return { status: "ignore_duplicate" };
  }
  const seq = envelope.sequence_number;
  if (typeof seq === "number" && !envelope.is_ephemeral) {
    if (seq <= currentSequence) {
      return { status: "ignore_stale" };
    }
    const checkGap = options.enforceZeroGap ? currentSequence >= 0 : currentSequence > 0;
    if (checkGap && seq > currentSequence + 1) {
      return {
        status: "gap_detected",
        gapFrom: currentSequence + 1,
        gapTo: seq,
      };
    }
    rememberBoundedEventId(seenEventIds, envelope.event_id);
    return { status: "apply", nextSequence: seq };
  }
  rememberBoundedEventId(seenEventIds, envelope.event_id);
  return { status: "apply", nextSequence: currentSequence };
}

export type DashboardInvalidationScope =
  | "overview"
  | "squad"
  | "validation"
  | "purse"
  | "transactions"
  | "franchise_report"
  | "auction_report"
  | "auction_analysis"
  | "room_metadata"
  | "live_auction"
  | "timer";

export interface DashboardInvalidationPlan {
  eventType: string;
  scopes: Set<DashboardInvalidationScope>;
  targetFranchiseCode: string | null;
  affectsActiveFranchise: boolean;
  requiresFullReconcile: boolean;
}

const FRANCHISE_MUTATION_SCOPES: DashboardInvalidationScope[] = [
  "overview",
  "squad",
  "validation",
  "purse",
  "transactions",
  "franchise_report",
  "auction_report",
];

const ALL_DASHBOARD_SCOPES: DashboardInvalidationScope[] = [
  "overview",
  "squad",
  "validation",
  "purse",
  "transactions",
  "franchise_report",
  "auction_report",
  "auction_analysis",
  "room_metadata",
  "live_auction",
  "timer",
];

export function mapRealtimeEventToInvalidations(
  eventInput: {
    event_type: string;
    to_state?: string | null;
    payload?: Record<string, unknown>;
    metadata_json?: Record<string, unknown>;
  },
  activeFranchiseCode: string,
): DashboardInvalidationPlan {
  const evType = String(eventInput.event_type || "").toUpperCase();
  const normActive = activeFranchiseCode.trim().toUpperCase();
  const payload = eventInput.payload ?? {};
  const meta =
    (payload.metadata as Record<string, unknown> | undefined) ?? eventInput.metadata_json ?? payload;
  const toState = String(eventInput.to_state ?? payload.to_state ?? "").toUpperCase();

  const scopes = new Set<DashboardInvalidationScope>();
  let targetFranchiseCode: string | null = null;
  let affectsActiveFranchise = false;
  let requiresFullReconcile = false;

  if (evType === "ROOM_SYNC" || evType === "ROOM_SNAPSHOT_REQUIRED") {
    for (const s of ALL_DASHBOARD_SCOPES) scopes.add(s);
    requiresFullReconcile = true;
    affectsActiveFranchise = true;
  } else if (evType === "RETENTION_APPLIED" || evType === "RETENTION_RELEASED") {
    for (const s of FRANCHISE_MUTATION_SCOPES) scopes.add(s);
    const rawCode = String(meta?.franchise_code ?? "").trim().toUpperCase();
    targetFranchiseCode = rawCode || null;
    affectsActiveFranchise = !targetFranchiseCode || targetFranchiseCode === normActive;
  } else if (evType === "LOT_SOLD") {
    for (const s of FRANCHISE_MUTATION_SCOPES) scopes.add(s);
    const rawWinner = String(meta?.winning_franchise_code ?? "").trim().toUpperCase();
    targetFranchiseCode = rawWinner || null;
    affectsActiveFranchise = !targetFranchiseCode || targetFranchiseCode === normActive;
  } else if (evType === "LOT_UNSOLD" || evType === "LOT_WITHDRAWN" || evType === "LOT_RECOVERED") {
    scopes.add("auction_report");
    scopes.add("live_auction");
  } else if (evType === "LOT_OPENED") {
    scopes.add("auction_report");
    scopes.add("live_auction");
  } else if (evType === "BID_ACCEPTED") {
    // Strictly update live bidding & timer only; a bid is NOT a completed purchase or purse deduction.
    scopes.add("live_auction");
    scopes.add("timer");
  } else if (evType === "TIMER_UPDATED") {
    scopes.add("timer");
  } else if (evType === "TIMER_PAUSED" || evType === "TIMER_RESUMED") {
    scopes.add("timer");
    scopes.add("live_auction");
    scopes.add("room_metadata");
  } else if (
    evType === "AUCTION_ANALYSIS_STARTED" ||
    evType === "AUCTION_ANALYSIS_COMPLETED" ||
    evType === "AUCTION_ANALYSIS_FAILED"
  ) {
    scopes.add("auction_analysis");
    scopes.add("room_metadata");
    affectsActiveFranchise = true;
  } else if (evType === "AUCTION_COMPLETED" || evType === "AUCTION_CANCELLED") {
    for (const s of ALL_DASHBOARD_SCOPES) scopes.add(s);
    affectsActiveFranchise = true;
  } else if (evType === "ROOM_STATE_CHANGED") {
    scopes.add("room_metadata");
    scopes.add("overview");
    scopes.add("auction_report");
    if (toState === "COMPLETED" || toState === "CANCELLED" || toState === "READY") {
      scopes.add("squad");
      scopes.add("validation");
      scopes.add("purse");
      scopes.add("transactions");
      scopes.add("franchise_report");
      affectsActiveFranchise = true;
    }
  }

  return {
    eventType: evType,
    scopes,
    targetFranchiseCode,
    affectsActiveFranchise,
    requiresFullReconcile,
  };
}

export interface RefreshCoordinator {
  schedule: (scopes: Iterable<DashboardInvalidationScope>) => void;
  flushNow: (scopes?: Iterable<DashboardInvalidationScope>) => Promise<void>;
  resetContext: () => number;
  dispose: () => void;
  getEpoch: () => number;
}

export function createRefreshCoordinator(
  executor: (scopes: Set<DashboardInvalidationScope>, epoch: number) => Promise<void>,
  { debounceMs = 120 }: { debounceMs?: number } = {},
): RefreshCoordinator {
  let epoch = 0;
  let timer: ReturnType<typeof setTimeout> | null = null;
  const pendingScopes = new Set<DashboardInvalidationScope>();
  let inFlightPromise: Promise<void> | null = null;
  let inFlightKey: string | null = null;

  const runLoop = async (): Promise<void> => {
    if (pendingScopes.size === 0) return;
    const batch = new Set(pendingScopes);
    pendingScopes.clear();
    const key = Array.from(batch).sort().join(",");
    const runEpoch = epoch;
    inFlightKey = key;
    try {
      await executor(batch, runEpoch);
    } finally {
      inFlightKey = null;
    }
    if (pendingScopes.size > 0 && epoch === runEpoch) {
      await runLoop();
    }
  };

  const flushNow = async (scopes?: Iterable<DashboardInvalidationScope>): Promise<void> => {
    if (timer) {
      clearTimeout(timer);
      timer = null;
    }
    if (scopes) {
      for (const s of scopes) pendingScopes.add(s);
    }
    if (pendingScopes.size === 0) {
      if (inFlightPromise) await inFlightPromise;
      return;
    }
    const upcomingKey = Array.from(pendingScopes).sort().join(",");
    if (inFlightPromise && inFlightKey === upcomingKey) {
      pendingScopes.clear();
      return inFlightPromise;
    }
    if (inFlightPromise) {
      await inFlightPromise;
    }
    inFlightPromise = runLoop().finally(() => {
      inFlightPromise = null;
    });
    return inFlightPromise;
  };

  return {
    schedule(scopes: Iterable<DashboardInvalidationScope>): void {
      for (const s of scopes) pendingScopes.add(s);
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => {
        timer = null;
        void flushNow();
      }, debounceMs);
    },
    flushNow,
    resetContext(): number {
      epoch += 1;
      pendingScopes.clear();
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
      return epoch;
    },
    dispose(): void {
      epoch += 1;
      pendingScopes.clear();
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
    },
    getEpoch(): number {
      return epoch;
    },
  };
}
