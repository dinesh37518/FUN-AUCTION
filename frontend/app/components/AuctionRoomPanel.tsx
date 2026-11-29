"use client";

import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AuctionLotItem,
  BidHistoryItem,
  FranchiseSummaryRow,
  PresenceMember,
  RealtimeEnvelope,
  RoomEventItem,
  RoomListItem,
  SnapshotPayload,
  ViewerIdentity,
  advanceMonotonicSequence,
  deduplicatePresence,
  evaluateRealtimeSequence,
  reconcilePresenceUpdate,
  reconcileSnapshotLots,
} from "../lib/auctionSync";

import { formatInrCroresSymbol } from "../lib/squadReportsApi";

interface RuleOption {
  id: string;
  name: string;
  version: number;
  status: string;
  purse_cap_inr: number;
}

interface ModePlayerOption {
  player: {
    id: string;
    full_name: string;
    nationality_code: string | null;
  };
  role: string;
  base_price_inr: number | null;
}

interface RetentionRow {
  id: string;
  franchise_code: string;
  player_id: string;
  player_name: string | null;
  slot_order: number;
  player_category: string;
  is_overseas: boolean;
  deduction_inr: number;
}

export type WsConnState =
  | "DISCONNECTED"
  | "CONNECTING"
  | "CONNECTED"
  | "RECONNECTING"
  | "AUTH_FAILED";

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const WS_BASE = API_BASE.replace(/^http/, "ws");

function formatInrCrores(amount: number): string {
  return formatInrCroresSymbol(amount);
}

function makeStableKey(prefix: string): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `${prefix}-${crypto.randomUUID()}`;
  }
  return `${prefix}-${Math.random().toString(36).slice(2, 12)}`;
}

function describeProvenance(lot: AuctionLotItem): { label: string; style: string } {
  if (lot.provenance_label === "custom_simulation") {
    return {
      label: "Custom Simulation Player (Simulation-Configured)",
      style: "border-purple-400/30 bg-purple-500/10 text-purple-200",
    };
  }
  if (lot.historical_base_price_verified) {
    return {
      label: "Historical Auction Registration · Verified Base Price",
      style: "border-emerald-400/30 bg-emerald-500/10 text-emerald-200",
    };
  }
  if (lot.provenance_label === "historical_missing_base_price_fallback") {
    return {
      label: "Historical Auction Registration · Missing Historical Base Price (Simulation Fallback Used)",
      style: "border-orange-400/30 bg-orange-500/10 text-orange-200",
    };
  }
  return {
    label: "Historical Auction Registration · Unverified / Provisional Base Price",
    style: "border-amber-400/30 bg-amber-500/10 text-amber-200",
  };
}

export interface AuctionWorkspaceBridge {
  onAuthTokenChange?: (token: string) => void;
  onRoomsChange?: (rooms: RoomListItem[]) => void;
  onSelectedRoomIdChange?: (roomId: string) => void;
  onFranchisesChange?: (franchises: FranchiseSummaryRow[]) => void;
  onSelectedFranchiseCodeChange?: (code: string) => void;
  onViewerIdentityChange?: (identity: ViewerIdentity | null) => void;
  onLastSequenceChange?: (sequence: number) => void;
  onWsStateChange?: (wsState: WsConnState) => void;
  onRealtimeEnvelope?: (envelope: RealtimeEnvelope) => void;
  onSnapshotApplied?: (snapshot: SnapshotPayload) => void;
  onSnapshotTriggerReady?: (trigger: (roomId: string, note?: string) => Promise<void>) => void;
  onAuthFocusReady?: (trigger: () => void) => void;
  onOpenSquadWorkspace?: (
    section: "overview" | "squad" | "validation" | "purse" | "analysis",
    franchiseCode?: string,
  ) => void;
  externalFranchiseCode?: string;
  externalSequenceSync?: number;
}

export default function AuctionRoomPanel({
  workspaceBridge,
}: {
  workspaceBridge?: AuctionWorkspaceBridge;
} = {}) {
  const [authToken, setAuthToken] = useState("");
  const [rooms, setRooms] = useState<RoomListItem[]>([]);
  const [rules, setRules] = useState<RuleOption[]>([]);
  const [selectedRoomId, setSelectedRoomId] = useState<string>("");
  const [lots, setLots] = useState<AuctionLotItem[]>([]);
  const [franchises, setFranchises] = useState<FranchiseSummaryRow[]>([]);
  const [events, setEvents] = useState<RoomEventItem[]>([]);
  const [bids, setBids] = useState<BidHistoryItem[]>([]);

  const [wsState, setWsState] = useState<WsConnState>("DISCONNECTED");
  const [presence, setPresence] = useState<PresenceMember[]>([]);
  const [viewerIdentity, setViewerIdentity] = useState<ViewerIdentity | null>(null);
  const [lastSequence, setLastSequence] = useState<number>(0);
  const [serverOffsetMs, setServerOffsetMs] = useState<number>(0);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());

  const [roomCode, setRoomCode] = useState("ARENA-LIVE-01");
  const [roomName, setRoomName] = useState("IPL Live Auction Table");
  const [modeCode, setModeCode] = useState("fiery");
  const [ruleProfileId, setRuleProfileId] = useState("");
  const [isPrivateRoom, setIsPrivateRoom] = useState(false);
  const [allowProvisional, setAllowProvisional] = useState(false);

  const [bidFranchise, setBidFranchise] = useState("CSK");
  const [bidAmountInr, setBidAmountInr] = useState("");
  const [joinRoomIdInput, setJoinRoomIdInput] = useState("");
  const [modePlayers, setModePlayers] = useState<ModePlayerOption[]>([]);
  const [retentions, setRetentions] = useState<RetentionRow[]>([]);
  const [retFranchise, setRetFranchise] = useState("CSK");
  const [retPlayerId, setRetPlayerId] = useState("");
  const [retSlotOrder, setRetSlotOrder] = useState("1");
  const [retCategory, setRetCategory] = useState<"capped" | "uncapped">("capped");
  const [retOverseas, setRetOverseas] = useState(false);
  const [memberUserIdInput, setMemberUserIdInput] = useState("");
  const [memberRoleInput, setMemberRoleInput] = useState<"participant" | "viewer">("participant");
  const [memberFranchiseInput, setMemberFranchiseInput] = useState("CSK");

  const [lotGenIdemKey, setLotGenIdemKey] = useState(() => makeStableKey("lotgen"));
  const [bidIdemKey, setBidIdemKey] = useState(() => makeStableKey("bid"));
  const [retIdemKey, setRetIdemKey] = useState(() => makeStableKey("ret"));

  const [statusBanner, setStatusBanner] = useState<string | null>(null);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const wsRef = useRef<WebSocket | null>(null);
  const tokenInputRef = useRef<HTMLInputElement | null>(null);
  const lastSeqRef = useRef<number>(0);
  const hasInitialSyncRef = useRef<boolean>(false);
  const seenEventsRef = useRef<Set<string>>(new Set());
  const wasDisconnectedRef = useRef<boolean>(false);

  const authHeaders = useMemo(() => {
    const h: Record<string, string> = { "Content-Type": "application/json" };
    if (authToken.trim()) {
      h.Authorization = `Bearer ${authToken.trim()}`;
    }
    return h;
  }, [authToken]);

  const selectedRoom = useMemo(
    () => rooms.find((r) => r.id === selectedRoomId) ?? null,
    [rooms, selectedRoomId],
  );

  const activeLot = useMemo(
    () => lots.find((l) => l.lot_status === "OPEN" || l.lot_status === "PAUSED") ?? null,
    [lots],
  );

  useEffect(() => {
    if (!activeLot || activeLot.lot_status !== "OPEN" || !activeLot.timer_deadline_at) {
      return;
    }
    const interval = setInterval(() => setNowMs(Date.now()), 100);
    return () => clearInterval(interval);
  }, [activeLot]);

  const displayCountdownSeconds = useMemo(() => {
    if (!activeLot) return null;
    if (activeLot.lot_status === "PAUSED") {
      return Math.max(0, (activeLot.paused_remaining_ms ?? 0) / 1000);
    }
    if (!activeLot.timer_deadline_at) return null;
    const deadlineMs = Date.parse(activeLot.timer_deadline_at);
    if (Number.isNaN(deadlineMs)) return null;
    const authoritativeNow = nowMs + serverOffsetMs;
    return Math.max(0, (deadlineMs - authoritativeNow) / 1000);
  }, [activeLot, nowMs, serverOffsetMs]);

  const loadRoomsAndRules = useCallback(async () => {
    try {
      const readHeaders: Record<string, string> = {};
      if (authToken.trim()) {
        readHeaders.Authorization = `Bearer ${authToken.trim()}`;
      }
      const [roomsRes, rulesRes] = await Promise.all([
        fetch(`${API_BASE}/api/v1/simulation-rooms?limit=20`, { headers: readHeaders }),
        fetch(`${API_BASE}/api/v1/rules?limit=50`),
      ]);
      if (roomsRes.ok) {
        const roomsJson = await roomsRes.json();
        const items: RoomListItem[] = roomsJson.items ?? [];
        setRooms(items);
        setSelectedRoomId((prev) => (prev && items.some((r) => r.id === prev) ? prev : items[0]?.id || ""));
        setErrorBanner(null);
      } else if (roomsRes.status === 401 || roomsRes.status === 403 || roomsRes.status === 503) {
        const err = await roomsRes.json().catch(() => ({}));
        setRooms([]);
        setSelectedRoomId("");
        setErrorBanner(
          authToken.trim()
            ? err.detail || "Authentication token rejected. Paste a valid Bearer JWT."
            : "Sign in with a Verified Bearer JWT to load private/assigned rooms or create a room.",
        );
      }
      if (rulesRes.ok) {
        const rulesJson = await rulesRes.json();
        const rItems: RuleOption[] = rulesJson.items ?? [];
        setRules(rItems);
        const publishedDefault = rItems.find((r) => r.status === "published") ?? rItems[0];
        if (publishedDefault) {
          setRuleProfileId((prev) => prev || publishedDefault.id);
        }
      }
    } catch {
      setErrorBanner("Failed to connect to live auction API.");
    }
  }, [authToken]);

  const roomsRef = useRef<RoomListItem[]>(rooms);
  useEffect(() => {
    roomsRef.current = rooms;
  }, [rooms]);

  const loadRoomWorkspace = useCallback(
    async (roomId: string, roomModeCode?: string) => {
      if (!roomId) return;
      const readHeaders: Record<string, string> = {};
      if (authToken.trim()) {
        readHeaders.Authorization = `Bearer ${authToken.trim()}`;
      }
      const seqAtRequestStart = lastSeqRef.current;
      try {
        const modeToLoad =
          roomModeCode || roomsRef.current.find((r) => r.id === roomId)?.mode?.code || "fiery";
        const [roomDetailRes, lotsRes, summaryRes, eventsRes, modePlayersRes] = await Promise.all([
          fetch(`${API_BASE}/api/v1/simulation-rooms/${roomId}`, { headers: readHeaders }),
          fetch(`${API_BASE}/api/v1/simulation-rooms/${roomId}/lots?limit=50`, {
            headers: readHeaders,
          }),
          fetch(`${API_BASE}/api/v1/simulation-rooms/${roomId}/franchises/summary`, {
            headers: readHeaders,
          }),
          fetch(`${API_BASE}/api/v1/simulation-rooms/${roomId}/events`, { headers: readHeaders }),
          fetch(`${API_BASE}/api/v1/modes/${modeToLoad}/players?limit=40`),
        ]);
        if (lotsRes.status === 401 || lotsRes.status === 403) {
          const err = await lotsRes.json().catch(() => ({}));
          setLots([]);
          setFranchises([]);
          setEvents([]);
          setBids([]);
          setRetentions([]);
          setErrorBanner(err.detail || "Authorization required to view this room.");
          return;
        }
        // Prevent stale HTTP fetches from overwriting state advanced concurrently via WebSockets.
        const wsMovedAhead = lastSeqRef.current > seqAtRequestStart;
        if (eventsRes.ok) {
          const loadedEvents: RoomEventItem[] = await eventsRes.json();
          const maxSeq = loadedEvents.reduce(
            (mx, ev) => Math.max(mx, ev.sequence_number ?? 0),
            0,
          );
          if (!wsMovedAhead || maxSeq >= lastSeqRef.current) {
            setEvents(loadedEvents);
          }
          const nextSeq = advanceMonotonicSequence(lastSeqRef.current, maxSeq);
          lastSeqRef.current = nextSeq;
          setLastSequence(nextSeq);
        }
        if (lotsRes.ok && (!wsMovedAhead || seqAtRequestStart === 0)) {
          const lotsJson = await lotsRes.json();
          const loadedLots: AuctionLotItem[] = lotsJson.items ?? [];
          setLots(loadedLots);
          const current =
            loadedLots.find((l) => l.lot_status === "OPEN" || l.lot_status === "PAUSED") ?? null;
          if (current) {
            setBidAmountInr(
              String(
                current.min_next_bid_inr ?? current.current_highest_bid_inr ?? current.base_price_inr,
              ),
            );
            const bidsRes = await fetch(
              `${API_BASE}/api/v1/simulation-rooms/${roomId}/lots/${current.id}/bids`,
              { headers: readHeaders },
            );
            if (bidsRes.ok) {
              setBids(await bidsRes.json());
            }
          } else {
            setBids([]);
          }
        }
        if (summaryRes.ok) {
          const sumJson = await summaryRes.json();
          setFranchises(sumJson.franchises ?? []);
        }
        if (roomDetailRes.ok) {
          const detailJson = await roomDetailRes.json();
          const extractedRetentions: RetentionRow[] = [];
          for (const fs of detailJson.franchise_states ?? []) {
            const fCode = fs?.franchise?.code ?? "Team";
            for (const rc of fs?.retention_choices ?? []) {
              extractedRetentions.push({
                id: rc.id,
                franchise_code: fCode,
                player_id: rc.player_id,
                player_name: rc.player?.full_name ?? null,
                slot_order: rc.slot_order,
                player_category: rc.player_category,
                is_overseas: Boolean(rc.is_overseas),
                deduction_inr: rc.deduction_inr,
              });
            }
          }
          setRetentions(extractedRetentions);
        }
        if (modePlayersRes.ok) {
          const mpJson = await modePlayersRes.json();
          const mpItems: ModePlayerOption[] = mpJson.items ?? [];
          setModePlayers(mpItems);
          if (mpItems.length > 0) {
            setRetPlayerId((prev) => prev || mpItems[0].player.id);
          }
        }
      } catch {
        setErrorBanner("Unable to load room state.");
      }
    },
    [authToken],
  );

  const applyAuthoritativeSnapshot = useCallback(
    (snap: SnapshotPayload, note?: string) => {
      const srvMs = Date.parse(snap.server_timestamp);
      if (!Number.isNaN(srvMs)) {
        setServerOffsetMs(srvMs - Date.now());
      }
      setRooms((prev) => prev.map((r) => (r.id === snap.room.id ? snap.room : r)));

      let shouldRefreshLots = false;
      setLots((prev) => {
        const res = reconcileSnapshotLots(prev, snap);
        shouldRefreshLots = res.needsLotsRefresh;
        return res.lots;
      });
      if (snap.active_lot) {
        setBidAmountInr(
          String(
            snap.active_lot.min_next_bid_inr ??
            snap.active_lot.current_highest_bid_inr ??
            snap.active_lot.base_price_inr,
          ),
        );
      }
      setBids(snap.active_lot_bids ?? []);
      if (snap.franchises?.length) {
        setFranchises(snap.franchises);
      }
      if (snap.presence) {
        setPresence(deduplicatePresence(snap.presence));
      }
      if (snap.viewer_identity) {
        setViewerIdentity(snap.viewer_identity);
        if (snap.viewer_identity.franchise_code) {
          setBidFranchise(snap.viewer_identity.franchise_code);
        }
      }
      if (snap.missed_events?.length) {
        setEvents((prev) => {
          const existingIds = new Set(prev.map((e) => e.id));
          const merged = [...prev, ...snap.missed_events.filter((e) => !existingIds.has(e.id))];
          return merged.sort((a, b) => (a.sequence_number ?? 0) - (b.sequence_number ?? 0));
        });
      }
      const nextSeq = advanceMonotonicSequence(lastSeqRef.current, snap.latest_sequence);
      lastSeqRef.current = nextSeq;
      hasInitialSyncRef.current = true;
      setLastSequence(nextSeq);
      bridgeRef.current?.onSnapshotApplied?.(snap);
      if (shouldRefreshLots) {
        void loadRoomWorkspace(snap.room.id);
      }
      if (note) {
        setStatusBanner(note);
      }
    },
    [loadRoomWorkspace],
  );

  const requestAuthoritativeSnapshot = useCallback(
    async (roomId: string, note = "Snapshot synchronized cleanly from PostgreSQL.") => {
      try {
        const headers: Record<string, string> = {};
        if (authToken.trim()) {
          headers.Authorization = `Bearer ${authToken.trim()}`;
        }
        const res = await fetch(
          `${API_BASE}/api/v1/simulation-rooms/${roomId}/snapshot?since_sequence=${lastSeqRef.current}`,
          { headers },
        );
        if (res.ok) {
          const snap: SnapshotPayload = await res.json();
          applyAuthoritativeSnapshot(snap, note);
        }
      } catch {
        setErrorBanner("Snapshot recovery failed; retrying...");
      }
    },
    [applyAuthoritativeSnapshot, authToken],
  );

  useEffect(() => {
    void loadRoomsAndRules();
  }, [loadRoomsAndRules]);

  const bridgeRef = useRef(workspaceBridge);
  useEffect(() => {
    bridgeRef.current = workspaceBridge;
  }, [workspaceBridge]);

  useEffect(() => {
    bridgeRef.current?.onAuthTokenChange?.(authToken);
  }, [authToken]);

  useEffect(() => {
    bridgeRef.current?.onRoomsChange?.(rooms);
  }, [rooms]);

  useEffect(() => {
    bridgeRef.current?.onSelectedRoomIdChange?.(selectedRoomId);
  }, [selectedRoomId]);

  useEffect(() => {
    bridgeRef.current?.onFranchisesChange?.(franchises);
  }, [franchises]);

  useEffect(() => {
    bridgeRef.current?.onSelectedFranchiseCodeChange?.(bidFranchise);
  }, [bidFranchise]);

  useEffect(() => {
    bridgeRef.current?.onViewerIdentityChange?.(viewerIdentity);
  }, [viewerIdentity]);

  useEffect(() => {
    bridgeRef.current?.onLastSequenceChange?.(lastSequence);
  }, [lastSequence]);

  useEffect(() => {
    bridgeRef.current?.onWsStateChange?.(wsState);
  }, [wsState]);

  useEffect(() => {
    bridgeRef.current?.onSnapshotTriggerReady?.(requestAuthoritativeSnapshot);
  }, [requestAuthoritativeSnapshot]);

  useEffect(() => {
    bridgeRef.current?.onAuthFocusReady?.(() => {
      tokenInputRef.current?.focus();
      tokenInputRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    });
  }, []);

  useEffect(() => {
    if (
      typeof workspaceBridge?.externalSequenceSync === "number" &&
      workspaceBridge.externalSequenceSync > lastSeqRef.current
    ) {
      lastSeqRef.current = workspaceBridge.externalSequenceSync;
      setLastSequence(workspaceBridge.externalSequenceSync);
    }
  }, [workspaceBridge?.externalSequenceSync]);

  useEffect(() => {
    if (workspaceBridge?.externalFranchiseCode) {
      setBidFranchise(workspaceBridge.externalFranchiseCode);
    }
  }, [workspaceBridge?.externalFranchiseCode]);

  useEffect(() => {
    if (selectedRoomId) {
      lastSeqRef.current = 0;
      hasInitialSyncRef.current = false;
      setLastSequence(0);
      seenEventsRef.current.clear();
      wasDisconnectedRef.current = false;
      setPresence([]);
      void loadRoomWorkspace(selectedRoomId);
    }
  }, [selectedRoomId, loadRoomWorkspace]);

  useEffect(() => {
    if (!selectedRoomId || !authToken.trim()) {
      setWsState("DISCONNECTED");
      return;
    }

    let cancelled = false;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let retryDelayMs = 1000;

    const connect = () => {
      if (cancelled) return;
      setWsState((prev) => (prev === "RECONNECTING" ? "RECONNECTING" : "CONNECTING"));
      const wsUrl = `${WS_BASE}/api/v1/ws/simulation-rooms/${selectedRoomId}?last_sequence=${lastSeqRef.current}`;
      const socket = new WebSocket(wsUrl, ["ipl-auction-v1", `bearer.${authToken.trim()}`]);
      wsRef.current = socket;

      socket.onopen = () => {
        if (cancelled) return;
        retryDelayMs = 1000;
        setWsState("CONNECTED");
        setErrorBanner(null);
        if (wasDisconnectedRef.current) {
          wasDisconnectedRef.current = false;
          setStatusBanner("WebSocket reconnected and synchronized with server state.");
        }
      };

      socket.onmessage = (msg) => {
        try {
          const envelope: RealtimeEnvelope = JSON.parse(msg.data);
          const srvMs = Date.parse(envelope.server_timestamp);
          if (!Number.isNaN(srvMs)) {
            setServerOffsetMs(srvMs - Date.now());
          }

          if (envelope.event_type === "ROOM_SYNC") {
            const snap = envelope.payload as unknown as SnapshotPayload;
            applyAuthoritativeSnapshot(snap);
            bridgeRef.current?.onRealtimeEnvelope?.(envelope);
            return;
          }

          if (
            envelope.event_type === "PARTICIPANT_JOINED" ||
            envelope.event_type === "PARTICIPANT_LEFT"
          ) {
            setPresence((prev) => reconcilePresenceUpdate(prev, envelope.payload));
            return;
          }

          if (envelope.event_type === "ROOM_SNAPSHOT_REQUIRED") {
            void requestAuthoritativeSnapshot(
              selectedRoomId,
              "Server requested snapshot resync after transport recovery.",
            );
            bridgeRef.current?.onRealtimeEnvelope?.(envelope);
            return;
          }

          if (
            envelope.event_type === "BID_REJECTED" ||
            envelope.event_type === "RATE_LIMITED" ||
            envelope.event_type === "SESSION_EXPIRED"
          ) {
            setErrorBanner(String(envelope.payload.detail || "Action rejected by server."));
            return;
          }

          const decision = evaluateRealtimeSequence(
            envelope,
            seenEventsRef.current,
            lastSeqRef.current,
            { enforceZeroGap: hasInitialSyncRef.current },
          );
          if (decision.status === "gap_detected") {
            void requestAuthoritativeSnapshot(
              selectedRoomId,
              `Recovered missed event gap (${decision.gapFrom}..${decision.gapTo}).`,
            );
            return;
          }
          if (decision.status !== "apply") {
            return;
          }
          lastSeqRef.current = decision.nextSequence;
          setLastSequence(decision.nextSequence);
          bridgeRef.current?.onRealtimeEnvelope?.(envelope);

          const meta = (envelope.payload.metadata as Record<string, unknown> | undefined) ?? {};
          setEvents((prev) => {
            const next = [
              ...prev,
              {
                id: envelope.event_id,
                sequence_number: envelope.sequence_number ?? undefined,
                event_type: envelope.event_type,
                from_state: (envelope.payload.from_state as string | null) ?? null,
                to_state: (envelope.payload.to_state as string | null) ?? null,
                reason: String(envelope.payload.reason ?? ""),
                created_at: envelope.server_timestamp,
                metadata_json: meta,
              },
            ];
            return next.length > 200 ? next.slice(-200) : next;
          });

          if (envelope.event_type === "BID_ACCEPTED") {
            const bidAmt = Number(meta.bid_amount_inr ?? 0);
            const fCode = String(meta.franchise_code ?? "");
            const nextMin = Number(meta.min_next_bid_inr ?? bidAmt);
            const deadlineStr = (meta.timer_deadline_at as string | null) ?? null;
            const bidCount = Number(meta.bid_count ?? meta.sequence_in_lot ?? 1);
            const lotId = String(meta.lot_id ?? "");
            setLots((prev) =>
              prev.map((l) =>
                l.id === lotId
                  ? {
                    ...l,
                    current_highest_bid_inr: bidAmt,
                    min_next_bid_inr: nextMin,
                    bid_count: bidCount,
                    timer_deadline_at: deadlineStr ?? l.timer_deadline_at,
                    current_highest_franchise: { code: fCode, name: fCode },
                  }
                  : l,
              ),
            );
            setBidAmountInr(String(nextMin));
            setBids((prev) => [
              ...prev,
              {
                id: String(meta.bid_id ?? envelope.event_id),
                bid_amount_inr: bidAmt,
                bid_status: "ACCEPTED",
                rejection_reason: null,
                created_at: envelope.server_timestamp,
                franchise: { code: fCode, name: fCode },
              },
            ]);
            setStatusBanner(`Live Bid Confirmed: ${fCode} at ${formatInrCrores(bidAmt)}`);
          } else if (envelope.event_type === "TIMER_UPDATED") {
            const lotId = String(meta.lot_id ?? "");
            const deadlineStr = (meta.timer_deadline_at as string | null) ?? null;
            if (deadlineStr) {
              setLots((prev) =>
                prev.map((l) => (l.id === lotId ? { ...l, timer_deadline_at: deadlineStr } : l)),
              );
            }
          } else if (
            [
              "LOT_OPENED",
              "LOT_SOLD",
              "LOT_UNSOLD",
              "LOT_WITHDRAWN",
              "LOT_RECOVERED",
              "TIMER_PAUSED",
              "TIMER_RESUMED",
              "ROOM_STATE_CHANGED",
              "AUCTION_COMPLETED",
              "AUCTION_CANCELLED",
              "AUCTION_ANALYSIS_STARTED",
              "AUCTION_ANALYSIS_COMPLETED",
              "AUCTION_ANALYSIS_FAILED",
              "RETENTION_APPLIED",
              "RETENTION_RELEASED",
            ].includes(envelope.event_type)
          ) {
            void loadRoomsAndRules();
            void loadRoomWorkspace(selectedRoomId);
          }
        } catch {
          // Ignore malformed non-JSON frame defensively.
        }
      };

      socket.onclose = (ev) => {
        if (cancelled) return;
        wsRef.current = null;
        if (ev.code === 4401 || ev.code === 4403) {
          setWsState("AUTH_FAILED");
          setErrorBanner(ev.reason || "WebSocket session unauthorized or expired.");
          return;
        }
        wasDisconnectedRef.current = true;
        setWsState("RECONNECTING");
        setErrorBanner("Live WebSocket disconnected — reconnecting to recover state...");
        reconnectTimer = setTimeout(connect, retryDelayMs);
        retryDelayMs = Math.min(8000, retryDelayMs * 2);
      };
    };

    connect();

    return () => {
      cancelled = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (wsRef.current) {
        wsRef.current.close(1000, "Switching room or unmounting");
        wsRef.current = null;
      }
    };
  }, [
    selectedRoomId,
    authToken,
    applyAuthoritativeSnapshot,
    requestAuthoritativeSnapshot,
    loadRoomsAndRules,
    loadRoomWorkspace,
  ]);

  async function handleCreateRoom(e: FormEvent) {
    e.preventDefault();
    if (!ruleProfileId) return;
    setBusy(true);
    setErrorBanner(null);
    setStatusBanner(null);
    try {
      const res = await fetch(`${API_BASE}/api/v1/simulation-rooms`, {
        method: "POST",
        headers: authHeaders,
        body: JSON.stringify({
          room_code: roomCode,
          name: roomName,
          mode_code: modeCode,
          rule_profile_id: ruleProfileId,
          is_private: isPrivateRoom,
          allow_provisional_rules: allowProvisional,
        }),
      });
      const body = await res.json();
      if (!res.ok) {
        throw new Error(body.detail || "Unable to create simulation room.");
      }
      setLotGenIdemKey(makeStableKey("lotgen"));
      await loadRoomsAndRules();
      setSelectedRoomId(body.id);
      setStatusBanner(`Created room ${body.room_code} (${body.status}).`);
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Room creation failed.");
    } finally {
      setBusy(false);
    }
  }

  async function runControllerPost(
    path: string,
    payload?: Record<string, unknown>,
    msg?: string,
    rotateLotKey = false,
  ) {
    if (!selectedRoom) return;
    setBusy(true);
    setErrorBanner(null);
    setStatusBanner(null);
    try {
      const res = await fetch(`${API_BASE}${path}`, {
        method: "POST",
        headers: authHeaders,
        body: payload ? JSON.stringify(payload) : undefined,
      });
      const body = await res.json();
      if (!res.ok) {
        throw new Error(body.detail || "Controller action rejected.");
      }
      if (rotateLotKey) {
        setLotGenIdemKey(makeStableKey("lotgen"));
      }
      setStatusBanner(msg ?? "Controller action applied.");
      await loadRoomsAndRules();
      await loadRoomWorkspace(selectedRoom.id);
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Action failed.");
    } finally {
      setBusy(false);
    }
  }

  async function handlePlaceBid(e: FormEvent) {
    e.preventDefault();
    if (!selectedRoom || !activeLot) return;
    setBusy(true);
    setErrorBanner(null);
    setStatusBanner(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/v1/simulation-rooms/${selectedRoom.id}/lots/${activeLot.id}/bids`,
        {
          method: "POST",
          headers: authHeaders,
          body: JSON.stringify({
            franchise_code: bidFranchise,
            bid_amount_inr: Number(bidAmountInr),
            idempotency_key: bidIdemKey,
          }),
        },
      );
      const body = await res.json();
      if (!res.ok) {
        throw new Error(body.detail || "Bid rejected by server.");
      }
      setBidIdemKey(makeStableKey("bid"));
      setStatusBanner(
        `Bid accepted: ${bidFranchise} at ${formatInrCrores(body.bid_amount_inr)}`,
      );
      await loadRoomWorkspace(selectedRoom.id);
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Bid failed.");
      await loadRoomWorkspace(selectedRoom.id);
    } finally {
      setBusy(false);
    }
  }

  function handleClearSession() {
    if (wsRef.current) {
      wsRef.current.close(1000, "Signed out");
      wsRef.current = null;
    }
    setAuthToken("");
    setRooms([]);
    setSelectedRoomId("");
    setLots([]);
    setFranchises([]);
    setEvents([]);
    setBids([]);
    setRetentions([]);
    setPresence([]);
    setViewerIdentity(null);
    setLastSequence(0);
    lastSeqRef.current = 0;
    hasInitialSyncRef.current = false;
    seenEventsRef.current.clear();
    wasDisconnectedRef.current = false;
    setWsState("DISCONNECTED");
    setErrorBanner(null);
    setStatusBanner("Session cleared. Paste a verified Supabase JWT to reconnect.");
  }

  async function handleJoinRoomById(e: FormEvent) {
    e.preventDefault();
    const targetId = joinRoomIdInput.trim();
    if (!targetId) return;
    setBusy(true);
    setErrorBanner(null);
    setStatusBanner(null);
    try {
      const readHeaders: Record<string, string> = {};
      if (authToken.trim()) {
        readHeaders.Authorization = `Bearer ${authToken.trim()}`;
      }
      const res = await fetch(`${API_BASE}/api/v1/simulation-rooms/${encodeURIComponent(targetId)}`, {
        headers: readHeaders,
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(body.detail || "Unable to open requested simulation room.");
      }
      const loadedRoom = body as RoomListItem;
      setRooms((prev) =>
        prev.some((r) => r.id === loadedRoom.id)
          ? prev.map((r) => (r.id === loadedRoom.id ? loadedRoom : r))
          : [loadedRoom, ...prev],
      );
      setSelectedRoomId(loadedRoom.id);
      setJoinRoomIdInput("");
      setStatusBanner(`Joined room ${loadedRoom.room_code} (${loadedRoom.status}).`);
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Room lookup failed.");
    } finally {
      setBusy(false);
    }
  }

  async function handleAddRetention(e: FormEvent) {
    e.preventDefault();
    if (!selectedRoom || !retPlayerId) return;
    setBusy(true);
    setErrorBanner(null);
    setStatusBanner(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/v1/simulation-rooms/${selectedRoom.id}/retentions`,
        {
          method: "POST",
          headers: authHeaders,
          body: JSON.stringify({
            franchise_code: retFranchise,
            player_id: retPlayerId,
            slot_order: Number(retSlotOrder),
            player_category: retCategory,
            is_overseas: retOverseas,
            idempotency_key: retIdemKey,
          }),
        },
      );
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(body.detail || "Unable to apply player retention.");
      }
      setRetIdemKey(makeStableKey("ret"));
      await loadRoomWorkspace(selectedRoom.id, selectedRoom.mode?.code);
      setStatusBanner(
        `Retained slot #${body.slot_order} for ${retFranchise} (${formatInrCrores(body.deduction_inr ?? 0)} deducted).`,
      );
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Retention failed.");
    } finally {
      setBusy(false);
    }
  }

  async function handleReleaseRetention(retentionId: string) {
    if (!selectedRoom) return;
    setBusy(true);
    setErrorBanner(null);
    setStatusBanner(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/v1/simulation-rooms/${selectedRoom.id}/retentions/${retentionId}`,
        {
          method: "DELETE",
          headers: authHeaders,
        },
      );
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(body.detail || "Unable to release retention.");
      }
      await loadRoomWorkspace(selectedRoom.id, selectedRoom.mode?.code);
      setStatusBanner("Retention released and purse refund recorded in ledger.");
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Release retention failed.");
    } finally {
      setBusy(false);
    }
  }

  async function handleAssignMember(e: FormEvent) {
    e.preventDefault();
    if (!selectedRoom || !memberUserIdInput.trim()) return;
    setBusy(true);
    setErrorBanner(null);
    setStatusBanner(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/v1/simulation-rooms/${selectedRoom.id}/members`,
        {
          method: "POST",
          headers: authHeaders,
          body: JSON.stringify({
            user_id: memberUserIdInput.trim(),
            member_role: memberRoleInput,
            franchise_code: memberRoleInput === "participant" ? memberFranchiseInput : null,
          }),
        },
      );
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(body.detail || "Unable to assign room member.");
      }
      setMemberUserIdInput("");
      await loadRoomWorkspace(selectedRoom.id, selectedRoom.mode?.code);
      setStatusBanner(
        `Assigned ${body.user_id} as ${body.member_role}${memberRoleInput === "participant" ? ` (${memberFranchiseInput})` : ""}.`,
      );
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Member assignment failed.");
    } finally {
      setBusy(false);
    }
  }

  const wsBadgeStyle =
    wsState === "CONNECTED"
      ? "border-emerald-400/40 bg-emerald-500/15 text-emerald-200"
      : wsState === "RECONNECTING" || wsState === "CONNECTING"
        ? "border-amber-400/40 bg-amber-500/15 text-amber-200"
        : wsState === "AUTH_FAILED"
          ? "border-red-400/40 bg-red-500/15 text-red-200"
          : "border-white/15 bg-white/5 text-arena-muted";

  const roomStatus = selectedRoom?.status ?? "";
  const canGenerateLots = roomStatus === "DRAFT" || roomStatus === "WAITING" || roomStatus === "READY";
  const canOpenNextLot = roomStatus === "LIVE" && !activeLot;
  const isPreLock = roomStatus === "DRAFT" || roomStatus === "WAITING";
  const allowedTargets = new Set<string>(
    roomStatus === "DRAFT"
      ? ["WAITING", "READY", "CANCELLED"]
      : roomStatus === "WAITING"
        ? ["READY", "CANCELLED"]
        : roomStatus === "READY"
          ? ["LIVE", "CANCELLED"]
          : roomStatus === "LIVE"
            ? ["PAUSED", "COMPLETED", "CANCELLED"]
            : roomStatus === "PAUSED"
              ? ["LIVE", "COMPLETED", "CANCELLED"]
              : [],
  );

  return (
    <section id="auction-console" className="mx-auto max-w-7xl px-4 py-10 sm:px-6 sm:py-14">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="text-xs font-bold uppercase tracking-[.3em] text-arena-gold">
            Multiplayer WebSocket Sync &amp; Transactional Bidding
          </p>
          <h2 className="mt-3 text-3xl font-black">Live Auction Control &amp; Bidding Table</h2>
          <p className="mt-1 text-xs text-arena-muted">
            Paste a verified Supabase JWT to create or join an auction room, configure retentions, and bid in real time.
          </p>
        </div>
        <div className="w-full max-w-md space-y-1.5">
          <div className="flex items-center justify-between gap-2">
            <label htmlFor="arena-jwt-input" className="block text-[11px] font-semibold text-arena-muted">
              Verified Bearer JWT (Supabase Auth)
            </label>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => void loadRoomsAndRules()}
                className="text-[11px] font-semibold text-arena-gold hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
              >
                Refresh Rooms
              </button>
              {authToken.trim() && (
                <button
                  type="button"
                  onClick={handleClearSession}
                  className="text-[11px] font-semibold text-red-300 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-red-400"
                >
                  Sign Out / Clear Session
                </button>
              )}
            </div>
          </div>
          <input
            ref={tokenInputRef}
            id="arena-jwt-input"
            aria-label="Verified Bearer JWT (Supabase Auth)"
            type="password"
            value={authToken}
            onChange={(e) => setAuthToken(e.target.value)}
            placeholder="Paste Supabase Bearer JWT..."
            className="mt-1 w-full rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
          />
        </div>
      </div>

      <form
        onSubmit={handleCreateRoom}
        className="mt-6 grid gap-3 rounded-2xl border border-white/10 bg-arena-panel p-5 sm:grid-cols-2 lg:grid-cols-4"
      >
        <div className="flex flex-col gap-1">
          <label htmlFor="create-room-code" className="text-[10px] font-bold uppercase tracking-wider text-arena-muted">
            Room Code
          </label>
          <input
            id="create-room-code"
            aria-label="Room Code"
            type="text"
            value={roomCode}
            onChange={(e) => setRoomCode(e.target.value)}
            placeholder="ARENA-LIVE-01"
            className="rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white"
            required
          />
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="create-room-name" className="text-[10px] font-bold uppercase tracking-wider text-arena-muted">
            Room Name
          </label>
          <input
            id="create-room-name"
            aria-label="Room Name"
            type="text"
            value={roomName}
            onChange={(e) => setRoomName(e.target.value)}
            placeholder="IPL Live Auction Table"
            className="rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white"
            required
          />
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="create-room-mode" className="text-[10px] font-bold uppercase tracking-wider text-arena-muted">
            Mode Era
          </label>
          <select
            id="create-room-mode"
            aria-label="Mode Era"
            value={modeCode}
            onChange={(e) => setModeCode(e.target.value)}
            className="rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white"
          >
            <option value="vintage">Vintage Mode (2008–2017)</option>
            <option value="fiery">Fiery Mode (2018–2027)</option>
          </select>
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor="create-room-rule" className="text-[10px] font-bold uppercase tracking-wider text-arena-muted">
            Rule Profile
          </label>
          <select
            id="create-room-rule"
            aria-label="Rule Profile"
            value={ruleProfileId}
            onChange={(e) => setRuleProfileId(e.target.value)}
            className="rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white"
          >
            {rules.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name} v{r.version} ({r.status})
              </option>
            ))}
          </select>
        </div>
        <label className="flex items-center gap-2 text-xs text-arena-muted">
          <input
            type="checkbox"
            checked={isPrivateRoom}
            onChange={(e) => setIsPrivateRoom(e.target.checked)}
          />
          Private room
        </label>
        <label className="flex items-center gap-2 text-xs text-arena-muted">
          <input
            type="checkbox"
            checked={allowProvisional}
            onChange={(e) => setAllowProvisional(e.target.checked)}
          />
          Allow provisional 2027
        </label>
        <div className="sm:col-span-2 lg:col-span-2 flex items-center justify-end gap-2">
          {!authToken.trim() && (
            <span className="text-[11px] text-amber-300">JWT required to create</span>
          )}
          <button
            type="submit"
            disabled={busy || !ruleProfileId || !authToken.trim()}
            className="min-h-[38px] rounded-lg bg-arena-gold px-4 py-2 text-xs font-bold text-black hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-50"
          >
            Create room
          </button>
        </div>
      </form>

      <form
        onSubmit={handleJoinRoomById}
        className="mt-3 flex flex-wrap items-center gap-2 rounded-xl border border-white/10 bg-black/25 px-4 py-2.5 text-xs"
      >
        <label htmlFor="join-room-id-input" className="font-semibold text-arena-muted">
          Join Room by UUID:
        </label>
        <input
          id="join-room-id-input"
          aria-label="Join Room by UUID"
          type="text"
          value={joinRoomIdInput}
          onChange={(e) => setJoinRoomIdInput(e.target.value)}
          placeholder="Paste simulation room UUID (public or private member room)..."
          className="min-w-[220px] flex-1 rounded-lg border border-white/15 bg-black/40 px-3 py-1.5 text-xs text-white"
        />
        <button
          type="submit"
          disabled={busy || !joinRoomIdInput.trim()}
          className="min-h-[34px] rounded-lg border border-arena-gold/40 bg-arena-gold/10 px-3 py-1.5 font-bold text-arena-gold hover:bg-arena-gold/20 disabled:opacity-50"
        >
          Open Room
        </button>
      </form>

      {statusBanner && (
        <div
          role="status"
          aria-live="polite"
          className="mt-4 rounded-xl border border-emerald-400/30 bg-emerald-400/10 px-4 py-2.5 text-xs text-emerald-200"
        >
          {statusBanner}
        </div>
      )}
      {errorBanner && (
        <div
          role="alert"
          className="mt-4 rounded-xl border border-red-400/30 bg-red-500/10 px-4 py-2.5 text-xs text-red-200"
        >
          {errorBanner}
        </div>
      )}

      {rooms.length === 0 ? (
        <div className="mt-6 rounded-2xl border border-white/10 bg-arena-panel p-6 text-center sm:p-8">
          <p className="text-sm font-bold text-white">No simulation rooms loaded yet</p>
          <p className="mt-1.5 text-xs text-arena-muted">
            {authToken.trim()
              ? "Create your own free room above, refresh public/assigned rooms, or enter a room UUID shared by your host."
              : "Paste a Verified Bearer JWT above to create a room, enter a private table, or open a room by UUID."}
          </p>
          <div className="mt-4 flex flex-wrap justify-center gap-2">
            <button
              type="button"
              onClick={() => void loadRoomsAndRules()}
              className="min-h-[38px] rounded-lg border border-white/15 px-3.5 py-2 text-xs font-semibold text-white hover:bg-white/5"
            >
              Refresh Rooms
            </button>
            {!authToken.trim() && (
              <button
                type="button"
                onClick={() => tokenInputRef.current?.focus()}
                className="min-h-[38px] rounded-lg bg-arena-gold px-3.5 py-2 text-xs font-bold text-black hover:brightness-110"
              >
                Focus JWT Login
              </button>
            )}
          </div>
        </div>
      ) : (
        <div className="mt-6 space-y-6">
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-white/10 bg-arena-panel p-5">
            <div className="flex flex-wrap items-center gap-2.5">
              <select
                aria-label="Select Simulation Room"
                value={selectedRoomId}
                onChange={(e) => {
                  setSelectedRoomId(e.target.value);
                  setLotGenIdemKey(makeStableKey("lotgen"));
                  setBidIdemKey(makeStableKey("bid"));
                }}
                className="rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs font-bold text-white"
              >
                {rooms.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.room_code} — {r.name} [{r.status}] {r.is_private ? "(Private)" : "(Public)"}
                  </option>
                ))}
              </select>
              {selectedRoom && (
                <span className="rounded-full border border-arena-gold/40 px-3 py-1 text-xs font-bold text-arena-gold">
                  State: {selectedRoom.status}
                </span>
              )}
              <span className={`rounded-full border px-3 py-1 text-[11px] font-bold ${wsBadgeStyle}`}>
                WS: {wsState} · Seq #{lastSequence}
              </span>
              {viewerIdentity && (
                <span className="rounded-full border border-sky-400/30 bg-sky-500/10 px-3 py-1 text-[11px] font-semibold text-sky-200">
                  Identity: {viewerIdentity.member_role}
                  {viewerIdentity.franchise_code ? ` · ${viewerIdentity.franchise_code}` : ""}
                </span>
              )}
              {selectedRoom && (
                <button
                  type="button"
                  onClick={() => void requestAuthoritativeSnapshot(selectedRoom.id)}
                  className="rounded-lg border border-white/15 px-2.5 py-1 text-[11px] text-arena-muted hover:bg-white/5"
                >
                  Resync Snapshot
                </button>
              )}
              {selectedRoom && workspaceBridge?.onOpenSquadWorkspace && (
                <button
                  type="button"
                  onClick={() =>
                    workspaceBridge.onOpenSquadWorkspace?.(
                      "overview",
                      viewerIdentity?.franchise_code ?? bidFranchise,
                    )
                  }
                  className="rounded-lg border border-arena-gold/40 bg-arena-gold/10 px-2.5 py-1 text-[11px] font-bold text-arena-gold hover:bg-arena-gold/20"
                >
                  Squad &amp; Purse Dashboard
                </button>
              )}
              {selectedRoom?.status === "COMPLETED" && workspaceBridge?.onOpenSquadWorkspace && (
                <button
                  type="button"
                  onClick={() =>
                    workspaceBridge.onOpenSquadWorkspace?.(
                      "analysis",
                      viewerIdentity?.franchise_code ?? bidFranchise,
                    )
                  }
                  className="rounded-lg border border-emerald-400/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-bold text-emerald-200 hover:bg-emerald-500/25"
                >
                  View AI Auction Analysis
                </button>
              )}
            </div>

            {selectedRoom && (
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  disabled={busy || !canGenerateLots}
                  onClick={() =>
                    void runControllerPost(
                      `/api/v1/simulation-rooms/${selectedRoom.id}/generate-lots`,
                      { include_mode_pool: true, limit: 15, idempotency_key: lotGenIdemKey },
                      "Generated top 15 mode lots and locked retentions.",
                      true,
                    )
                  }
                  className="min-h-[36px] rounded-lg border border-white/15 px-3 py-1.5 text-xs font-semibold hover:bg-white/5 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  Generate Lots (15)
                </button>
                {(
                  [
                    ["WAITING", "Move WAITING"],
                    ["READY", "Lock & READY"],
                    ["LIVE", selectedRoom.status === "PAUSED" ? "Resume LIVE" : "Start LIVE"],
                    ["PAUSED", "Pause"],
                    ["COMPLETED", "Complete"],
                    ["CANCELLED", "Cancel"],
                  ] as const
                ).map(([target, label]) => (
                  <button
                    key={target}
                    type="button"
                    disabled={busy || !allowedTargets.has(target)}
                    onClick={() =>
                      void runControllerPost(
                        `/api/v1/simulation-rooms/${selectedRoom.id}/transition`,
                        { target_state: target, reason: `Controller action: ${target}` },
                        `Transitioned room to ${target}.`,
                      )
                    }
                    className="min-h-[36px] rounded-lg border border-arena-gold/30 px-3 py-1.5 text-xs font-semibold text-arena-gold hover:bg-arena-gold/10 disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    {label}
                  </button>
                ))}
                <button
                  type="button"
                  disabled={busy || !canOpenNextLot}
                  onClick={() =>
                    void runControllerPost(
                      `/api/v1/simulation-rooms/${selectedRoom.id}/lots/open-next`,
                      undefined,
                      "Opened next pending player lot.",
                    )
                  }
                  className="min-h-[36px] rounded-lg bg-arena-gold px-3 py-1.5 text-xs font-bold text-black hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  Open Next Lot
                </button>
              </div>
            )}
          </div>

          <div className="grid gap-6 lg:grid-cols-2">
            <div className="rounded-2xl border border-white/10 bg-arena-panel p-5">
              <h3 className="text-sm font-bold uppercase tracking-wider text-arena-gold">
                Active Lot &amp; Transactional Bidding
              </h3>
              {!activeLot ? (
                <p className="mt-4 text-xs text-arena-muted">
                  No OPEN or PAUSED lot right now. Ensure room is LIVE and click Open Next Lot.
                </p>
              ) : (
                <div className="mt-4 space-y-4">
                  <div className="rounded-xl border border-arena-gold/30 bg-black/30 p-4">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-lg font-black">
                        #{activeLot.sequence_number} {activeLot.player?.full_name ?? "Player"}
                      </span>
                      <span className="rounded bg-white/10 px-2 py-0.5 text-xs font-bold text-arena-gold">
                        {activeLot.lot_status}
                      </span>
                    </div>
                    <div
                      className={`mt-2 inline-block rounded border px-2.5 py-0.5 text-[11px] font-semibold ${describeProvenance(activeLot).style}`}
                    >
                      {describeProvenance(activeLot).label}
                    </div>
                    <div className="mt-2 grid grid-cols-2 gap-2 text-xs text-arena-muted">
                      <div>
                        Base Price: {formatInrCrores(activeLot.base_price_inr)}{" "}
                        {!activeLot.historical_base_price_verified && (
                          <span className="text-[10px] text-orange-300">(Sim/Fallback)</span>
                        )}
                      </div>
                      <div>Bids Accepted: {activeLot.bid_count}</div>
                      <div>
                        Highest Bid:{" "}
                        {activeLot.current_highest_bid_inr !== null
                          ? formatInrCrores(activeLot.current_highest_bid_inr)
                          : "No bids yet"}
                      </div>
                      <div>
                        Leader: {activeLot.current_highest_franchise?.code ?? "None"}
                      </div>
                      <div className="col-span-2 font-semibold text-white">
                        Server-Synced Countdown:{" "}
                        {activeLot.lot_status === "PAUSED"
                          ? `PAUSED (${((activeLot.paused_remaining_ms ?? 0) / 1000).toFixed(1)}s remaining)`
                          : displayCountdownSeconds !== null
                            ? `${displayCountdownSeconds.toFixed(1)}s remaining (deadline ${activeLot.timer_deadline_at})`
                            : "N/A"}
                      </div>
                    </div>
                  </div>

                  <form onSubmit={handlePlaceBid} className="grid gap-2 sm:grid-cols-3">
                    <select
                      aria-label="Bidding Franchise"
                      value={bidFranchise}
                      onChange={(e) => {
                        setBidFranchise(e.target.value);
                        setBidIdemKey(makeStableKey("bid"));
                      }}
                      className="rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white"
                    >
                      {franchises.map((f) => (
                        <option key={f.franchise.code} value={f.franchise.code}>
                          {f.franchise.code} ({formatInrCrores(f.remaining_purse_inr)})
                        </option>
                      ))}
                    </select>
                    <input
                      aria-label="Bid Amount INR"
                      type="number"
                      min="0"
                      step="500000"
                      value={bidAmountInr}
                      onChange={(e) => {
                        setBidAmountInr(e.target.value);
                        setBidIdemKey(makeStableKey("bid"));
                      }}
                      className="rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white"
                      required
                    />
                    <button
                      type="submit"
                      disabled={busy || activeLot.lot_status !== "OPEN"}
                      className="min-h-[38px] rounded-lg bg-arena-gold px-4 py-2 text-xs font-bold text-black hover:brightness-110 disabled:opacity-50"
                    >
                      Submit Valid Bid
                    </button>
                  </form>

                  <div className="flex flex-wrap gap-2">
                    <button
                      type="button"
                      disabled={busy || !selectedRoom || activeLot.lot_status !== "OPEN"}
                      onClick={() =>
                        selectedRoom &&
                        void runControllerPost(
                          `/api/v1/simulation-rooms/${selectedRoom.id}/lots/${activeLot.id}/finalize`,
                          { outcome: "SOLD", reason: "Hammer SOLD" },
                          "Finalized lot as SOLD and wrote ledger deduction.",
                        )
                      }
                      className="min-h-[36px] rounded-lg border border-emerald-400/40 px-3 py-1.5 text-xs font-bold text-emerald-300 hover:bg-emerald-400/10 disabled:opacity-50"
                    >
                      Finalize SOLD
                    </button>
                    <button
                      type="button"
                      disabled={busy || !selectedRoom || activeLot.lot_status !== "OPEN"}
                      onClick={() =>
                        selectedRoom &&
                        void runControllerPost(
                          `/api/v1/simulation-rooms/${selectedRoom.id}/lots/${activeLot.id}/finalize`,
                          { outcome: "UNSOLD", reason: "Hammer UNSOLD" },
                          "Finalized lot as UNSOLD.",
                        )
                      }
                      className="min-h-[36px] rounded-lg border border-orange-400/40 px-3 py-1.5 text-xs font-bold text-orange-300 hover:bg-orange-400/10 disabled:opacity-50"
                    >
                      Finalize UNSOLD
                    </button>
                    <button
                      type="button"
                      disabled={busy || !selectedRoom || activeLot.lot_status !== "OPEN"}
                      onClick={() =>
                        selectedRoom &&
                        void runControllerPost(
                          `/api/v1/simulation-rooms/${selectedRoom.id}/lots/${activeLot.id}/process-timeout`,
                          undefined,
                          "Processed lot timeout.",
                        )
                      }
                      className="min-h-[36px] rounded-lg border border-white/20 px-3 py-1.5 text-xs text-arena-muted hover:bg-white/5 disabled:opacity-50"
                    >
                      Process Timeout
                    </button>
                  </div>

                  {bids.length > 0 && (
                    <div className="border-t border-white/10 pt-3">
                      <p className="text-[11px] font-bold uppercase text-arena-muted">
                        Lot Bid History ({bids.length})
                      </p>
                      <div className="mt-2 max-h-36 space-y-1 overflow-y-auto text-xs">
                        {bids.map((b) => (
                          <div
                            key={b.id}
                            className="flex items-center justify-between rounded bg-black/25 px-2.5 py-1"
                          >
                            <span>
                              {b.franchise?.code ?? "Team"} · {formatInrCrores(b.bid_amount_inr)}
                            </span>
                            <span
                              className={
                                b.bid_status === "ACCEPTED" ? "text-emerald-300" : "text-red-300"
                              }
                            >
                              {b.bid_status}
                            </span>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>

            <div className="rounded-2xl border border-white/10 bg-arena-panel p-5">
              <div className="flex items-center justify-between">
                <h3 className="text-sm font-bold uppercase tracking-wider text-arena-gold">
                  Franchise Purses, Presence &amp; Events
                </h3>
                <span className="text-[11px] text-arena-muted">
                  Online: {presence.length}
                </span>
              </div>

              {presence.length > 0 && (
                <div className="mt-3 flex flex-wrap gap-1.5">
                  {presence.map((p) => (
                    <span
                      key={p.user_id}
                      className="rounded-full border border-emerald-400/25 bg-emerald-500/10 px-2.5 py-0.5 text-[11px] text-emerald-200"
                    >
                      {p.franchise_code ?? p.member_role} ({p.user_id})
                      {p.connection_count > 1 ? ` ×${p.connection_count}` : ""}
                    </span>
                  ))}
                </div>
              )}

              <div className="mt-3 grid grid-cols-1 gap-2 text-xs sm:grid-cols-2">
                {franchises.map((f) => (
                  <div
                    key={f.franchise.code}
                    className="rounded-lg border border-white/10 bg-black/25 px-3 py-2"
                  >
                    <div className="flex items-center justify-between font-bold text-white">
                      <span>{f.franchise.code}</span>
                      <span className="text-arena-gold">
                        {formatInrCrores(f.remaining_purse_inr)}
                      </span>
                    </div>
                    <div className="mt-1 text-[11px] text-arena-muted">
                      Squad {f.squad_size} ({f.overseas_count} OS) · Ledger{" "}
                      {f.ledger_reconciled ? "OK" : "ERR"}
                    </div>
                  </div>
                ))}
              </div>

              {events.length > 0 && (
                <div className="mt-4 border-t border-white/10 pt-3">
                  <p className="text-[11px] font-bold uppercase text-arena-muted">
                    Recent State &amp; Auction Events ({events.length})
                  </p>
                  <div className="mt-2 max-h-32 space-y-1 overflow-y-auto text-[11px] text-arena-muted">
                    {events.slice(-8).map((ev) => (
                      <div key={ev.id} className="rounded bg-black/25 px-2.5 py-1">
                        <span className="font-bold text-white">
                          {ev.sequence_number ? `#${ev.sequence_number} ` : ""}
                          {ev.event_type}
                        </span>
                        : {ev.reason}
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          </div>

          {selectedRoom && (
            <div className="grid gap-6 lg:grid-cols-2">
              <div className="rounded-2xl border border-white/10 bg-arena-panel p-5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-sm font-bold uppercase tracking-wider text-arena-gold">
                    Pre-Lock Retentions &amp; Purse Slabs
                  </h3>
                  <span className="text-[11px] text-arena-muted">
                    {retentions.length} active · {isPreLock ? "Editable (DRAFT/WAITING)" : "Locked"}
                  </span>
                </div>
                <form onSubmit={handleAddRetention} className="mt-3 grid gap-2 sm:grid-cols-2">
                  <select
                    aria-label="Retention Franchise"
                    value={retFranchise}
                    onChange={(e) => setRetFranchise(e.target.value)}
                    disabled={!isPreLock}
                    className="rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white disabled:opacity-50"
                  >
                    {franchises.map((f) => (
                      <option key={f.franchise.code} value={f.franchise.code}>
                        {f.franchise.code} ({formatInrCrores(f.remaining_purse_inr)})
                      </option>
                    ))}
                  </select>
                  <select
                    aria-label="Retention Player"
                    value={retPlayerId}
                    onChange={(e) => {
                      const nextId = e.target.value;
                      setRetPlayerId(nextId);
                      const picked = modePlayers.find((mp) => mp.player.id === nextId);
                      if (picked) {
                        setRetOverseas(
                          Boolean(picked.player.nationality_code && picked.player.nationality_code !== "IND"),
                        );
                      }
                    }}
                    disabled={!isPreLock || modePlayers.length === 0}
                    className="rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white disabled:opacity-50"
                  >
                    {modePlayers.map((mp) => (
                      <option key={mp.player.id} value={mp.player.id}>
                        {mp.player.full_name}{mp.role ? ` (${mp.role})` : ""}
                      </option>
                    ))}
                  </select>
                  <div className="grid grid-cols-2 gap-2">
                    <select
                      aria-label="Retention Slot Order"
                      value={retSlotOrder}
                      onChange={(e) => setRetSlotOrder(e.target.value)}
                      disabled={!isPreLock}
                      className="rounded-lg border border-white/15 bg-black/40 px-2.5 py-2 text-xs text-white disabled:opacity-50"
                    >
                      <option value="1">Slot 1</option>
                      <option value="2">Slot 2</option>
                      <option value="3">Slot 3</option>
                      <option value="4">Slot 4</option>
                      <option value="5">Slot 5</option>
                    </select>
                    <select
                      aria-label="Retention Category"
                      value={retCategory}
                      onChange={(e) => setRetCategory(e.target.value as "capped" | "uncapped")}
                      disabled={!isPreLock}
                      className="rounded-lg border border-white/15 bg-black/40 px-2.5 py-2 text-xs text-white disabled:opacity-50"
                    >
                      <option value="capped">Capped</option>
                      <option value="uncapped">Uncapped</option>
                    </select>
                  </div>
                  <div className="flex items-center justify-between gap-2">
                    <label className="flex items-center gap-1.5 text-xs text-arena-muted">
                      <input
                        type="checkbox"
                        checked={retOverseas}
                        onChange={(e) => setRetOverseas(e.target.checked)}
                        disabled={!isPreLock}
                      />
                      Overseas
                    </label>
                    <button
                      type="submit"
                      disabled={busy || !isPreLock || !retPlayerId || !authToken.trim()}
                      className="min-h-[36px] rounded-lg bg-arena-gold px-3 py-1.5 text-xs font-bold text-black hover:brightness-110 disabled:opacity-50"
                    >
                      Add Retention
                    </button>
                  </div>
                </form>

                {retentions.length > 0 && (
                  <div className="mt-3 max-h-36 space-y-1.5 overflow-y-auto text-xs">
                    {retentions.map((ret) => {
                      const pName =
                        ret.player_name ??
                        modePlayers.find((mp) => mp.player.id === ret.player_id)?.player.full_name ??
                        ret.player_id.slice(0, 8);
                      return (
                        <div
                          key={ret.id}
                          className="flex flex-wrap items-center justify-between gap-2 rounded bg-black/25 px-3 py-1.5"
                        >
                          <span>
                            <strong className="text-arena-gold">{ret.franchise_code}</strong> #{ret.slot_order}{" "}
                            {pName} · {ret.player_category} · {formatInrCrores(ret.deduction_inr)}
                          </span>
                          {!selectedRoom.retentions_locked && isPreLock && (
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() => void handleReleaseRetention(ret.id)}
                              className="rounded border border-red-400/40 px-2 py-0.5 text-[11px] text-red-300 hover:bg-red-500/10"
                            >
                              Release Retention
                            </button>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>

              <div className="rounded-2xl border border-white/10 bg-arena-panel p-5">
                <h3 className="text-sm font-bold uppercase tracking-wider text-arena-gold">
                  Controller Member &amp; Franchise Assignment
                </h3>
                <p className="mt-1 text-xs text-arena-muted">
                  Assign verified user IDs to franchises or observer seats for multiplayer bidding.
                </p>
                <form onSubmit={handleAssignMember} className="mt-3 grid gap-2 sm:grid-cols-2">
                  <input
                    aria-label="Member User ID"
                    type="text"
                    value={memberUserIdInput}
                    onChange={(e) => setMemberUserIdInput(e.target.value)}
                    placeholder="Supabase user ID (e.g. bidder-mi)"
                    className="rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white"
                    required
                  />
                  <select
                    aria-label="Member Role"
                    value={memberRoleInput}
                    onChange={(e) =>
                      setMemberRoleInput(e.target.value as "participant" | "viewer")
                    }
                    className="rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white"
                  >
                    <option value="participant">Franchise Owner (Participant)</option>
                    <option value="viewer">Viewer (Observer)</option>
                  </select>
                  <select
                    aria-label="Assigned Franchise"
                    value={memberFranchiseInput}
                    onChange={(e) => setMemberFranchiseInput(e.target.value)}
                    disabled={memberRoleInput !== "participant"}
                    className="rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white disabled:opacity-50"
                  >
                    {franchises.map((f) => (
                      <option key={f.franchise.code} value={f.franchise.code}>
                        {f.franchise.code}
                      </option>
                    ))}
                  </select>
                  <button
                    type="submit"
                    disabled={busy || !authToken.trim() || !memberUserIdInput.trim()}
                    className="min-h-[38px] rounded-lg border border-arena-gold/40 bg-arena-gold/10 px-4 py-2 text-xs font-bold text-arena-gold hover:bg-arena-gold/20 disabled:opacity-50"
                  >
                    Assign Member
                  </button>
                </form>
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
