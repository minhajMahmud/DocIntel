import { useState } from "react";
import { Copy, Download, KeyRound, Link2, Trash2, Upload } from "lucide-react";
import { api, Collection, Doc, EXPORT_FORMATS, fmtDate, fmtSize, Transfer } from "../api";
import { Badge, Button, copy, cx, Empty, ErrorBox, input, Panel, useAsync, usePoll } from "../ui";

const live = (t: Transfer) => t.status === "queued" || t.status === "running";

/** Status + verified download for one transfer; polls until it finishes. */
export function TransferStatus({ id, kind }: { id: string; kind: "exports" | "imports" }) {
  const t = useAsync(() => api.get<Transfer>(`/api/${kind}/${id}`), [id]);
  usePoll(t.reload, !t.data || live(t.data));
  if (!t.data) return <span className="text-xs text-gray-500">starting…</span>;
  const d = t.data;
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm">
      <Badge>{d.status}</Badge>
      <span className="text-xs text-gray-500">{d.detail}</span>
      {d.size != null && <span className="text-xs text-gray-500">{fmtSize(d.size)}</span>}
      {d.error && <span className="text-xs text-red-600">{d.error}</span>}
      {d.download && <a href={`/api/exports/${id}/download`}><Button variant="primary"><Download className="size-3.5" />Download ZIP</Button></a>}
    </div>
  );
}

/** Document export: pick formats; package is a ZIP with manifest + checksums, verified before download. */
export function DocExport({ docId }: { docId: string }) {
  const [fmts, setFmts] = useState<string[]>(EXPORT_FORMATS);
  const [orig, setOrig] = useState(true);
  const [tid, setTid] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const start = async () => {
    setErr(null);
    try { setTid((await api.post<{ export_id: string }>(`/api/exports/documents/${docId}`, { formats: fmts, include_original: orig })).export_id); }
    catch (e: any) { setErr(e.message); }
  };
  return (
    <Panel title="Export extraction">
      <div className="flex flex-wrap gap-3 text-sm">
        {EXPORT_FORMATS.map((f) => (
          <label key={f} className="inline-flex items-center gap-1 uppercase">
            <input type="checkbox" checked={fmts.includes(f)} onChange={(e) => setFmts(e.target.checked ? [...fmts, f] : fmts.filter((x) => x !== f))} />{f}
          </label>
        ))}
        <label className="inline-flex items-center gap-1"><input type="checkbox" checked={orig} onChange={(e) => setOrig(e.target.checked)} />original file</label>
      </div>
      <div className="mt-3 flex items-center gap-3">
        <Button variant="primary" disabled={!fmts.length} onClick={start}>Export ZIP</Button>
        {tid && <TransferStatus key={tid} id={tid} kind="exports" />}
      </div>
      <p className="mt-2 text-xs text-gray-500">JSON/JSONL keep everything (hierarchy, metadata, reviews). CSV/TXT/MD/HTML/DOCX/XLSX/PDF are readable views; the package manifest notes what each one omits.</p>
      <ErrorBox error={err} />
    </Panel>
  );
}

export default function ExportsPage() {
  const colls = useAsync(() => api.get<Collection[]>("/api/collections"), []);
  const docs = useAsync(() => api.get<{ items: Doc[] }>("/api/documents"), []);
  const transfers = useAsync(() => api.get<Transfer[]>("/api/transfers"), []);
  const auth = useAsync(() => api.get<any>("/api/auth/status"), []);
  usePoll(transfers.reload, !!transfers.data?.some(live));
  const names = colls.data?.map((c) => c.name) ?? [];
  return (
    <div className="mx-auto max-w-5xl space-y-4 px-6 py-8">
      <h1 className="text-xl font-semibold">Export & Share</h1>
      <ErrorBox error={colls.error || transfers.error} />
      <div className="grid gap-4 lg:grid-cols-2">
        <CollectionExport names={names} docs={docs.data?.items ?? []} onStart={transfers.reload} />
        <Import onStart={transfers.reload} />
      </div>
      <Transfers rows={transfers.data} />
      {auth.data && !auth.data.sharing_enabled ? (
        <Panel title="Sharing"><p className="text-sm text-gray-500">Sharing is disabled. Start the server with <code>DOCINTEL_ADMIN_TOKEN</code> and <code>DOCINTEL_SHARING=1</code> to create share links and API keys.</p></Panel>
      ) : (
        <>
          <Shares names={names} />
          <ApiKeys names={names} />
          <ApiDocs />
        </>
      )}
      <Audit />
    </div>
  );
}

function CollectionExport({ names, docs, onStart }: { names: string[]; docs: Doc[]; onStart: () => void }) {
  const [coll, setColl] = useState("");
  const [doc, setDoc] = useState("");
  const [snap, setSnap] = useState(false);
  const [tid, setTid] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const c = coll || names[0] || "";
  const start = async () => {
    setErr(null);
    try { setTid((await api.post<{ export_id: string }>(`/api/exports/collections/${encodeURIComponent(c)}`, { doc_id: doc || null, snapshot: snap })).export_id); onStart(); }
    catch (e: any) { setErr(e.message); }
  };
  return (
    <Panel title="Export vector collection">
      <div className="space-y-2 text-sm">
        <select className={cx(input, "w-full")} value={c} onChange={(e) => { setColl(e.target.value); setDoc(""); }}>{names.map((n) => <option key={n}>{n}</option>)}</select>
        <select className={cx(input, "w-full")} value={doc} onChange={(e) => setDoc(e.target.value)}>
          <option value="">All documents</option>
          {docs.filter((d) => d.collection === c).map((d) => <option key={d.id} value={d.id}>{d.filename}</option>)}
        </select>
        <label className="flex items-center gap-1"><input type="checkbox" checked={snap} disabled={!!doc} onChange={(e) => setSnap(e.target.checked)} />include Qdrant snapshot (whole collection only)</label>
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="primary" disabled={!c} onClick={start}>Export ZIP</Button>
          {tid && <TransferStatus key={tid} id={tid} kind="exports" />}
        </div>
        <p className="text-xs text-gray-500">Points with vectors, text and full payloads (JSONL), chunks.csv, manifest (model, dimensions, distance, chunking), checksums, README and a standalone import_to_qdrant.py.</p>
        <ErrorBox error={err} />
      </div>
    </Panel>
  );
}

function Import({ onStart }: { onStart: () => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [target, setTarget] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const start = async () => {
    if (!file) return;
    setErr(null);
    const fd = new FormData();
    fd.append("file", file);
    if (target.trim()) fd.append("target", target.trim());
    try { await api.post("/api/imports/collections", fd); onStart(); setFile(null); }
    catch (e: any) { setErr(e.message); }
  };
  return (
    <Panel title="Import collection package">
      <div className="space-y-2 text-sm">
        <input type="file" accept=".zip" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        <input className={cx(input, "w-full")} placeholder="New collection name (default: name in package)" value={target} onChange={(e) => setTarget(e.target.value)} />
        <Button variant="primary" disabled={!file} onClick={start}><Upload className="size-3.5" />Import</Button>
        <p className="text-xs text-gray-500">Checksums, schema, embedding model, dimensions and distance are verified first. Existing collections are never overwritten. Point count and a self-search are checked after import.</p>
        <ErrorBox error={err} />
      </div>
    </Panel>
  );
}

function Transfers({ rows }: { rows: Transfer[] | null }) {
  return (
    <Panel title="Exports & imports">
      {!rows?.length ? <Empty>No exports or imports yet.</Empty> : (
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-gray-500"><tr><th className="py-1">Kind</th><th>Target</th><th>Status</th><th>Size</th><th>Created</th><th /></tr></thead>
          <tbody>
            {rows.map((t) => (
              <tr key={t.id} className="border-t border-gray-100 align-top dark:border-gray-800">
                <td className="py-1.5">{t.kind.replace("_", " ")}</td>
                <td className="max-w-56 truncate" title={t.target}>{t.target}</td>
                <td><Badge>{t.status}</Badge> <span className="text-xs text-gray-500">{t.error || t.detail}</span>
                  {t.result && <div className="text-xs text-gray-500">{Object.entries(t.result).map(([k, v]) => `${k}: ${v}`).join(" · ")}</div>}</td>
                <td className="whitespace-nowrap">{t.size != null ? fmtSize(t.size) : "—"}</td>
                <td className="whitespace-nowrap text-xs">{fmtDate(t.created_at)}</td>
                <td>{t.status === "completed" && t.kind !== "import_collection" && <a className="underline" href={`/api/exports/${t.id}/download`}>Download</a>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Panel>
  );
}

function Shares({ names }: { names: string[] }) {
  const list = useAsync(() => api.get<any[]>("/api/shares"), []);
  const [coll, setColl] = useState("");
  const [pw, setPw] = useState("");
  const [days, setDays] = useState("7");
  const [made, setMade] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const url = (id: string) => `${location.origin}${location.pathname}#/shared/${id}`;
  const create = async () => {
    setErr(null);
    try {
      const s = await api.post<any>(`/api/shares/collections/${encodeURIComponent(coll || names[0])}`, { password: pw || null, expires_days: days ? Number(days) : null });
      setMade(url(s.id)); setPw(""); list.reload();
    } catch (e: any) { setErr(e.message); }
  };
  const revoke = async (id: string) => { try { await api.del(`/api/shares/${id}`); list.reload(); } catch (e: any) { setErr(e.message); } };
  return (
    <Panel title="Read-only share links">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <select className={input} value={coll || names[0] || ""} onChange={(e) => setColl(e.target.value)}>{names.map((n) => <option key={n}>{n}</option>)}</select>
        <input className={input} type="password" placeholder="Password (optional, ≥ 6)" value={pw} onChange={(e) => setPw(e.target.value)} />
        <select className={input} value={days} onChange={(e) => setDays(e.target.value)}>
          {["1", "7", "30", "90"].map((d) => <option key={d} value={d}>expires in {d} days</option>)}<option value="">never expires</option>
        </select>
        <Button variant="primary" disabled={!names.length} onClick={create}><Link2 className="size-3.5" />Create link</Button>
      </div>
      {made && <div className="mt-2 flex items-center gap-2 text-sm"><code className="break-all">{made}</code><Button variant="ghost" onClick={() => copy(made)}><Copy className="size-3.5" /></Button></div>}
      <ErrorBox error={err} />
      <table className="mt-3 w-full text-sm">
        <tbody>
          {list.data?.map((s) => {
            const dead = s.revoked_at || (s.expires_at && new Date(s.expires_at) < new Date());
            return (
              <tr key={s.id} className="border-t border-gray-100 dark:border-gray-800">
                <td className="py-1.5">{s.collection}</td>
                <td className="text-xs text-gray-500">{s.password ? "password" : "no password"} · {s.expires_at ? `expires ${fmtDate(s.expires_at)}` : "no expiry"} · {s.uses} searches</td>
                <td>{s.revoked_at ? <Badge tone="red">revoked</Badge> : dead ? <Badge tone="gray">expired</Badge> : <Badge tone="green">active</Badge>}</td>
                <td className="text-right">{!dead && <>
                  <Button variant="ghost" onClick={() => copy(url(s.id))}><Copy className="size-3.5" /></Button>
                  <Button variant="danger" onClick={() => revoke(s.id)}>Revoke</Button></>}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </Panel>
  );
}

function ApiKeys({ names }: { names: string[] }) {
  const list = useAsync(() => api.get<any[]>("/api/api-keys"), []);
  const [name, setName] = useState("");
  const [sel, setSel] = useState<string[]>([]);
  const [write, setWrite] = useState(false);
  const [key, setKey] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const create = async () => {
    setErr(null);
    try { setKey((await api.post<any>("/api/api-keys", { name, collections: sel, can_write: write })).key); setName(""); list.reload(); }
    catch (e: any) { setErr(e.message); }
  };
  const revoke = async (id: string) => { try { await api.del(`/api/api-keys/${id}`); list.reload(); } catch (e: any) { setErr(e.message); } };
  return (
    <Panel title="API keys (read-only search)">
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <input className={input} placeholder="Key name" value={name} onChange={(e) => setName(e.target.value)} />
        {names.map((n) => <label key={n} className="inline-flex items-center gap-1"><input type="checkbox" checked={sel.includes(n)} onChange={(e) => setSel(e.target.checked ? [...sel, n] : sel.filter((x) => x !== n))} />{n}</label>)}
        <label className="inline-flex items-center gap-1" title="Ingestion: upload, process and delete vectors in these collections"><input type="checkbox" checked={write} onChange={(e) => setWrite(e.target.checked)} />can write</label>
        <Button variant="primary" disabled={!name.trim() || !sel.length} onClick={create}><KeyRound className="size-3.5" />Create key</Button>
      </div>
      {key && <div className="mt-2 rounded-lg border border-amber-300 bg-amber-50 p-2 text-sm dark:border-amber-900 dark:bg-amber-950">
        Copy this key now. It is shown once; only its hash is stored.
        <div className="mt-1 flex items-center gap-2"><code className="break-all">{key}</code><Button variant="ghost" onClick={() => copy(key)}><Copy className="size-3.5" /></Button></div>
      </div>}
      <ErrorBox error={err} />
      <table className="mt-3 w-full text-sm">
        <tbody>
          {list.data?.map((k) => (
            <tr key={k.id} className="border-t border-gray-100 dark:border-gray-800">
              <td className="py-1.5">{k.name} <code className="text-xs text-gray-500">{k.prefix}…</code></td>
              <td className="text-xs text-gray-500">{k.collections.join(", ")} · {k.can_write ? "read + write" : "read-only"} · {k.uses} calls{k.last_used_at && ` · last ${fmtDate(k.last_used_at)}`}</td>
              <td>{k.revoked_at ? <Badge tone="red">revoked</Badge> : <Badge tone="green">active</Badge>}</td>
              <td className="text-right">{!k.revoked_at && <Button variant="danger" onClick={() => revoke(k.id)}><Trash2 className="size-3.5" />Revoke</Button>}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Panel>
  );
}

function ApiDocs() {
  const o = location.origin;
  const curl = `curl -s ${o}/api/v1/retrieve \\\n  -H "Authorization: Bearer dik_YOUR_KEY" -H "Content-Type: application/json" \\\n  -d '{"query": "warranty period", "collection": "documents", "top_k": 5}'`;
  const py = `import requests\nr = requests.post("${o}/api/v1/retrieve",\n    headers={"Authorization": "Bearer dik_YOUR_KEY"},\n    json={"query": "warranty period", "collection": "documents", "top_k": 5})\nfor hit in r.json()["results"]:\n    print(hit["filename"], hit["page_number"], hit["similarity"], hit["text"][:200])`;
  const share = `curl -s ${o}/api/shares/SHARE_ID/search -H "X-Share-Password: ..." \\\n  -H "Content-Type: application/json" -d '{"query": "warranty period"}'`;
  return (
    <Panel title="API usage">
      <div className="space-y-3 text-sm">
        <p className="text-xs text-gray-500"><code>POST /api/v1/retrieve</code> (alias <code>/search</code>): query, collection (optional when the key has one), top_k (≤ 50), document_ids, filters (type, lang, section, page_from, page_to), mode (hybrid | dense | sparse). Write keys can also upload, process and delete vectors. Full reference: <a className="underline" href="/docs" target="_blank">/docs</a> (OpenAPI) and docs/API.md; Python client: scripts/rag_client.py. Rate limit applies per key.</p>
        {[["curl", curl], ["Python", py], ["Share link (curl)", share]].map(([t, c]) => (
          <div key={t}><div className="flex items-center justify-between text-xs text-gray-500">{t}<Button variant="ghost" onClick={() => copy(c)}><Copy className="size-3.5" /></Button></div>
            <pre className="overflow-x-auto rounded-lg bg-gray-100 p-2 text-xs dark:bg-gray-900">{c}</pre></div>
        ))}
      </div>
    </Panel>
  );
}

function Audit() {
  const log = useAsync(() => api.get<any[]>("/api/audit?limit=100"), []);
  return (
    <Panel title="Audit log" actions={<Button variant="ghost" onClick={log.reload}>Refresh</Button>}>
      {!log.data?.length ? <Empty>No activity yet.</Empty> : (
        <div className="max-h-80 overflow-y-auto">
          <table className="w-full text-xs">
            <tbody>
              {log.data.map((a) => (
                <tr key={a.id} className="border-t border-gray-100 dark:border-gray-800">
                  <td className="whitespace-nowrap py-1 pr-2 text-gray-500">{fmtDate(a.at)}</td>
                  <td className="pr-2 font-medium">{a.action}</td>
                  <td className="max-w-48 truncate pr-2" title={a.target}>{a.target}</td>
                  <td className="truncate text-gray-500">{a.detail && Object.keys(a.detail).length ? JSON.stringify(a.detail) : ""}</td>
                  <td className="text-gray-500">{a.ip}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}
