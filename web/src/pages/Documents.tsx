import { useState } from "react";
import { Trash2 } from "lucide-react";
import { api, Doc, fmtDate, fmtSize } from "../api";
import { Badge, Button, Empty, ErrorBox, input, useAsync } from "../ui";

const PER = 25;

export default function DocumentsPage() {
  const [q, setQ] = useState("");
  const [page, setPage] = useState(1);
  const { data, error, reload } = useAsync(
    () => api.get<{ items: Doc[]; total: number }>(`/api/documents?q=${encodeURIComponent(q)}&page=${page}&per_page=${PER}`), [q, page]);
  const [err, setErr] = useState<string | null>(null);
  const pages = data ? Math.max(1, Math.ceil(data.total / PER)) : 1;

  const del = async (d: Doc) => {
    if (!confirm(`Delete "${d.filename}" and all its vectors? This cannot be undone.`)) return;
    try { await api.del(`/api/documents/${d.id}`); reload(); } catch (e: any) { setErr(e.message); }
  };
  const act = async (url: string, body?: unknown) => {
    setErr(null);
    try { await api.post(url, body); reload(); } catch (e: any) { setErr(e.message); }
  };

  return (
    <div className="mx-auto max-w-6xl px-6 py-8">
      <div className="flex items-center justify-between gap-3">
        <h1 className="text-xl font-semibold">Documents</h1>
        <input className={input} placeholder="Search filename…" value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} />
      </div>
      <div className="mt-4 space-y-3"><ErrorBox error={error || err} /></div>
      {data && data.items.length === 0 ? <Empty>No documents. <a className="underline" href="#/upload">Upload some.</a></Empty> : (
        <div className="mt-4 overflow-x-auto rounded-xl border border-gray-200 dark:border-gray-800">
          <table className="w-full text-sm">
            <thead className="bg-gray-50 text-left text-xs text-gray-500 dark:bg-gray-900">
              <tr><th className="px-3 py-2">Filename</th><th>Format</th><th>Uploaded</th><th>Stage</th><th>Extraction</th><th>Chunks</th><th>Vectors</th><th>Collection</th><th className="text-right pr-3">Actions</th></tr>
            </thead>
            <tbody>
              {data?.items.map((d) => (
                <tr key={d.id} className="border-t border-gray-100 dark:border-gray-800">
                  <td className="px-3 py-2 max-w-72"><a href={`#/documents/${d.id}`} className="block truncate hover:underline" title={d.filename}>{d.parent_id && "↳ "}{d.filename}</a><span className="text-xs text-gray-500">{fmtSize(d.size)}</span></td>
                  <td>{d.format.toUpperCase()}</td>
                  <td className="whitespace-nowrap text-xs">{fmtDate(d.created_at)}</td>
                  <td title={d.stage_reason ?? ""}>{d.stage && <Badge>{d.stage}</Badge>}</td>
                  <td><Badge>{d.extract_status}</Badge></td>
                  <td>{d.chunk_count ?? "—"}</td>
                  <td><Badge>{d.vector_status}</Badge></td>
                  <td>{d.collection ?? "—"}</td>
                  <td className="pr-3">
                    <div className="flex justify-end gap-1">
                      <a href={`#/documents/${d.id}`}><Button variant="ghost">View</Button></a>
                      {d.format !== "zip" && <Button variant="ghost" onClick={() => act(`/api/documents/${d.id}/extract`)}>Reprocess</Button>}
                      {d.format !== "zip" && d.vector_status === "stored" && <Button variant="ghost" onClick={() => act(`/api/documents/${d.id}/vectorize`, { collection: d.collection })}>Re-embed</Button>}
                      <Button variant="ghost" onClick={() => del(d)} title="Delete"><Trash2 className="size-3.5 text-red-500" /></Button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {pages > 1 && (
        <div className="mt-3 flex items-center justify-end gap-2 text-sm">
          <Button disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</Button>
          <span>{page} / {pages}</span>
          <Button disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</Button>
        </div>
      )}
    </div>
  );
}
