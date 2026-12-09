import { useState } from "react";
import { ArrowLeft, Trash2 } from "lucide-react";
import { api, Collection, fmtDate } from "../api";
import { go } from "../App";
import { Badge, Button, cx, Empty, ErrorBox, input, Panel, useAsync } from "../ui";

export default function VectorsPage({ name }: { name?: string }) {
  return name ? <Detail name={name} /> : <List />;
}

function List() {
  const { data, error, reload } = useAsync(() => api.get<Collection[]>("/api/collections"), []);
  const [n, setN] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const create = async () => {
    setErr(null); setBusy(true);
    try { await api.post("/api/collections", { name: n.trim() }); setN(""); reload(); } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  };
  return (
    <div className="mx-auto max-w-5xl px-6 py-8">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-semibold">Vector Database</h1>
        <div className="flex gap-2">
          <input className={input} placeholder="new collection name" value={n} onChange={(e) => setN(e.target.value)} onKeyDown={(e) => e.key === "Enter" && n.trim() && create()} />
          <Button variant="primary" disabled={!n.trim() || busy} onClick={create}>{busy ? "Creating…" : "Create collection"}</Button>
        </div>
      </div>
      <div className="mt-4 space-y-2"><ErrorBox error={error || err} /></div>
      {data?.length === 0 && <Empty>No collections yet. One is created automatically on the first vectorization.</Empty>}
      {!!data?.length && (
        <div className="mt-4 overflow-x-auto rounded-xl border border-gray-200 dark:border-gray-800">
          <table className="w-full text-sm">
            <thead className="bg-gray-50 text-left text-xs text-gray-500 dark:bg-gray-900"><tr><th className="px-3 py-2">Collection</th><th>Dimensions</th><th>Indexed points</th><th>Documents</th><th>Embedding model</th><th>Status</th></tr></thead>
            <tbody>{data.map((c) => (
              <tr key={c.name} className="border-t border-gray-100 dark:border-gray-800">
                <td className="px-3 py-2"><a className="font-medium hover:underline" href={`#/vectors/${encodeURIComponent(c.name)}`}>{c.name}</a></td>
                <td>{c.dim}</td><td>{c.points ?? "—"}</td><td>{c.documents}</td><td>{c.model}</td><td><Badge tone={c.storage === "green" ? "green" : "amber"}>{c.storage}</Badge></td>
              </tr>))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function Detail({ name }: { name: string }) {
  const { data, error, reload } = useAsync(() => api.get<Collection>(`/api/collections/${encodeURIComponent(name)}`), [name]);
  const [docId, setDocId] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const pts = useAsync(() => api.get<{ points: any[]; next: string | null }>(`/api/collections/${encodeURIComponent(name)}/points?limit=50${docId ? `&doc_id=${docId}` : ""}`), [name, docId]);
  const [confirmName, setConfirmName] = useState("");

  const removeDoc = async (id: string, fn: string) => {
    if (!confirm(`Remove all vectors of "${fn}" from ${name}? The document and its extraction are kept.`)) return;
    try { await api.del(`/api/collections/${encodeURIComponent(name)}/documents/${id}`); reload(); pts.reload(); } catch (e: any) { setErr(e.message); }
  };
  const drop = async () => {
    try { await api.del(`/api/collections/${encodeURIComponent(name)}`); go("vectors"); } catch (e: any) { setErr(e.message); }
  };

  return (
    <div className="mx-auto max-w-6xl space-y-4 px-6 py-8">
      <a href="#/vectors" className="inline-flex items-center gap-1 text-sm text-gray-500 hover:underline"><ArrowLeft className="size-4" />Collections</a>
      <h1 className="text-xl font-semibold">{name}</h1>
      <ErrorBox error={error || err} />
      {data && (
        <div className="grid grid-cols-2 gap-4 text-sm sm:grid-cols-4">
          <div><div className="text-xs text-gray-500">Dimensions</div>{data.dim}</div>
          <div><div className="text-xs text-gray-500">Indexed points</div>{data.points ?? "—"}</div>
          <div><div className="text-xs text-gray-500">Embedding model</div>{data.model}</div>
          <div><div className="text-xs text-gray-500">Storage status</div><Badge tone={data.storage === "green" ? "green" : "amber"}>{data.storage}</Badge></div>
        </div>
      )}
      <Panel title={`Documents (${data?.docs?.length ?? 0})`}>
        {!data?.docs?.length ? <Empty>No documents stored in this collection.</Empty> : (
          <table className="w-full text-sm">
            <tbody>{data.docs.map((d) => (
              <tr key={d.id} className="border-t border-gray-100 first:border-0 dark:border-gray-800">
                <td className="py-1.5"><a className="hover:underline" href={`#/documents/${d.id}`}>{d.filename}</a></td>
                <td className="text-xs text-gray-500">{d.chunk_count} chunks · {fmtDate(d.updated_at)}</td>
                <td className="text-right">
                  <Button variant="ghost" onClick={() => setDocId(d.id)}>Inspect chunks</Button>
                  <Button variant="ghost" onClick={() => removeDoc(d.id, d.filename)}><Trash2 className="size-3.5 text-red-500" /></Button>
                </td>
              </tr>))}
            </tbody>
          </table>
        )}
      </Panel>
      <Panel title="Stored chunks" actions={<input className={cx(input, "w-56")} placeholder="filter by document ID" value={docId} onChange={(e) => setDocId(e.target.value.trim())} />}>
        <ErrorBox error={pts.error} />
        {pts.data?.points.length === 0 && <Empty>No points.</Empty>}
        <div className="space-y-2">
          {pts.data?.points.map((p) => (
            <div key={p.chunk_id} className="rounded-lg border border-gray-200 p-2 text-sm dark:border-gray-800">
              <div className="flex flex-wrap gap-2 text-xs text-gray-500"><code>{p.chunk_id}</code><span>{p.filename}</span><span>p.{p.pages?.join(",") || "—"}</span>{p.section && <span>§ {p.section}</span>}<Badge tone="gray">{p.type}</Badge><Badge>{p.status}</Badge><span>{p.model_version}</span></div>
              <div className="mt-1 line-clamp-3 whitespace-pre-wrap">{p.text}</div>
            </div>
          ))}
        </div>
        {pts.data?.next && <p className="mt-2 text-xs text-gray-500">Showing first 50. Filter by document to narrow.</p>}
      </Panel>
      <Panel title="Danger zone">
        <p className="text-sm text-gray-500">Deleting the collection removes all its vectors. Documents and extractions are kept and can be re-embedded.</p>
        <div className="mt-2 flex gap-2">
          <input className={input} placeholder={`type "${name}" to confirm`} value={confirmName} onChange={(e) => setConfirmName(e.target.value)} />
          <Button variant="danger" disabled={confirmName !== name} onClick={drop}>Delete collection</Button>
        </div>
      </Panel>
    </div>
  );
}
