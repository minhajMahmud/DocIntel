import { useState } from "react";
import { Search as SearchIcon } from "lucide-react";
import { api, fmtDate } from "../api";
import { Badge, Button, cx, Empty, ErrorBox, input, useAsync } from "../ui";

/** Public, read-only search over a shared collection. Needs no admin login; the share token (and password) is the credential. */
export default function SharedPage({ token }: { token: string }) {
  const info = useAsync(() => api.get<any>(`/api/shares/${token}/info`), [token]);
  const [pw, setPw] = useState("");
  const [q, setQ] = useState("");
  const [res, setRes] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const run = async () => {
    if (!q.trim()) return;
    setBusy(true); setErr(null);
    try { setRes(await api.post(`/api/shares/${token}/search`, { query: q, limit: 10 }, pw ? { "X-Share-Password": pw } : undefined)); }
    catch (e: any) { setErr(e.message); setRes(null); } finally { setBusy(false); }
  };
  if (info.error) return <div className="mx-auto max-w-3xl px-6 py-16"><ErrorBox error={info.error} /></div>;
  if (!info.data) return null;
  return (
    <div className="mx-auto max-w-3xl px-6 py-10">
      <h1 className="text-xl font-semibold">Shared collection: {info.data.collection}</h1>
      <p className="mt-1 text-xs text-gray-500">Read-only search{info.data.expires_at && ` · link expires ${fmtDate(info.data.expires_at)}`}</p>
      <div className="mt-4 flex items-center gap-2 rounded-2xl border border-gray-200 px-3 py-2 dark:border-gray-700">
        <SearchIcon className="size-4 text-gray-400" />
        <input autoFocus className="flex-1 bg-transparent text-sm outline-none" placeholder="Search…" value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === "Enter" && run()} />
        {info.data.password_required && <input className={cx(input, "w-40")} type="password" placeholder="Password" value={pw} onChange={(e) => setPw(e.target.value)} />}
        <Button variant="primary" disabled={busy || !q.trim()} onClick={run}>{busy ? "…" : "Go"}</Button>
      </div>
      <div className="mt-3"><ErrorBox error={err} /></div>
      {res && (
        <div className="mt-6 space-y-3">
          {!res.results.length && <Empty>No information found in this collection.</Empty>}
          {res.results.map((h: any, i: number) => (
            <article key={h.chunk_id} className={cx("rounded-xl border p-4", h.evidence ? "border-gray-200 dark:border-gray-800" : "border-dashed border-gray-300 opacity-70 dark:border-gray-700")}>
              <div className="flex flex-wrap items-center gap-2 text-xs text-gray-500">
                <span className="font-medium text-gray-900 dark:text-gray-100">{i + 1}. {h.filename}</span>
                <span>page {h.pages?.length ? h.pages.join(", ") : "—"}</span>
                {h.section && <span>§ {h.section}</span>}
                {!h.evidence && <Badge tone="amber">below threshold</Badge>}
                <span className="ml-auto">similarity {h.similarity ?? "—"}</span>
              </div>
              <p className="mt-2 whitespace-pre-wrap text-sm">{h.text}</p>
            </article>
          ))}
        </div>
      )}
    </div>
  );
}
