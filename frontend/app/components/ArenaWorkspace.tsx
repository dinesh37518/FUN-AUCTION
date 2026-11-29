"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import AuctionAnalysisPanel from "./AuctionAnalysisPanel";
import AuctionRoomPanel, { AuctionWorkspaceBridge, WsConnState } from "./AuctionRoomPanel";
import SquadReportsPanel, {
  RealtimeSyncSignal,
  SquadRealtimeSyncState,
  SquadSectionId,
  WorkspaceSyncPhase,
} from "./SquadReportsPanel";
import {
  FranchiseSummaryRow,
  RealtimeEnvelope,
  RoomListItem,
  SnapshotPayload,
  ViewerIdentity,
  advanceMonotonicSequence,
  mapRealtimeEventToInvalidations,
} from "../lib/auctionSync";
import { createStaleRequestGuard, fetchRoomSyncStatus } from "../lib/squadReportsApi";

type WorkspaceArea = "auction" | "analysis" | SquadSectionId;

const VALID_WORKSPACE_AREAS: ReadonlySet<WorkspaceArea> = new Set([
  "auction",
  "analysis",
  "overview",
  "squad",
  "validation",
  "purse",
  "franchise_report",
  "auction_report",
]);

export function parseWorkspaceViewParam(search: string): WorkspaceArea {
  if (!search) return "auction";
  const params = new URLSearchParams(search.startsWith("?") ? search : `?${search}`);
  const raw = params.get("view") as WorkspaceArea | null;
  if (raw && VALID_WORKSPACE_AREAS.has(raw)) {
    return raw;
  }
  return "auction";
}

const PERIODIC_SYNC_INTERVAL_MS = 25_000;

export default function ArenaWorkspace() {
  const [activeArea, setActiveArea] = useState<WorkspaceArea>(() => {
    if (typeof window === "undefined") return "auction";
    return parseWorkspaceViewParam(window.location.search);
  });
  const [authToken, setAuthToken] = useState("");
  const [rooms, setRooms] = useState<RoomListItem[]>([]);
  const [selectedRoomId, setSelectedRoomId] = useState("");
  const [franchises, setFranchises] = useState<FranchiseSummaryRow[]>([]);
  const [selectedFranchiseCode, setSelectedFranchiseCode] = useState("CSK");
  const [viewerIdentity, setViewerIdentity] = useState<ViewerIdentity | null>(null);
  const [lastSequence, setLastSequence] = useState<number>(0);

  const [wsState, setWsState] = useState<WsConnState>("DISCONNECTED");
  const [isOnline, setIsOnline] = useState<boolean>(() =>
    typeof navigator === "undefined" ? true : navigator.onLine,
  );
  const [isSynchronizing, setIsSynchronizing] = useState(false);
  const [isStale, setIsStale] = useState(false);
  const [snapshotRefreshedAt, setSnapshotRefreshedAt] = useState<string | null>(null);
  const [syncError, setSyncError] = useState<string | null>(null);
  const [lastSignal, setLastSignal] = useState<RealtimeSyncSignal | null>(null);

  const signalNonceRef = useRef(0);
  const syncGuardRef = useRef(createStaleRequestGuard());
  const reconcileInFlightRef = useRef(false);
  const snapshotTriggerRef = useRef<
    ((roomId: string, note?: string) => Promise<void>) | null
  >(null);
  const authFocusTriggerRef = useRef<(() => void) | null>(null);
  const lastSequenceRef = useRef(lastSequence);
  const activeFranchiseRef = useRef(selectedFranchiseCode);

  const navigateArea = useCallback((nextArea: WorkspaceArea, pushHistory = true) => {
    setActiveArea(nextArea);
    if (pushHistory && typeof window !== "undefined") {
      const url = new URL(window.location.href);
      if (nextArea === "auction") {
        url.searchParams.delete("view");
      } else {
        url.searchParams.set("view", nextArea);
      }
      const nextUrl = `${url.pathname}${url.search}${url.hash}`;
      if (nextUrl !== `${window.location.pathname}${window.location.search}${window.location.hash}`) {
        window.history.pushState({ view: nextArea }, "", nextUrl);
      }
    }
  }, []);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onPopState = () => {
      setActiveArea(parseWorkspaceViewParam(window.location.search));
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  useEffect(() => {
    lastSequenceRef.current = lastSequence;
  }, [lastSequence]);

  useEffect(() => {
    activeFranchiseRef.current = viewerIdentity?.franchise_code ?? selectedFranchiseCode;
  }, [viewerIdentity?.franchise_code, selectedFranchiseCode]);

  useEffect(() => {
    const guard = syncGuardRef.current;
    return () => guard.abortAll();
  }, []);

  const selectedRoom = useMemo(
    () => rooms.find((r) => r.id === selectedRoomId) ?? null,
    [rooms, selectedRoomId],
  );

  // Clear stale room signals immediately when switching rooms
  const handleSelectedRoomIdChange = useCallback((nextRoomId: string) => {
    setSelectedRoomId((prev) => {
      if (prev !== nextRoomId) {
        syncGuardRef.current.abortAll();
        reconcileInFlightRef.current = false;
        setLastSequence(0);
        lastSequenceRef.current = 0;
        setLastSignal(null);
        setSnapshotRefreshedAt(null);
        setSyncError(null);
        setIsStale(false);
      }
      return nextRoomId;
    });
  }, []);

  const emitInvalidationSignal = useCallback(
    (
      eventInput: {
        event_type: string;
        to_state?: string | null;
        payload?: Record<string, unknown>;
        metadata_json?: Record<string, unknown>;
      },
      sequenceNumber: number | null,
      receivedAt: string,
    ) => {
      const plan = mapRealtimeEventToInvalidations(eventInput, activeFranchiseRef.current);
      if (plan.scopes.size === 0 && !plan.requiresFullReconcile) {
        return;
      }
      signalNonceRef.current += 1;
      setLastSignal({
        nonce: signalNonceRef.current,
        plan,
        sequenceNumber,
        receivedAt,
      });
    },
    [],
  );

  const handleRealtimeEnvelope = useCallback(
    (envelope: RealtimeEnvelope) => {
      setIsStale(false);
      setSyncError(null);
      if (envelope.event_type === "ROOM_SYNC" || envelope.event_type === "ROOM_SNAPSHOT_REQUIRED") {
        setSnapshotRefreshedAt(envelope.server_timestamp);
      }
      emitInvalidationSignal(envelope, envelope.sequence_number, envelope.server_timestamp);
    },
    [emitInvalidationSignal],
  );

  const handleSnapshotApplied = useCallback((snap: SnapshotPayload) => {
    setIsStale(false);
    setSyncError(null);
    setSnapshotRefreshedAt(snap.server_timestamp);
    setLastSequence((prev) => advanceMonotonicSequence(prev, snap.latest_sequence));
  }, []);

  const handleSnapshotTriggerReady = useCallback(
    (trigger: (roomId: string, note?: string) => Promise<void>) => {
      snapshotTriggerRef.current = trigger;
    },
    [],
  );

  const handleAuthFocusReady = useCallback((trigger: () => void) => {
    authFocusTriggerRef.current = trigger;
  }, []);

  const handleAuthTokenChange = useCallback((nextToken: string) => {
    setAuthToken(nextToken);
    if (!nextToken.trim()) {
      syncGuardRef.current.abortAll();
      reconcileInFlightRef.current = false;
      setLastSequence(0);
      lastSequenceRef.current = 0;
      setSnapshotRefreshedAt(null);
      setSyncError(null);
      setIsStale(false);
      setLastSignal(null);
    }
  }, []);

  const reconcileRoomState = useCallback(async () => {
    if (!selectedRoomId || !authToken.trim() || reconcileInFlightRef.current) {
      return;
    }
    if (typeof navigator !== "undefined" && !navigator.onLine) {
      setIsOnline(false);
      setIsStale(true);
      return;
    }

    reconcileInFlightRef.current = true;
    setIsSynchronizing(true);
    const handle = syncGuardRef.current.begin(`sync:${selectedRoomId}`);
    try {
      const statusRes = await fetchRoomSyncStatus({
        authToken,
        roomId: selectedRoomId,
        sinceSequence: lastSequenceRef.current,
        signal: handle.signal,
      });
      if (!handle.isLatest()) return;

      setIsStale(false);
      setSyncError(null);

      if (statusRes.snapshot_required) {
        if (snapshotTriggerRef.current) {
          await snapshotTriggerRef.current(
            selectedRoomId,
            "Periodic / resume reconciliation refreshed room snapshot from PostgreSQL.",
          );
        }
        setSnapshotRefreshedAt(statusRes.server_timestamp);
        emitInvalidationSignal(
          { event_type: "ROOM_SYNC" },
          statusRes.latest_sequence,
          statusRes.server_timestamp,
        );
      } else if (statusRes.missed_events.length > 0) {
        let maxSeq = lastSequenceRef.current;
        for (const ev of statusRes.missed_events) {
          maxSeq = advanceMonotonicSequence(maxSeq, ev.sequence_number);
          emitInvalidationSignal(
            {
              event_type: ev.event_type,
              to_state: ev.to_state,
              metadata_json: ev.metadata_json,
            },
            ev.sequence_number,
            ev.created_at,
          );
        }
        setLastSequence(maxSeq);
        lastSequenceRef.current = maxSeq;
        setSnapshotRefreshedAt(statusRes.server_timestamp);
      } else if (statusRes.latest_sequence > lastSequenceRef.current) {
        setLastSequence(statusRes.latest_sequence);
        lastSequenceRef.current = statusRes.latest_sequence;
      }
    } catch (err) {
      if (err instanceof Error && err.name === "AbortError") {
        return;
      }
      if (!handle.isLatest()) return;
      setIsStale(true);
      setSyncError(
        err instanceof Error ? err.message : "Failed to reconcile room sequence with server.",
      );
    } finally {
      reconcileInFlightRef.current = false;
      if (handle.isLatest()) {
        setIsSynchronizing(false);
      }
    }
  }, [selectedRoomId, authToken, emitInvalidationSignal]);

  // Periodic background sequence check (25s) while room is selected & visible
  useEffect(() => {
    if (!selectedRoomId || !authToken.trim()) return;
    const interval = setInterval(() => {
      if (typeof document !== "undefined" && document.visibilityState !== "visible") {
        return;
      }
      void reconcileRoomState();
    }, PERIODIC_SYNC_INTERVAL_MS);
    return () => clearInterval(interval);
  }, [selectedRoomId, authToken, reconcileRoomState]);

  // Browser tab resume, window focus, and network online/offline recovery
  useEffect(() => {
    if (typeof window === "undefined") return;
    const onOnline = () => {
      setIsOnline(true);
      void reconcileRoomState();
    };
    const onOffline = () => {
      setIsOnline(false);
      setIsStale(true);
    };
    const onVisibilityOrFocus = () => {
      if (document.visibilityState === "visible") {
        void reconcileRoomState();
      }
    };
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    window.addEventListener("focus", onVisibilityOrFocus);
    document.addEventListener("visibilitychange", onVisibilityOrFocus);
    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
      window.removeEventListener("focus", onVisibilityOrFocus);
      document.removeEventListener("visibilitychange", onVisibilityOrFocus);
    };
  }, [reconcileRoomState]);

  const syncPhase: WorkspaceSyncPhase = useMemo(() => {
    if (!isOnline || wsState === "AUTH_FAILED" || wsState === "DISCONNECTED") {
      return isStale ? "stale" : "offline";
    }
    if (wsState === "RECONNECTING" || wsState === "CONNECTING") {
      return "reconnecting";
    }
    if (isSynchronizing) {
      return "synchronizing";
    }
    if (isStale) {
      return "stale";
    }
    if (snapshotRefreshedAt) {
      return "snapshot_refreshed";
    }
    return "connected";
  }, [isOnline, wsState, isSynchronizing, isStale, snapshotRefreshedAt]);

  const realtimeSyncState: SquadRealtimeSyncState = useMemo(
    () => ({
      wsState,
      syncPhase,
      isSynchronizing,
      isStale,
      lastSnapshotAt: snapshotRefreshedAt,
      syncError,
      lastSignal,
      onReconcileNow: () => void reconcileRoomState(),
    }),
    [
      wsState,
      syncPhase,
      isSynchronizing,
      isStale,
      snapshotRefreshedAt,
      syncError,
      lastSignal,
      reconcileRoomState,
    ],
  );

  const handleOpenSquadWorkspace = useCallback(
    (
      section: "overview" | "squad" | "validation" | "purse" | "analysis",
      franchiseCode?: string,
    ) => {
      if (franchiseCode) {
        setSelectedFranchiseCode(franchiseCode);
      }
      navigateArea(section);
    },
    [navigateArea],
  );

  const handleViewerIdentityChange = useCallback((identity: ViewerIdentity | null) => {
    setViewerIdentity(identity);
    if (identity?.franchise_code) {
      setSelectedFranchiseCode(identity.franchise_code);
    }
  }, []);

  const workspaceBridge: AuctionWorkspaceBridge = useMemo(
    () => ({
      onAuthTokenChange: handleAuthTokenChange,
      onRoomsChange: setRooms,
      onSelectedRoomIdChange: handleSelectedRoomIdChange,
      onFranchisesChange: setFranchises,
      onSelectedFranchiseCodeChange: setSelectedFranchiseCode,
      onViewerIdentityChange: handleViewerIdentityChange,
      onLastSequenceChange: setLastSequence,
      onWsStateChange: setWsState,
      onRealtimeEnvelope: handleRealtimeEnvelope,
      onSnapshotApplied: handleSnapshotApplied,
      onSnapshotTriggerReady: handleSnapshotTriggerReady,
      onAuthFocusReady: handleAuthFocusReady,
      onOpenSquadWorkspace: handleOpenSquadWorkspace,
      externalFranchiseCode: selectedFranchiseCode,
      externalSequenceSync: lastSequence,
    }),
    [
      handleAuthTokenChange,
      handleSelectedRoomIdChange,
      handleViewerIdentityChange,
      handleRealtimeEnvelope,
      handleSnapshotApplied,
      handleSnapshotTriggerReady,
      handleAuthFocusReady,
      handleOpenSquadWorkspace,
      selectedFranchiseCode,
      lastSequence,
    ],
  );

  const navButtons: Array<{ id: WorkspaceArea; label: string }> = [
    { id: "auction", label: "Live Auction Room" },
    { id: "overview", label: "Squad Builder" },
    { id: "validation", label: "Squad Validation" },
    { id: "purse", label: "Purse Dashboard" },
    { id: "analysis", label: "AI Auction Analysis" },
  ];

  const isAuctionActive = activeArea === "auction";
  const isAnalysisActive = activeArea === "analysis";
  const squadSection: SquadSectionId =
    isAuctionActive || isAnalysisActive ? "overview" : activeArea;

  return (
    <div id="arena-workspace">
      <div className="mx-auto max-w-7xl px-4 pt-4 sm:px-6">
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-white/10 bg-arena-panel/80 px-4 py-3">
          <nav aria-label="Workspace Views" className="flex flex-wrap items-center gap-2">
            {navButtons.map((btn) => {
              const active =
                btn.id === activeArea ||
                (btn.id === "overview" &&
                  (activeArea === "squad" ||
                    activeArea === "franchise_report" ||
                    activeArea === "auction_report"));
              return (
                <button
                  key={btn.id}
                  type="button"
                  aria-current={active ? "page" : undefined}
                  onClick={() => navigateArea(btn.id)}
                  className={`min-h-[38px] rounded-lg px-3.5 py-2 text-xs font-bold transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold ${
                    active
                      ? "bg-arena-gold text-black"
                      : "border border-white/15 bg-black/30 text-arena-muted hover:text-white"
                  }`}
                >
                  {btn.label}
                </button>
              );
            })}
          </nav>
          <div className="flex flex-wrap items-center gap-2 text-[11px] text-arena-muted">
            <span>
              Room: <strong className="text-white">{selectedRoom?.room_code ?? "None"}</strong>
            </span>
            <span>·</span>
            <span>
              Franchise:{" "}
              <strong className="text-arena-gold">
                {viewerIdentity?.franchise_code ?? selectedFranchiseCode}
              </strong>
            </span>
            <span>·</span>
            <span>Seq #{lastSequence}</span>
            <span>·</span>
            <span
              className={`rounded-full border px-2 py-0.5 text-[10px] font-bold ${
                syncPhase === "connected" || syncPhase === "snapshot_refreshed"
                  ? "border-emerald-400/35 bg-emerald-500/10 text-emerald-200"
                  : syncPhase === "reconnecting" || syncPhase === "synchronizing"
                    ? "border-amber-400/35 bg-amber-500/10 text-amber-200"
                    : "border-red-400/35 bg-red-500/10 text-red-200"
              }`}
            >
              {syncPhase === "connected"
                ? "Connected"
                : syncPhase === "snapshot_refreshed"
                  ? "Snapshot refreshed"
                  : syncPhase === "synchronizing"
                    ? "Synchronizing"
                    : syncPhase === "reconnecting"
                      ? "Reconnecting"
                      : syncPhase === "stale"
                        ? "Stale"
                        : "Offline"}
            </span>
            <span>·</span>
            <span>{authToken.trim() ? "JWT Set" : "Unauthenticated"}</span>
          </div>
        </div>
      </div>

      {/* Keep AuctionRoomPanel mounted so active WebSocket & sequence state persist when checking squads or analysis */}
      <div className={isAuctionActive ? "block" : "hidden"}>
        <AuctionRoomPanel workspaceBridge={workspaceBridge} />
      </div>

      {isAnalysisActive && (
        <AuctionAnalysisPanel
          authToken={authToken}
          selectedRoom={selectedRoom}
          selectedFranchiseCode={selectedFranchiseCode}
          onSelectFranchiseCode={setSelectedFranchiseCode}
          viewerIdentity={viewerIdentity}
          lastSequence={lastSequence}
          realtimeSync={realtimeSyncState}
          onReturnToAuctionRoom={() => {
            navigateArea("auction");
            if (!authToken.trim()) {
              setTimeout(() => authFocusTriggerRef.current?.(), 0);
            }
          }}
        />
      )}

      {!isAuctionActive && !isAnalysisActive && (
        <SquadReportsPanel
          authToken={authToken}
          selectedRoom={selectedRoom}
          franchises={franchises}
          selectedFranchiseCode={selectedFranchiseCode}
          onSelectFranchiseCode={setSelectedFranchiseCode}
          viewerIdentity={viewerIdentity}
          lastSequence={lastSequence}
          activeSection={squadSection}
          onSectionChange={(next) => navigateArea(next)}
          onReturnToAuctionRoom={() => {
            navigateArea("auction");
            if (!authToken.trim()) {
              setTimeout(() => authFocusTriggerRef.current?.(), 0);
            }
          }}
          realtimeSync={realtimeSyncState}
        />
      )}
    </div>
  );
}
