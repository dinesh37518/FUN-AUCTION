import ArenaWorkspace from "./components/ArenaWorkspace";
import ModeExplorer from "./components/ModeExplorer";
import RulesPanel from "./components/RulesPanel";

const franchises = [
  ["CSK", "Chennai Super Kings"], ["MI", "Mumbai Indians"],
  ["RCB", "Royal Challengers Bengaluru"], ["KKR", "Kolkata Knight Riders"],
  ["SRH", "Sunrisers Hyderabad"], ["RR", "Rajasthan Royals"],
  ["DC", "Delhi Capitals"], ["PBKS", "Punjab Kings"],
  ["GT", "Gujarat Titans"], ["LSG", "Lucknow Super Giants"]
];

export default function Home() {
  return (
    <main className="min-h-screen overflow-x-hidden">
      <header className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-6 py-6">
        <div className="text-lg font-black tracking-widest text-arena-gold">IPL <span className="text-white">AUCTION ARENA</span></div>
        <div className="flex flex-wrap items-center gap-2">
          <a
            href="#arena-workspace"
            className="rounded-full bg-arena-gold px-4 py-2 text-xs font-bold text-black transition hover:brightness-110 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
          >
            Open Arena
          </a>
          <span className="rounded-full border border-white/15 px-4 py-2 text-xs text-arena-muted">FREE MULTIPLAYER PLATFORM</span>
        </div>
      </header>

      <section className="mx-auto grid max-w-7xl gap-12 px-6 pb-20 pt-16 md:grid-cols-[1.2fr_.8fr] md:items-center">
        <div>
          <p className="mb-5 text-xs font-bold uppercase tracking-[.35em] text-arena-gold">The ultimate auction experience</p>
          <h1 className="max-w-3xl text-5xl font-black leading-[1.05] tracking-tight md:text-7xl">
            BUILD YOUR SQUAD.<br/><span className="text-arena-gold">OWN THE AUCTION.</span>
          </h1>
          <p className="mt-7 max-w-xl text-lg leading-8 text-arena-muted">
            Create your franchise strategy, compete in live multiplayer auctions, and build a squad worthy of the trophy.
          </p>
          <div className="mt-9 flex flex-wrap gap-4">
            <a href="#arena-workspace" className="rounded-lg bg-arena-gold px-6 py-3 font-bold text-black transition hover:brightness-110 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold">Enter Auction Arena</a>
            <a href="#mode-explorer" className="rounded-lg border border-white/15 px-6 py-3 font-semibold hover:bg-white/5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold">Explore modes &amp; data</a>
            <a href="#franchises" className="rounded-lg border border-white/15 px-6 py-3 font-semibold hover:bg-white/5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold">View franchises</a>
          </div>
        </div>
        <div className="rounded-3xl border border-arena-gold/20 bg-gradient-to-br from-arena-panel to-black p-8 shadow-2xl shadow-black/40">
          <div className="text-xs font-bold tracking-[.3em] text-arena-gold">YOUR AUCTION. YOUR STRATEGY.</div>
          <div className="mt-8 grid grid-cols-2 gap-3">
            {["10 franchise slots", "Live bidding", "Custom rooms", "Squad strategy"].map((item) => (
              <div key={item} className="rounded-xl border border-white/10 bg-white/[.03] p-4 text-sm font-semibold">{item}</div>
            ))}
          </div>
          <div className="mt-8 border-t border-white/10 pt-6">
            <p className="text-sm text-arena-muted">Choose your era</p>
            <p className="mt-2 text-2xl font-black">Vintage <span className="text-arena-gold">/</span> Modern</p>
            <p className="mt-2 text-xs text-arena-muted">Season rules and player pools will be configured per edition.</p>
          </div>
        </div>
      </section>

      <section id="editions" className="mx-auto max-w-7xl px-6 py-14">
        <p className="text-xs font-bold uppercase tracking-[.3em] text-arena-gold">Choose your battlefield</p>
        <h2 className="mt-3 text-3xl font-black">Two eras. One arena.</h2>
        <div className="mt-7 grid gap-5 md:grid-cols-2">
          <article className="rounded-2xl border border-white/10 bg-arena-panel p-7">
            <p className="text-xs tracking-widest text-arena-gold">CLASSIC COLLECTION</p>
            <h3 className="mt-3 text-2xl font-black">Vintage Edition</h3>
            <p className="mt-3 text-sm leading-6 text-arena-muted">Revisit a historical season with era-specific franchises, players and configurable auction rules.</p>
          </article>
          <article className="rounded-2xl border border-arena-gold/30 bg-arena-panel p-7">
            <p className="text-xs tracking-widest text-arena-gold">NEXT-GEN EXPERIENCE</p>
            <h3 className="mt-3 text-2xl font-black">Modern Edition <span className="text-base text-arena-gold">2027</span></h3>
            <p className="mt-3 text-sm leading-6 text-arena-muted">A forward-looking edition with a season-specific player pool and rules profile, subject to official verification.</p>
          </article>
        </div>
      </section>

      <ModeExplorer />

      <RulesPanel />

      <ArenaWorkspace />

      <section id="franchises" className="mx-auto max-w-7xl px-6 py-14">
        <p className="text-xs font-bold uppercase tracking-[.3em] text-arena-gold">The franchises</p>
        <h2 className="mt-3 text-3xl font-black">Ten slots. One champion.</h2>
        <div className="mt-7 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
          {franchises.map(([code, name]) => (
            <div key={code} className="rounded-xl border border-white/10 bg-arena-panel p-4">
              <div className="text-xl font-black text-arena-gold">{code}</div>
              <div className="mt-2 text-xs leading-5 text-arena-muted">{name}</div>
            </div>
          ))}
        </div>
      </section>

      <footer className="mt-12 border-t border-white/10 px-6 py-8 text-center text-xs text-arena-muted">
        IPL Auction Arena · Development preview · Not affiliated with or endorsed by BCCI or IPL.
      </footer>
    </main>
  );
}
