import { useMemo, useState } from "react";
import { ChevronLeft, ChevronRight, Copy, Download, FileDown, Pencil, RefreshCw, Trash2, Undo2 } from "lucide-react";
import { api, Chunk, Collection, Doc, Element, Extraction, fmtDate, fmtSize, Project } from "../api";
import { DocExport } from "./Exports";
import { go } from "../App";
import { Badge, Button, copy, cx, Empty, ErrorBox, input, isActive, Panel, Steps, useAsync, usePoll } from "../ui";

export default function DocumentPage({ id }: { id: string }) {
  const doc = useAsync(() => api.get<Doc>(`/api/documents/${id}`), [id]);
  const d = doc.data;
  const running = !!d && (isActive(d.jobs?.extract) || isActive(d.jobs?.vectorize));
  const ext = useAsync(() => api.get<Extraction>(`/api/documents/${id}/extraction`).catch(() => null), [id, d?.jobs?.extract?.status]);
  usePoll(doc.reload, running);
  const [tab, setTab] = useState<"preview" | "chunks">("preview");
  const [err, setErr] = useState<string | null>(null);

  if (doc.error) return <div className="p-6"><ErrorBox error={doc.error} /></div>;
  if (!d) return <Empty>Loading…</Empty>;

  const act = async (fn: () => Promise<unknown>) => { setErr(null); try { await fn(); await doc.reload(); } catch (e: any) { setErr(e.message); } };
  const del = () => confirm(`Delete "${d.filename}" and all its vectors? This cannot be undone.`) &&
    act(async () => { await api.del(`/api/documents/${id}`); go("documents"); });

  return (
    <div className="mx-auto max-w-[1400px] space-y-4 px-6 py-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h1 className="truncate text-xl font-semibold">{d.filename}</h1>
          <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-gray-500">
            <span>{d.format.toUpperCase()} · {fmtSize(d.size)} · uploaded {fmtDate(d.created_at)} · ID <code>{d.id}</code></span>
            {d.stage && <Badge>{d.stage}</Badge>}
            <Badge>{d.extract_status}</Badge>
            {d.vector_status !== "none" && <Badge>{d.vector_status}</Badge>}
            {d.parent_id && <a className="underline" href={`#/documents/${d.parent_id}`}>from archive</a>}
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          {running && <Button variant="danger" onClick={() => act(() => api.post(`/api/documents/${id}/cancel`))}>Cancel</Button>}
          {d.format !== "zip" && d.stage === "PROCESSING_FAILED" && !running && (
            <Button variant="primary" title="Reuses a good extraction; reruns only the stages that did not finish"
              onClick={() => act(() => api.post(`/api/documents/${id}/process`))}>Retry failed stages</Button>
          )}
          {d.format !== "zip" && <Button disabled={running} onClick={() => act(() => api.post(`/api/documents/${id}/extract`))}><RefreshCw className="size-3.5" />Reprocess</Button>}
          {ext.data && <a href={`/api/documents/${id}/download?fmt=txt`}><Button><FileDown className="size-3.5" />TXT</Button></a>}
          {ext.data && <a href={`/api/documents/${id}/download?fmt=json`}><Button><FileDown className="size-3.5" />JSON</Button></a>}
          {ext.data && Object.keys(ext.data.reviews).length > 0 && <a href={`/api/documents/${id}/download?fmt=json&reviewed_version=true`}><Button><FileDown className="size-3.5" />Reviewed JSON</Button></a>}
          <a href={`/api/documents/${id}/file`}><Button><Download className="size-3.5" />Original</Button></a>
          <Button variant="danger" onClick={del}><Trash2 className="size-3.5" />Delete</Button>
        </div>
      </div>
      <ErrorBox error={err} />
      {d.stage_reason && (
        <div className={cx("rounded-lg border px-3 py-2 text-sm", d.stage === "PROCESSING_FAILED" ? "border-red-300 text-red-700 dark:border-red-900 dark:text-red-300"
          : d.stage === "NEEDS_REVIEW" ? "border-amber-300 text-amber-800 dark:border-amber-900 dark:text-amber-300" : "border-gray-200 text-gray-600 dark:border-gray-800 dark:text-gray-400")}>
          <b>{d.stage}</b>: {d.stage_reason}
        </div>
      )}

      {d.format === "zip" ? <ArchiveView d={d} /> : (
        <>
          <div className="grid gap-4 lg:grid-cols-2">
            <Panel title="Processing">
              <Steps extract={d.jobs?.extract} vectorize={d.jobs?.vectorize} />
              {!!d.stage_log?.length && (
                <details className="mt-3 text-xs text-gray-500">
                  <summary className="cursor-pointer">Processing log ({d.stage_log.length} stage changes)</summary>
                  <ul className="mt-1 max-h-48 overflow-y-auto">{d.stage_log.map((l, i) => <li key={i}>{fmtDate(l.at)} · <b>{l.stage}</b>{l.reason && ` · ${l.reason}`}</li>)}</ul>
                </details>
              )}
              {d.jobs?.extract?.error && <div className="mt-3"><ErrorBox error={d.jobs.extract.error} /></div>}
              {d.jobs?.vectorize?.error && <div className="mt-3"><ErrorBox error={d.jobs.vectorize.error} /></div>}
            </Panel>
            <ReportPanel report={d.report} />
          </div>

          {ext.data && (
            <>
              <VectorizePanel d={d} ext={ext.data} running={running} setErr={setErr} reload={doc.reload} />
              {d.vector_status === "stored" && <StorageResult d={d} onChunks={() => setTab("chunks")} />}
              {d.extract_status !== "failed" && <DocExport docId={d.id} />}
              <div className="flex gap-1 border-b border-gray-200 dark:border-gray-800">
                {(["preview", "chunks"] as const).map((t) => (
                  <button key={t} onClick={() => setTab(t)} className={cx("px-3 py-2 text-sm -mb-px border-b-2", tab === t ? "border-gray-900 dark:border-white font-medium" : "border-transparent text-gray-500")}>
                    {t === "preview" ? "Extraction preview" : `Chunks${d.chunk_count != null ? ` (${d.chunk_count})` : ""}`}
                  </button>
                ))}
              </div>
              {tab === "preview" ? <Preview d={d} ext={ext.data} reload={ext.reload} /> : <Chunks id={id} />}
            </>
          )}
        </>
      )}
    </div>
  );
}

function ArchiveView({ d }: { d: Doc }) {
  const r = d.report ?? {};
  return (
    <Panel title="Archive contents">
      {r.units_failed?.map((u: any, i: number) => <ErrorBox key={i} error={u.error} />)}
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-gray-500"><tr><th className="py-1">File</th><th>Format</th><th>Extraction</th><th>Vectors</th></tr></thead>
        <tbody>{d.members?.map((m) => <tr key={m.id} className="border-t border-gray-100 dark:border-gray-800"><td className="py-1.5"><a className="underline" href={`#/documents/${m.id}`}>{m.filename}</a></td><td>{m.format}</td><td><Badge>{m.extract_status}</Badge></td><td><Badge>{m.vector_status}</Badge></td></tr>)}</tbody>
      </table>
      {r.skipped?.length > 0 && <div className="mt-3 text-sm text-amber-700 dark:text-amber-400">{r.skipped.map((s: any) => <div key={s.name}>Not processed: {s.name} ({s.reason})</div>)}</div>}
    </Panel>
  );
}

function ReportPanel({ report: r }: { report: any }) {
  if (!r) return <Panel title="Extraction report"><Empty>Report appears after extraction.</Empty></Panel>;
  const ocr = r.ocr?.units ?? [];
  return (
    <Panel title="Extraction report" actions={<Badge>{r.status}</Badge>}>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm sm:grid-cols-4">
        <div><dt className="text-xs text-gray-500">Units (pages/slides/sheets)</dt><dd>{r.units_total ?? "—"}</dd></div>
        <div><dt className="text-xs text-gray-500">Fully extracted</dt><dd>{r.units_ok?.length ?? 0}</dd></div>
        <div><dt className="text-xs text-gray-500">Text coverage</dt><dd>{r.coverage != null ? `${(r.coverage * 100).toFixed(1)}%` : "n/a"}</dd></div>
        <div><dt className="text-xs text-gray-500">Confidence</dt><dd>{r.confidence ?? "—"}</dd></div>
        {r.profile?.kind && <>
          <div><dt className="text-xs text-gray-500">Document type</dt><dd>{r.profile.kind.replace("_", " ")}</dd></div>
          <div><dt className="text-xs text-gray-500">OCR units</dt><dd>{r.profile.ocr_units} of {r.profile.units}</dd></div>
          <div className="col-span-2"><dt className="text-xs text-gray-500">Languages (share of text)</dt>
            <dd>{Object.entries(r.profile.languages).map(([k, v]) => `${k} ${Math.round((v as number) * 100)}%`).join(" · ") || "—"}</dd></div>
        </>}
      </dl>
      {ocr.length > 0 && <p className="mt-2 text-xs text-gray-500">OCR on {ocr.length} page(s): mean confidence {Math.round(ocr.reduce((a: number, u: any) => a + u.conf, 0) / ocr.length)}; {r.ocr.engine?.engine} ({r.ocr.engine?.lang})</p>}
      {r.status === "complete_ocr" && <p className="mt-1 text-xs text-amber-700 dark:text-amber-400">OCR text read with high confidence but not verified against a ground truth.</p>}
      <IssueList title="Failed" items={r.units_failed?.map((u: any) => `${u.unit}: ${u.error}`)} tone="red" />
      <IssueList title="Partially extracted" items={r.units_partial?.length ? [`units ${r.units_partial.join(", ")}`] : []} tone="amber" />
      <IssueList title="Missing content" items={r.missing} tone="red" />
      <IssueList title="Warnings" items={r.warnings} tone="amber" />
    </Panel>
  );
}

function IssueList({ title, items, tone }: { title: string; items?: string[]; tone: string }) {
  if (!items?.length) return null;
  return (
    <div className="mt-3">
      <div className={cx("text-xs font-medium", tone === "red" ? "text-red-600 dark:text-red-400" : "text-amber-700 dark:text-amber-400")}>{title} ({items.length})</div>
      <ul className="mt-1 max-h-32 overflow-y-auto text-xs text-gray-600 dark:text-gray-400 list-disc pl-4">{items.map((x, i) => <li key={i}>{x}</li>)}</ul>
    </div>
  );
}

function VectorizePanel({ d, ext, running, setErr, reload }: { d: Doc; ext: Extraction; running: boolean; setErr: (e: string | null) => void; reload: () => Promise<void> }) {
  const settings = useAsync(() => api.get<any>("/api/settings"), []);
  const colls = useAsync(() => api.get<Collection[]>("/api/collections"), []);
  const projects = useAsync(() => api.get<Project[]>("/api/projects"), []);
  const [project, setProject] = useState("");
  const [coll, setColl] = useState<string>("");
  const [newName, setNewName] = useState("");
  const [allow, setAllow] = useState(false);
  const s = settings.data;
  const uncertain = ext.elements.filter((e) => e.status === "uncertain" && !ext.reviews[e.id]).length;
  const chosen = coll === "__new" ? newName.trim() : coll || d.collection || s?.default_collection || "";
  const failed = d.extract_status === "failed";
  const dim = colls.data?.find((c) => c.name === chosen)?.dim;

  const start = async () => {
    setErr(null);
    try {
      await api.post(`/api/documents/${d.id}/vectorize`, { collection: chosen, allow_uncertain: allow, project_id: project || undefined });
      await reload();
    } catch (e: any) { setErr(e.message); }
  };
  return (
    <Panel title="Generate Embeddings & Store in Vector Database">
      <div className="grid gap-4 md:grid-cols-[1fr_auto] md:items-end">
        <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm sm:grid-cols-3">
          <div><dt className="text-xs text-gray-500">Embedding model</dt><dd>{s?.embed_model ?? "…"}</dd></div>
          <div><dt className="text-xs text-gray-500">Dimensions</dt><dd>{dim ?? (d.vector_report?.dim || "set by model")}</dd></div>
          <div><dt className="text-xs text-gray-500">Batch size</dt><dd>{s?.embed_batch ?? "…"}</dd></div>
          <div><dt className="text-xs text-gray-500">Chunk count</dt><dd>{d.chunk_count ?? "computed on run"}</dd></div>
          <div><dt className="text-xs text-gray-500">Processing mode</dt><dd>{s?.processing_mode ?? "…"}</dd></div>
          <div>
            <dt className="text-xs text-gray-500">Target collection</dt>
            <dd className="flex gap-2">
              <select className={input} value={coll} onChange={(e) => setColl(e.target.value)}>
                <option value="">{d.collection || s?.default_collection} (default)</option>
                {colls.data?.filter((c) => c.name !== (d.collection || s?.default_collection)).map((c) => <option key={c.name} value={c.name}>{c.name}</option>)}
                <option value="__new">+ New collection…</option>
              </select>
              {coll === "__new" && <input className={cx(input, "w-36")} placeholder="name" value={newName} onChange={(e) => setNewName(e.target.value)} />}
            </dd>
          </div>
          <div>
            <dt className="text-xs text-gray-500">Add to Project Knowledge Base</dt>
            <dd>
              <select className={input} value={project} onChange={(e) => setProject(e.target.value)}>
                <option value="">No project</option>
                {projects.data?.map((p) => <option key={p.id} value={p.id}>{p.name}{p.collections.includes(chosen) ? " (already linked)" : ""}</option>)}
              </select>
            </dd>
          </div>
        </dl>
        <Button variant="primary" disabled={running || failed || !chosen} onClick={start}>
          {d.vector_status === "stored" ? "Re-embed & Store" : "Generate Embeddings & Store"}
        </Button>
      </div>
      {uncertain > 0 && (
        <div className="mt-3 text-xs text-amber-700 dark:text-amber-400">
          {uncertain} element(s) are flagged uncertain (low OCR confidence or encoding issues) and will not be embedded.
          {s?.vector_policy === "user_choice" ? (
            <label className="ml-2 inline-flex items-center gap-1"><input type="checkbox" checked={allow} onChange={(e) => setAllow(e.target.checked)} />embed them anyway</label>
          ) : " The processing policy does not allow embedding them."} Correct them in the preview to include them as reviewed text.
        </div>
      )}
      {failed && <p className="mt-2 text-xs text-red-600">Extraction failed: vectorization is disabled. Reprocess first.</p>}
    </Panel>
  );
}

function StorageResult({ d, onChunks }: { d: Doc; onChunks: () => void }) {
  const v = d.vector_report;
  if (!v) return null;
  const rows: [string, React.ReactNode][] = [
    ["Document ID", <code>{d.id}</code>], ["Original filename", d.filename],
    ["Extracted units / elements", `${d.report?.units_total ?? "—"} units`], ["Total chunks", v.chunks],
    ["Embeddings generated", v.embedded], ["Failed chunks", v.failed?.length ?? 0],
    ["Embedding model", v.model_version], ["Vector collection", <a className="underline" href={`#/vectors/${encodeURIComponent(v.collection)}`}>{v.collection}</a>],
    ["Storage status", <Badge>{d.vector_status}</Badge>], ["Points verified in Qdrant", v.stored], ["Processing duration", `${v.duration_s}s`],
    ["Excluded", `${v.stats.excluded_uncertain} uncertain, ${v.stats.excluded_failed} failed, ${v.stats.superseded ?? 0} replaced by OCR re-read, ${v.stats.noise} noise, ${v.stats.duplicates} duplicate`],
  ];
  return (
    <Panel title="Vector storage result" actions={<Button onClick={onChunks}>View stored chunks</Button>}>
      <dl className="grid grid-cols-1 gap-x-6 gap-y-1.5 text-sm sm:grid-cols-2 lg:grid-cols-3">
        {rows.map(([k, val]) => <div key={k} className="flex justify-between gap-3 border-b border-gray-100 py-1 dark:border-gray-800"><dt className="text-gray-500">{k}</dt><dd className="text-right break-all">{val}</dd></div>)}
      </dl>
      {v.failed?.length > 0 && <ErrorBox error={v.failed.map((f: any) => `${f.chunk_id}: ${f.error}`).join("\n")} />}
      {v.verification && (
        <div className="mt-3 text-sm">
          <div className="text-xs font-medium text-gray-500">RAG readiness checks (run against the live index)</div>
          <ul className="mt-1 space-y-0.5">
            {v.verification.checks.map((c: any) => <li key={c.check} className="flex gap-2"><Badge tone={c.ok ? "green" : "red"}>{c.ok ? "pass" : "fail"}</Badge><span>{c.check}</span><span className="text-xs text-gray-500">{c.detail}</span></li>)}
          </ul>
          <div className="mt-2 text-xs text-gray-500">Test queries (built from the document's own chunks, filtered to this document):</div>
          <ul className="text-xs text-gray-600 dark:text-gray-400">
            {v.verification.queries.map((q: any) => <li key={q.chunk_id}>{q.found ? "✓" : "✗"} <code>{q.chunk_id}</code> similarity {q.similarity ?? "—"} · “{q.query}”</li>)}
          </ul>
        </div>
      )}
    </Panel>
  );
}

// ---------------- preview ----------------

const HIDDEN = new Set(["row", "cell", "link", "slide", "group", "image_text"]);

function Preview({ d, ext, reload }: { d: Doc; ext: Extraction; reload: () => Promise<void> }) {
  const pages = d.preview?.pages ?? 0;
  const paged = ext.elements.some((e) => e.page != null);
  const [page, setPage] = useState(1);
  const [all, setAll] = useState(!paged);
  const [kids, byId] = useMemo(() => {
    const m: Record<string, Element[]> = {};
    ext.elements.forEach((e) => e.parent_id && (m[e.parent_id] ??= []).push(e));
    return [m, new Map(ext.elements.map((e) => [e.id, e]))] as const;
  }, [ext]);
  const units = useMemo(() => [...new Set(ext.elements.map((e) => e.page).filter((p): p is number => p != null))].sort((a, b) => a - b), [ext]);
  const maxPage = Math.max(pages, units.at(-1) ?? 1);
  const visible = ext.elements.filter((e) => !HIDDEN.has(e.type) && (all || e.page === page || (e.page == null && page === 1 && !paged)));
  // Top-level only: children (table rows, slide text) render inside their container or are listed by page.
  const top = visible.filter((e) => !e.parent_id || ["slide", "group"].includes(byId.get(e.parent_id)?.type ?? ""));
  const sheetNames = d.format.match(/xls|csv|tsv/) ? ext.elements.filter((e) => e.type === "sheet") : [];
  const plain = top.map((e) => (e.type === "table" || e.type === "sheet" ? (kids[e.id] ?? []).map((r) => r.norm).join("\n") : ext.reviews[e.id] ?? e.text)).join("\n\n");

  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Panel
        title={pages ? `Original — ${d.format === "pptx" || d.format === "ppt" ? "slide" : "page"} ${page} of ${pages}` : "Original"}
        actions={pages > 1 && (<>
          <Button variant="ghost" disabled={page <= 1} onClick={() => setPage(page - 1)}><ChevronLeft className="size-4" /></Button>
          <Button variant="ghost" disabled={page >= maxPage} onClick={() => setPage(page + 1)}><ChevronRight className="size-4" /></Button>
        </>)}
      >
        {pages > 0 ? (
          <img key={page} src={`/api/documents/${d.id}/pages/${Math.min(page, pages)}?dpi=110`} alt={`page ${page}`} className="mx-auto max-h-[75vh] w-auto rounded border border-gray-200 bg-white dark:border-gray-800" />
        ) : (
          <div className="text-sm text-gray-500">
            <p>{d.preview?.reason || "No visual preview for this format."}</p>
            <p className="mt-2">{d.filename} · {d.format.toUpperCase()} · {fmtSize(d.size)}</p>
            {sheetNames.length > 0 && <p className="mt-2">Sheets: {sheetNames.map((s) => s.text).join(", ")}</p>}
          </div>
        )}
      </Panel>
      <Panel
        title={all ? "Extracted content — all" : `Extracted content — ${d.format.match(/ppt/) ? "slide" : d.format.match(/xls/) ? "sheet" : "page"} ${page}`}
        actions={<>
          {paged && <Button variant="ghost" onClick={() => setAll(!all)}>{all ? "By page" : "Show all"}</Button>}
          <Button variant="ghost" onClick={() => copy(plain)}><Copy className="size-3.5" />Copy</Button>
        </>}
      >
        {!all && units.length > 1 && (
          <div className="mb-3 flex flex-wrap gap-1">
            {units.map((u) => <button key={u} onClick={() => setPage(u)} className={cx("rounded px-2 py-0.5 text-xs", u === page ? "bg-gray-900 text-white dark:bg-white dark:text-gray-900" : "bg-gray-100 dark:bg-gray-800")}>
              {sheetNames.length ? sheetNames.find((s) => s.page === u)?.text ?? u : u}
            </button>)}
          </div>
        )}
        <div className="max-h-[75vh] space-y-2 overflow-y-auto pr-1">
          {top.length === 0 && <Empty>No extracted content on this page.</Empty>}
          {top.map((e) => <ElementView key={e.id} e={e} kids={kids} docId={d.id} review={ext.reviews[e.id]} reload={reload} />)}
        </div>
      </Panel>
    </div>
  );
}

function ElementView({ e, kids, docId, review, reload }: { e: Element; kids: Record<string, Element[]>; docId: string; review?: string; reload: () => Promise<void> }) {
  const [editing, setEditing] = useState(false);
  const [val, setVal] = useState(review ?? e.text);
  const save = async (text: string | null) => { await api.put(`/api/documents/${docId}/review`, { element_id: e.id, text }); setEditing(false); await reload(); };
  const meta = (
    <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px] text-gray-500">
      <Badge tone="gray">{e.type}</Badge>
      {e.page != null && <span>p.{e.page}</span>}
      {e.section && <span className="truncate max-w-48" title={e.section}>§ {e.section}</span>}
      {e.status !== "extracted" && !review && <Badge>{e.status}</Badge>}
      {review && <Badge tone="blue">reviewed</Badge>}
      {e.issues.map((i) => <Badge key={i} tone="red">{i}</Badge>)}
      {e.attrs?.ocr_conf != null && <span>OCR {e.attrs.ocr_conf}</span>}
      {e.lang !== "none" && <span>{e.lang}</span>}
      <span className="font-mono opacity-60" title={e.source}>{e.id.split(":")[1]}</span>
    </div>
  );

  if (e.type === "table" || e.type === "sheet") {
    const rows = kids[e.id]?.filter((r) => r.type === "row") ?? [];
    return (
      <div className="rounded-lg border border-gray-200 p-2 dark:border-gray-800">
        {e.type === "sheet" && <div className="mb-1 text-sm font-medium">Sheet: {e.text}{e.attrs?.state !== "visible" && e.attrs?.state ? ` (${e.attrs.state})` : ""}</div>}
        <div className="overflow-x-auto">
          <table className="text-xs">
            <tbody>
              {rows.slice(0, 200).map((r) => (
                <tr key={r.id} className={cx(r.attrs?.is_header && "font-semibold bg-gray-50 dark:bg-gray-900", r.attrs?.hidden && "opacity-50")}>
                  {(kids[r.id] ?? []).filter((c) => c.type === "cell").map((c) => (
                    <td key={c.id} colSpan={typeof c.attrs?.span === "number" ? c.attrs.span : undefined} title={c.attrs?.formula ? `formula ${c.attrs.formula}` : c.source}
                      className={cx("border border-gray-200 px-1.5 py-0.5 align-top dark:border-gray-800", c.status !== "extracted" && "bg-amber-50 dark:bg-amber-950")}>
                      {c.text || (c.attrs?.formula ? <span className="text-amber-600">{c.attrs.formula} (no value)</span> : "")}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
          {rows.length > 200 && <div className="mt-1 text-xs text-gray-500">{rows.length - 200} more rows in the JSON download</div>}
        </div>
        {meta}
      </div>
    );
  }
  if (e.type === "image") {
    const inside = kids[e.id]?.filter((k) => k.type === "image_text") ?? [];
    return (
      <div className="rounded-lg border border-dashed border-gray-300 p-2 text-xs dark:border-gray-700">
        <div className="text-gray-500">Image{e.position?.bbox ? ` at [${e.position.bbox.map((n: number) => Math.round(n)).join(", ")}]` : ""}{e.attrs?.alt ? ` — alt: ${e.attrs.alt}` : ""}{e.attrs?.text_layer ? " — has text layer" : ""}</div>
        {inside.length > 0 && <div className="mt-1 whitespace-pre-wrap text-sm">{inside.map((k) => k.text).join("\n")}</div>}
        {inside.length > 0 && <div className="mt-1 text-gray-500">text inside image (OCR {e.attrs?.ocr?.conf})</div>}
        {meta}
      </div>
    );
  }
  const cls = e.type === "title" ? "text-lg font-semibold" : e.type === "heading" ? "font-semibold" : e.type === "code" ? "font-mono text-xs" : e.type === "header" || e.type === "footer" ? "text-xs text-gray-500" : "text-sm";
  return (
    <div className={cx("group rounded-lg px-2 py-1.5 hover:bg-gray-50 dark:hover:bg-gray-900", e.status === "uncertain" && !review && "border-l-2 border-amber-400")}>
      {editing ? (
        <div className="space-y-2">
          <textarea className={cx(input, "w-full font-[inherit]")} rows={Math.min(12, val.split("\n").length + 1)} value={val} onChange={(x) => setVal(x.target.value)} />
          <div className="flex gap-2"><Button variant="primary" onClick={() => save(val)}>Save as reviewed</Button><Button onClick={() => setEditing(false)}>Cancel</Button></div>
          <p className="text-xs text-gray-500">The original extraction is kept unchanged; this correction is stored separately.</p>
        </div>
      ) : (
        <div className="flex gap-2">
          <div className={cx("min-w-0 flex-1 whitespace-pre-wrap break-words", cls, e.type === "list_item" && "pl-4")} style={e.type === "list_item" ? { paddingLeft: 16 + (e.attrs?.level ?? 0) * 16 } : undefined}>
            {e.type === "list_item" && "• "}{review ?? e.text}
            {review && <div className="mt-1 text-xs text-gray-400 line-through">{e.text}</div>}
          </div>
          <div className="flex shrink-0 gap-0.5 opacity-0 group-hover:opacity-100">
            <button title="Correct" onClick={() => { setVal(review ?? e.text); setEditing(true); }} className="p-1 text-gray-400 hover:text-gray-700"><Pencil className="size-3.5" /></button>
            {review && <button title="Revert to original" onClick={() => save(null)} className="p-1 text-gray-400 hover:text-gray-700"><Undo2 className="size-3.5" /></button>}
          </div>
        </div>
      )}
      {meta}
    </div>
  );
}

function Chunks({ id }: { id: string }) {
  const { data, error } = useAsync(() => api.get<{ chunks: Chunk[]; parents: any; stats: any }>(`/api/documents/${id}/chunks`), [id]);
  const [open, setOpen] = useState<string | null>(null);
  if (error) return <ErrorBox error={error} />;
  if (!data) return <Empty>Loading…</Empty>;
  if (!data.chunks.length) return <Empty>No chunks yet. Generate embeddings to create them.</Empty>;
  return (
    <div className="space-y-2">
      {data.chunks.map((c) => (
        <div key={c.id} className="rounded-lg border border-gray-200 p-3 dark:border-gray-800">
          <div className="flex flex-wrap items-center gap-2 text-xs text-gray-500">
            <code>{c.id}</code><Badge tone="gray">{c.type}</Badge><Badge>{c.status}</Badge>
            <span>pages {c.pages.join(", ") || "—"}</span>{c.section && <span>§ {c.section}</span>}<span>{c.lang}</span>
            <span>{c.text.split(/\s+/).length} words</span>
            <button className="ml-auto underline" onClick={() => setOpen(open === c.id ? null : c.id)}>{open === c.id ? "less" : "more"}</button>
          </div>
          <div className={cx("mt-1.5 whitespace-pre-wrap text-sm", open !== c.id && "line-clamp-3")}>{c.text}</div>
          {open === c.id && <div className="mt-2 text-xs text-gray-500">Sources: {c.sources.join(" · ")}<br />Elements: {c.element_ids.length} · parent {c.parent_id}</div>}
        </div>
      ))}
    </div>
  );
}
