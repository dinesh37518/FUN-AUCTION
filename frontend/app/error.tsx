"use client";

import Link from "next/link";
import { useEffect } from "react";
import { AlertTriangle, RotateCcw } from "lucide-react";

export default function GlobalError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    console.error("Unhandled IPL Auction Arena UI error:", error.message);
  }, [error]);

  return (
    <main className="flex min-h-screen items-center justify-center px-6 py-16">
      <section
        role="alert"
        aria-live="assertive"
        className="w-full max-w-lg rounded-3xl border border-red-400/30 bg-arena-panel p-8 text-center shadow-2xl shadow-black/50"
      >
        <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl border border-arena-gold/30 bg-arena-gold/10 text-arena-gold">
          <AlertTriangle className="h-6 w-6" aria-hidden="true" />
        </div>
        <p className="mt-4 text-xs font-bold uppercase tracking-[.28em] text-arena-gold">
          IPL Auction Arena
        </p>
        <h1 className="mt-2 text-2xl font-black text-white">
          Something Interrupted This View
        </h1>
        <p className="mt-3 text-sm leading-6 text-arena-muted">
          An unexpected interface error occurred. Your simulation rooms, squad ownership,
          and purse ledger remain safely stored on the server.
        </p>
        {error.digest && (
          <p className="mt-3 text-[11px] text-arena-muted">
            Reference ID: <code>{error.digest}</code>
          </p>
        )}
        <div className="mt-6 flex flex-wrap items-center justify-center gap-3">
          <button
            type="button"
            onClick={reset}
            className="inline-flex min-h-[40px] items-center gap-2 rounded-lg bg-arena-gold px-5 py-2.5 text-xs font-bold text-black transition hover:brightness-110 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
          >
            <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
            Try Again
          </button>
          <Link
            href="/"
            className="inline-flex min-h-[40px] items-center rounded-lg border border-white/15 px-5 py-2.5 text-xs font-semibold text-white transition hover:bg-white/5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-arena-gold"
          >
            Reload Arena
          </Link>
        </div>
      </section>
    </main>
  );
}
