"use client";

import { useCallback, useEffect, useState } from "react";

interface RetentionSlab {
  id: string;
  slot_order: number;
  player_category: string;
  deduction_inr: number;
  min_priority: number;
}

interface RuleProfile {
  id: string;
  season_id: string;
  mode_id: string | null;
  version: number;
  name: string;
  is_simulation_preset: boolean;
  purse_cap_inr: number;
  min_squad_size: number;
  max_squad_size: number;
  max_overseas_players: number;
  playing_xi_size: number;
  max_overseas_in_xi: number;
  max_retentions: number;
  max_capped_retentions: number | null;
  max_uncapped_retentions: number | null;
  max_overseas_retentions: number | null;
  max_rtm_cards: number;
  rtm_enabled: boolean;
  config_json: Record<string, unknown>;
  status: string;
  source_status: string;
}

interface RuleProfileWithSlabs extends RuleProfile {
  retention_slabs: RetentionSlab[];
}

interface SeasonOption {
  id: string;
  year: number;
  edition_code: string;
  display_name: string;
  status: string;
}

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

function formatCrores(inr: number): string {
  return `INR ${(inr / 10_000_000).toFixed(2)} Cr`;
}

export default function RulesPanel() {
  const [profiles, setProfiles] = useState<RuleProfileWithSlabs[]>([]);
  const [seasons, setSeasons] = useState<SeasonOption[]>([]);
  const [selectedId, setSelectedId] = useState<string>("");
  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [showCreate, setShowCreate] = useState(false);
  const [seasonId, setSeasonId] = useState("");
  const [modeCode, setModeCode] = useState("fiery");
  const [ruleName, setRuleName] = useState("Custom Simulation Ruleset");
  const [purseCrores, setPurseCrores] = useState("120");
  const [minSquad, setMinSquad] = useState("18");
  const [maxSquad, setMaxSquad] = useState("25");
  const [maxOverseas, setMaxOverseas] = useState("8");
  const [maxOverseasXi, setMaxOverseasXi] = useState("4");
  const [maxRetentions, setMaxRetentions] = useState("5");
  const [maxRtm, setMaxRtm] = useState("1");
  const [createStatus, setCreateStatus] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const loadRulesAndSeasons = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const [rulesRes, seasonsRes] = await Promise.all([
        fetch(`${API_BASE}/api/v1/rules?limit=50`),
        fetch(`${API_BASE}/api/v1/seasons?limit=30`),
      ]);
      if (!rulesRes.ok || !seasonsRes.ok) {
        throw new Error("Unable to load versioned rule profiles from backend.");
      }
      const rulesJson = await rulesRes.json();
      const seasonsJson = await seasonsRes.json();
      const loadedProfiles: RuleProfileWithSlabs[] = rulesJson.items ?? [];
      const loadedSeasons: SeasonOption[] = seasonsJson.items ?? [];

      setProfiles(loadedProfiles);
      setSeasons(loadedSeasons);
      if (loadedProfiles.length > 0) {
        setSelectedId((prev) =>
          prev && loadedProfiles.some((p) => p.id === prev) ? prev : loadedProfiles[0].id
        );
      }
      if (loadedSeasons.length > 0 && !seasonId) {
        const s2025 = loadedSeasons.find((s) => s.year === 2025) ?? loadedSeasons[0];
        setSeasonId(s2025.id);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to load rule profiles.");
    } finally {
      setLoading(false);
    }
  }, [seasonId]);

  useEffect(() => {
    loadRulesAndSeasons();
  }, [loadRulesAndSeasons]);

  const selectedProfile = profiles.find((p) => p.id === selectedId) ?? null;

  const handleCreateRule = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    setCreateStatus(null);
    try {
      const targetSeason = seasons.find((s) => s.id === seasonId);
      const isProvisional = targetSeason?.status === "provisional";
      const purseInr = Math.round(Number(purseCrores) * 100) * 100_000;

      const res = await fetch(`${API_BASE}/api/v1/rules`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          season_id: seasonId,
          mode_code: modeCode,
          name: ruleName,
          is_simulation_preset: true,
          purse_cap_inr: purseInr,
          min_squad_size: Number(minSquad),
          max_squad_size: Number(maxSquad),
          max_overseas_players: Number(maxOverseas),
          playing_xi_size: 11,
          max_overseas_in_xi: Number(maxOverseasXi),
          max_retentions: Number(maxRetentions),
          max_rtm_cards: Number(maxRtm),
          rtm_enabled: Number(maxRtm) > 0,
          status: isProvisional ? "provisional" : "published",
          source_status: isProvisional ? "UNVERIFIED" : "PARTIALLY_VERIFIED",
          config_json: {
            rule_origin: "user_configured_simulation",
            provisional: isProvisional,
          },
          slabs: [],
        }),
      });
      const body = await res.json();
      if (!res.ok) {
        throw new Error(body.detail ?? "Failed to create rule version.");
      }
      setCreateStatus(`Created ${body.name} (v${body.version}).`);
      setShowCreate(false);
      await loadRulesAndSeasons();
      setSelectedId(body.id);
    } catch (err) {
      setCreateStatus(err instanceof Error ? err.message : "Error creating rule version.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <section id="rules-engine" className="mx-auto max-w-7xl px-6 py-14">
      <div className="flex flex-col gap-4 md:flex-row md:items-end md:justify-between">
        <div>
          <p className="text-xs font-bold uppercase tracking-[.3em] text-arena-gold">
            Versioned rules &amp; retention engine
          </p>
          <h2 className="mt-3 text-3xl font-black">Purse, Squad, Playing XI &amp; Retention Rules</h2>
        </div>
        <button
          type="button"
          onClick={() => setShowCreate((prev) => !prev)}
          className="rounded-lg border border-arena-gold/40 bg-arena-panel px-4 py-2 text-xs font-bold text-arena-gold hover:bg-arena-gold/10"
        >
          {showCreate ? "Close rule builder" : "Create custom rule version"}
        </button>
      </div>

      {createStatus && (
        <div className="mt-4 rounded-xl border border-arena-gold/30 bg-arena-gold/10 px-4 py-3 text-xs text-arena-gold">
          {createStatus}
        </div>
      )}

      {showCreate && (
        <form
          onSubmit={handleCreateRule}
          className="mt-6 grid gap-4 rounded-2xl border border-white/10 bg-arena-panel p-6 sm:grid-cols-2 lg:grid-cols-4"
        >
          <div>
            <label htmlFor="rule-season-select" className="block text-[11px] text-arena-muted">Target Season</label>
            <select
              id="rule-season-select"
              value={seasonId}
              onChange={(e) => setSeasonId(e.target.value)}
              className="mt-1 w-full rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
            >
              {seasons.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.display_name} ({s.status})
                </option>
              ))}
            </select>
          </div>
          <div>
            <label htmlFor="rule-mode-select" className="block text-[11px] text-arena-muted">Simulation Mode</label>
            <select
              id="rule-mode-select"
              value={modeCode}
              onChange={(e) => setModeCode(e.target.value)}
              className="mt-1 w-full rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
            >
              <option value="vintage">Vintage Mode (2008–2017)</option>
              <option value="fiery">Fiery Mode (2018–2027)</option>
            </select>
          </div>
          <div>
            <label htmlFor="rule-name-input" className="block text-[11px] text-arena-muted">Ruleset Name</label>
            <input
              id="rule-name-input"
              type="text"
              value={ruleName}
              onChange={(e) => setRuleName(e.target.value)}
              required
              className="mt-1 w-full rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
            />
          </div>
          <div>
            <label htmlFor="rule-purse-input" className="block text-[11px] text-arena-muted">Team Purse (INR Crores)</label>
            <input
              id="rule-purse-input"
              type="number"
              min="1"
              step="1"
              value={purseCrores}
              onChange={(e) => setPurseCrores(e.target.value)}
              required
              className="mt-1 w-full rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
            />
          </div>
          <div>
            <label className="block text-[11px] text-arena-muted">Min / Max Squad Size</label>
            <div className="mt-1 flex gap-2">
              <input
                type="number"
                aria-label="Minimum squad size"
                min="11"
                value={minSquad}
                onChange={(e) => setMinSquad(e.target.value)}
                className="w-1/2 rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
              />
              <input
                type="number"
                aria-label="Maximum squad size"
                min="11"
                value={maxSquad}
                onChange={(e) => setMaxSquad(e.target.value)}
                className="w-1/2 rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
              />
            </div>
          </div>
          <div>
            <label className="block text-[11px] text-arena-muted">
              Max Overseas (Squad / XI)
            </label>
            <div className="mt-1 flex gap-2">
              <input
                type="number"
                aria-label="Max overseas in squad"
                min="0"
                value={maxOverseas}
                onChange={(e) => setMaxOverseas(e.target.value)}
                className="w-1/2 rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
              />
              <input
                type="number"
                aria-label="Max overseas in playing XI"
                min="0"
                max="11"
                value={maxOverseasXi}
                onChange={(e) => setMaxOverseasXi(e.target.value)}
                className="w-1/2 rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
              />
            </div>
          </div>
          <div>
            <label className="block text-[11px] text-arena-muted">Max Retentions / RTM Cards</label>
            <div className="mt-1 flex gap-2">
              <input
                type="number"
                aria-label="Max retentions"
                min="0"
                value={maxRetentions}
                onChange={(e) => setMaxRetentions(e.target.value)}
                className="w-1/2 rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
              />
              <input
                type="number"
                aria-label="Max RTM cards"
                min="0"
                value={maxRtm}
                onChange={(e) => setMaxRtm(e.target.value)}
                className="w-1/2 rounded-lg border border-white/15 bg-black/40 px-3 py-2 text-xs text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
              />
            </div>
          </div>
          <div className="flex items-end">
            <button
              type="submit"
              disabled={submitting}
              className="w-full rounded-lg bg-arena-gold px-4 py-2 text-xs font-bold text-black hover:brightness-110 disabled:opacity-50"
            >
              {submitting ? "Saving..." : "Save rule version"}
            </button>
          </div>
        </form>
      )}

      {errorMsg && (
        <div role="alert" className="mt-6 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-500/30 bg-red-500/10 p-4 text-xs text-red-200">
          <span>{errorMsg}</span>
          <button
            type="button"
            onClick={() => void loadRulesAndSeasons()}
            className="rounded-lg border border-red-300/40 px-3 py-1.5 font-bold text-white hover:bg-red-500/20"
          >
            Retry
          </button>
        </div>
      )}

      {loading ? (
        <div className="mt-6 rounded-2xl border border-white/10 bg-arena-panel p-6 text-sm text-arena-muted">
          Loading rule profiles...
        </div>
      ) : (
        <div className="mt-6 grid gap-6 lg:grid-cols-[320px_1fr]">
          <div className="space-y-2.5">
            {profiles.map((p) => (
              <button
                key={p.id}
                type="button"
                aria-pressed={p.id === selectedId}
                onClick={() => setSelectedId(p.id)}
                className={`w-full rounded-xl border p-4 text-left transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold ${
                  p.id === selectedId
                    ? "border-arena-gold bg-arena-gold/10"
                    : "border-white/10 bg-arena-panel hover:bg-white/5"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-sm font-bold text-white">{p.name}</span>
                  <span className="rounded bg-white/10 px-2 py-0.5 text-[10px] font-bold text-arena-gold">
                    v{p.version}
                  </span>
                </div>
                <div className="mt-1.5 flex items-center justify-between text-[11px] text-arena-muted">
                  <span>{formatCrores(p.purse_cap_inr)}</span>
                  <span className="uppercase">{p.status}</span>
                </div>
              </button>
            ))}
          </div>

          {selectedProfile && (
            <div className="rounded-2xl border border-white/10 bg-arena-panel p-6">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h3 className="text-xl font-black">
                    {selectedProfile.name} (v{selectedProfile.version})
                  </h3>
                  <p className="mt-1 text-xs text-arena-muted">
                    {selectedProfile.status === "provisional"
                      ? "Provisional unverified placeholder — subject to official BCCI/IPL release."
                      : selectedProfile.is_simulation_preset
                        ? "Configurable simulation default preset — applies to rooms choosing this version, not claimed as official rules for every historical year."
                        : "Versioned season rule profile"}
                  </p>
                </div>
                <div className="flex gap-2 text-[11px]">
                  <span className="rounded-full border border-white/15 px-3 py-1 uppercase text-arena-gold">
                    {selectedProfile.status}
                  </span>
                  <span className="rounded-full border border-white/15 px-3 py-1 text-arena-muted">
                    {selectedProfile.source_status}
                  </span>
                </div>
              </div>

              {selectedProfile.status === "provisional" && (
                <div className="mt-4 rounded-xl border border-orange-400/30 bg-orange-400/10 px-4 py-3 text-xs text-orange-200">
                  Provisional 2027 Placeholder: Official BCCI/IPL 2027 purse, retention, and squad
                  rules have not been verified yet.
                </div>
              )}

              <div className="mt-5 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
                <div className="rounded-xl border border-white/10 bg-black/30 p-3">
                  <div className="text-[11px] text-arena-muted">Team Purse</div>
                  <div className="mt-1 text-sm font-black text-arena-gold">
                    {formatCrores(selectedProfile.purse_cap_inr)}
                  </div>
                </div>
                <div className="rounded-xl border border-white/10 bg-black/30 p-3">
                  <div className="text-[11px] text-arena-muted">Squad Range</div>
                  <div className="mt-1 text-sm font-black">
                    {selectedProfile.min_squad_size}–{selectedProfile.max_squad_size}
                  </div>
                </div>
                <div className="rounded-xl border border-white/10 bg-black/30 p-3">
                  <div className="text-[11px] text-arena-muted">Max Overseas</div>
                  <div className="mt-1 text-sm font-black">
                    {selectedProfile.max_overseas_players}
                  </div>
                </div>
                <div className="rounded-xl border border-white/10 bg-black/30 p-3">
                  <div className="text-[11px] text-arena-muted">Playing XI (OS)</div>
                  <div className="mt-1 text-sm font-black">
                    {selectedProfile.playing_xi_size} ({selectedProfile.max_overseas_in_xi} OS)
                  </div>
                </div>
                <div className="rounded-xl border border-white/10 bg-black/30 p-3">
                  <div className="text-[11px] text-arena-muted">Max Retentions</div>
                  <div className="mt-1 text-sm font-black">{selectedProfile.max_retentions}</div>
                </div>
                <div className="rounded-xl border border-white/10 bg-black/30 p-3">
                  <div className="text-[11px] text-arena-muted">RTM Cards</div>
                  <div className="mt-1 text-sm font-black">
                    {selectedProfile.rtm_enabled ? selectedProfile.max_rtm_cards : "Disabled"}
                  </div>
                </div>
              </div>

              <div className="mt-6 border-t border-white/10 pt-5">
                <h4 className="text-xs font-bold uppercase tracking-[.2em] text-arena-muted">
                  Configured Retention Price Slabs ({selectedProfile.retention_slabs.length})
                </h4>
                {selectedProfile.retention_slabs.length === 0 ? (
                  <p className="mt-2 text-xs text-arena-muted">
                    No fixed slabs configured on this version; custom per-retention deductions apply.
                  </p>
                ) : (
                  <div className="mt-3 grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                    {selectedProfile.retention_slabs.map((slab) => (
                      <div
                        key={slab.id}
                        className="rounded-xl border border-white/10 bg-black/30 px-3 py-2.5 text-xs"
                      >
                        <div className="font-bold text-white">
                          Slot {slab.slot_order} ({slab.player_category})
                        </div>
                        <div className="mt-1 text-arena-gold">
                          {formatCrores(slab.deduction_inr)}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
