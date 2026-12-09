import { useEffect, useState } from "react";
import { Search as SearchIcon, X } from "lucide-react";
import { api, Collection, Hit, Project } from "../api";
import { Badge, Button, cx, Empty, ErrorBox, input } from "../ui";

type Resp = { query: string; collection: string; method?: string; results: Hit[]; min_similarity?: number };

/** scope: "p:<project id>" searches every collection of a project; otherwise a collection name. */
export default function SearchPage({ scope }: { scope?: string }) {
  const [q, setQ] = useState("");
  const [colls, setColls] = useState<Collection[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [coll, setColl] = useState(scope ?? "");
  const [res, setRes] = useState<Resp | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<Hit | null>(null);

  useEffect(() => {
    api.get<Collection[]>("/api/collections").then((c) => { setColls(c); !scope && c[0] && setColl(c[0].name); }).catch((e) => setErr(e.message));
    api.get<Project[]>("/api/projects").then(setProjects).catch(() => {});
  }, []); // eslint-disable-line

  const run = async () => {
    if (!q.trim()) return;
    setBusy(true); setErr(null);
    try { setRes(await api.post<Resp>("/api/search", { query: q, ...(coll.startsWith("p:") ? { project_id: coll.slice(2) } : { collection: coll || undefined }), limit: 10, with_context: true })); }
    catch (e: any) { setErr(e.message); setRes(null); } finally { setBusy(false); }
  };

  return (
    <div className="mx-auto max-w-4xl px-6 py-10">
      <h1 className="text-xl font-semibold">Search & Retrieval</h1>
      <div className="mt-4 flex items-center gap-2 rounded-2xl border border-gray-200 px-3 py-2 dark:border-gray-700">
        <SearchIcon className="size-4 text-gray-400" />
        <input autoFocus className="flex-1 bg-transparent text-sm outline-none" placeholder="Search your documents…" value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === "Enter" && run()} />
        <select className={cx(input, "py-1")} value={coll} onChange={(e) => setColl(e.target.value)}>
          <optgroup label="Collections">{colls.map((c) => <option key={c.name} value={c.name}>{c.name}</option>)}</optgroup>
          {!!projects.length && <optgroup label="Projects">{projects.map((p) => <option key={p.id} value={`p:${p.id}`}>{p.name}</option>)}</optgroup>}
        </select>
        <Button variant="primary" disabled={busy || !q.trim()} onClick={run}>{busy ? "…" : "Go"}</Button>
      </div>
      <div className="mt-3"><ErrorBox error={err} /></div>
      {!colls.length && !err && <Empty>No collections yet. Vectorize a document first.</Empty>}

      {res && (
        <div className="mt-6 space-y-4">
          <div className="text-xs text-gray-500">{res.results.length} passages from <b>{res.collection}</b>{res.method && ` · ${res.method}`} · evidence threshold similarity ≥ {res.min_similarity ?? "—"}</div>
          {res.results.length === 0 && <Empty>No information found in this collection.</Empty>}
          {res.results.map((h, i) => (
            <article key={h.chunk_id} className={cx("rounded-xl border p-4", h.evidence ? "border-gray-200 dark:border-gray-800" : "border-dashed border-gray-300 opacity-70 dark:border-gray-700")}>
              <div className="flex flex-wrap items-center gap-2 text-xs text-gray-500">
                <span className="font-medium text-gray-900 dark:text-gray-100">{i + 1}. {h.filename}</span>
                <span>page {h.pages?.length ? h.pages.join(", ") : "—"}</span>
                {h.section && <span>§ {h.section}</span>}
                <Badge tone="gray">{h.type}</Badge>
                {!h.evidence && <Badge tone="amber">below threshold</Badge>}
                {h.chunk_status !== "verified" && <Badge>{h.chunk_status}</Badge>}
              </div>
              <p className="mt-2 whitespace-pre-wrap text-sm">{h.text}</p>
              <div className="mt-2 flex flex-wrap items-center gap-3 text-[11px] text-gray-500">
                <code>{h.chunk_id}</code>
                <span>similarity {h.similarity ?? "—"}</span><span>keyword {h.keyword_score ?? "—"}</span><span>RRF {h.score}</span>
                <span>rerank {h.rerank_score ?? "n/a"}</span>
                <button className="ml-auto underline" onClick={() => setPreview(h)}>Source preview</button>
                <a className="underline" href={`#/documents/${h.doc_id}`}>Open document</a>
              </div>
            </article>
          ))}
        </div>
      )}
      {preview && <SourcePreview h={preview} onClose={() => setPreview(null)} />}
    </div>
  );
}

function SourcePreview({ h, onClose }: { h: Hit; onClose: () => void }) {
  const [page, setPage] = useState<number | null>(h.page);
  const [ok, setOk] = useState(true);
  return (
    <div className="fixed inset-0 z-10 flex items-center justify-center bg-black/50 p-4" onClick={onClose}>
      <div className="max-h-full w-full max-w-5xl overflow-auto rounded-xl bg-white p-4 dark:bg-[#1f1f1f]" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between">
          <div className="text-sm font-medium">{h.filename} {page && `— page ${page}`}</div>
          <button onClick={onClose}><X className="size-4" /></button>
        </div>
        <div className="mt-3 grid gap-4 md:grid-cols-2">
          <div>
            {page && ok ? <img src={`/api/documents/${h.doc_id}/pages/${page}?dpi=110`} onError={() => setOk(false)} className="w-full rounded border border-gray-200 bg-white dark:border-gray-800" />
              : <p className="text-sm text-gray-500">No page image for this source.</p>}
            {h.pages?.length > 1 && <div className="mt-2 flex gap-1">{h.pages.map((p) => <button key={p} onClick={() => setPage(p)} className={cx("rounded px-2 text-xs", p === page ? "bg-gray-900 text-white" : "bg-gray-100 dark:bg-gray-800")}>{p}</button>)}</div>}
          </div>
          <div className="space-y-3 text-sm">
            <div><div className="text-xs text-gray-500">Retrieved passage</div><p className="whitespace-pre-wrap">{h.text}</p></div>
            {h.context && h.context !== h.text && <div><div className="text-xs text-gray-500">Section context</div><p className="max-h-80 overflow-y-auto whitespace-pre-wrap text-gray-600 dark:text-gray-400">{h.context}</p></div>}
            <div className="text-xs text-gray-500">Source locators: {h.sources?.join(" · ")}</div>
          </div>
        </div>
      </div>
    </div>
  );
}
