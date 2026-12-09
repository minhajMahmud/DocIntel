import { useEffect, useRef, useState } from "react";
import { Check, Circle, Loader2, X } from "lucide-react";
import { EXTRACT_STEPS, Job, Step, VECTOR_STEPS } from "./api";

export const cx = (...c: (string | false | null | undefined)[]) => c.filter(Boolean).join(" ");

export function Button({ variant = "default", className, ...p }: React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "default" | "primary" | "danger" | "ghost" }) {
  return (
    <button
      {...p}
      className={cx(
        "inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm transition-colors disabled:opacity-50 disabled:cursor-not-allowed",
        variant === "primary" && "bg-gray-900 text-white hover:bg-gray-700 dark:bg-white dark:text-gray-900 dark:hover:bg-gray-200",
        variant === "default" && "border border-gray-200 hover:bg-gray-100 dark:border-gray-700 dark:hover:bg-gray-800",
        variant === "danger" && "border border-red-300 text-red-600 hover:bg-red-50 dark:border-red-900 dark:text-red-400 dark:hover:bg-red-950",
        variant === "ghost" && "hover:bg-gray-100 dark:hover:bg-gray-800",
        className,
      )}
    />
  );
}

const TONE: Record<string, string> = {
  complete: "green", complete_ocr: "green", completed: "green", stored: "green", verified: "green", extracted: "green", sufficient: "green",
  partial: "amber", uncertain: "amber", evidence_only: "amber", conflicting: "amber",
  failed: "red", not_found: "red",
  running: "blue", processing: "blue", queued: "gray", pending: "gray", none: "gray",
  RAG_READY: "green", NEEDS_REVIEW: "amber", PROCESSING_FAILED: "red", EXTRACTED: "gray", UPLOADED: "gray",
};

export function Badge({ children, tone }: { children: React.ReactNode; tone?: string }) {
  // Pipeline stages not listed above are in progress.
  const t = tone ?? TONE[String(children)] ?? (/^[A-Z_]+$/.test(String(children)) ? "blue" : "gray");
  return (
    <span
      className={cx(
        "inline-flex items-center rounded-md px-1.5 py-0.5 text-xs font-medium whitespace-nowrap",
        t === "green" && "bg-green-100 text-green-800 dark:bg-green-950 dark:text-green-300",
        t === "amber" && "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300",
        t === "red" && "bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300",
        t === "blue" && "bg-blue-100 text-blue-800 dark:bg-blue-950 dark:text-blue-300",
        t === "gray" && "bg-gray-100 text-gray-700 dark:bg-gray-800 dark:text-gray-300",
      )}
    >
      {children}
    </span>
  );
}

export function Panel({ title, children, actions, className }: { title?: React.ReactNode; children: React.ReactNode; actions?: React.ReactNode; className?: string }) {
  return (
    <section className={cx("rounded-xl border border-gray-200 dark:border-gray-800", className)}>
      {(title || actions) && (
        <header className="flex items-center justify-between gap-2 border-b border-gray-200 px-4 py-2.5 dark:border-gray-800">
          <h2 className="text-sm font-medium">{title}</h2>
          <div className="flex gap-2">{actions}</div>
        </header>
      )}
      <div className="p-4">{children}</div>
    </section>
  );
}

export function ErrorBox({ error }: { error: string | null | undefined }) {
  if (!error) return null;
  return <div className="rounded-lg border border-red-300 bg-red-50 px-3 py-2 text-sm text-red-800 dark:border-red-900 dark:bg-red-950 dark:text-red-300 whitespace-pre-wrap">{error}</div>;
}

function StepIcon({ s }: { s: Step["status"] }) {
  if (s === "completed") return <Check className="size-4 text-green-600" />;
  if (s === "failed") return <X className="size-4 text-red-600" />;
  if (s === "processing") return <Loader2 className="size-4 animate-spin text-blue-600" />;
  return <Circle className="size-4 text-gray-300 dark:text-gray-600" />;
}

/** All nine steps, filled from the real extract + vectorize job rows. */
export function Steps({ extract, vectorize }: { extract?: Job | null; vectorize?: Job | null }) {
  const fill = (names: string[], job?: Job | null): Step[] =>
    names.map((n, i) => job?.steps[i] ?? { name: n, status: "pending", detail: null });
  const steps = [...fill(EXTRACT_STEPS, extract), ...fill(VECTOR_STEPS, vectorize)];
  return (
    <ol className="space-y-1.5">
      {steps.map((s, i) => (
        <li key={i} className="flex items-start gap-2 text-sm">
          <span className="mt-0.5"><StepIcon s={s.status} /></span>
          <span className="w-56 shrink-0">{i + 1}. {s.name}</span>
          <span className={cx("min-w-0 break-words text-xs mt-0.5", s.status === "failed" ? "text-red-600 dark:text-red-400" : "text-gray-500")}>{s.detail}</span>
        </li>
      ))}
    </ol>
  );
}

/** Poll fn every ms while active() is true; stops on unmount. */
export function usePoll(fn: () => Promise<unknown>, active: boolean, ms = 1200) {
  const ref = useRef(fn);
  ref.current = fn;
  useEffect(() => {
    if (!active) return;
    let stop = false;
    const tick = async () => {
      try { await ref.current(); } catch {}
      if (!stop) t = setTimeout(tick, ms);
    };
    let t = setTimeout(tick, ms);
    return () => { stop = true; clearTimeout(t); };
  }, [active, ms]);
}

export function useAsync<T>(fn: () => Promise<T>, deps: unknown[]) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const reload = async () => {
    try {
      setData(await fn());
      setError(null);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => { setLoading(true); reload(); }, deps); // eslint-disable-line
  return { data, error, loading, reload, setData };
}

export const isActive = (j?: Job | null) => !!j && (j.status === "queued" || j.status === "running");

export function Empty({ children }: { children: React.ReactNode }) {
  return <div className="py-10 text-center text-sm text-gray-500">{children}</div>;
}

export function copy(text: string) {
  navigator.clipboard?.writeText(text);
}

export const input = "rounded-lg border border-gray-200 bg-transparent px-3 py-1.5 text-sm outline-none focus:border-gray-400 dark:border-gray-700 dark:focus:border-gray-500";
