import { useState } from "react";
import { Plus, Search, Trash2, X } from "lucide-react";
import { api, Collection, fmtDate, Project } from "../api";
import { go } from "../App";
import { Badge, Button, cx, Empty, ErrorBox, input, Panel, useAsync } from "../ui";

/** Knowledge base: projects group vector collections; search/RAG can be scoped to a project. */
export default function ProjectsPage({ id }: { id?: string }) {
  const list = useAsync(() => api.get<Project[]>("/api/projects"), []);
  const [name, setName] = useState("");
  const [desc, setDesc] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const create = async () => {
    setErr(null);
    try { const p = await api.post<Project>("/api/projects", { name: name.trim(), description: desc.trim() || null }); setName(""); setDesc(""); await list.reload(); go(`knowledge/${p.id}`); }
    catch (e: any) { setErr(e.message); }
  };
  return (
    <div className="mx-auto max-w-5xl space-y-4 px-6 py-8">
      <h1 className="text-xl font-semibold">Project Knowledge Base</h1>
      <ErrorBox error={err || list.error} />
      <div className="grid gap-4 md:grid-cols-[16rem_1fr]">
        <div className="space-y-2">
          {list.data?.map((p) => (
            <a key={p.id} href={`#/knowledge/${p.id}`} className={cx("block rounded-lg border px-3 py-2 text-sm", p.id === id ? "border-gray-900 dark:border-white" : "border-gray-200 hover:bg-gray-50 dark:border-gray-800 dark:hover:bg-gray-900")}>
              <div className="font-medium">{p.name}</div>
              <div className="text-xs text-gray-500">{p.collections.length} collection(s)</div>
            </a>
          ))}
          <div className="space-y-2 rounded-lg border border-dashed border-gray-300 p-2 dark:border-gray-700">
            <input className={cx(input, "w-full")} placeholder="New project name" value={name} onChange={(e) => setName(e.target.value)} />
            <input className={cx(input, "w-full")} placeholder="Description (optional)" value={desc} onChange={(e) => setDesc(e.target.value)} />
            <Button variant="primary" disabled={!name.trim()} onClick={create}><Plus className="size-3.5" />Create project</Button>
          </div>
        </div>
        {id ? <ProjectView key={id} id={id} onChange={list.reload} /> : <Empty>Select or create a project. Add documents from a document page with “Add to Project Knowledge Base”.</Empty>}
      </div>
    </div>
  );
}

function ProjectView({ id, onChange }: { id: string; onChange: () => void }) {
  const p = useAsync(() => api.get<Project>(`/api/projects/${id}`), [id]);
  const colls = useAsync(() => api.get<Collection[]>("/api/collections"), []);
  const [add, setAdd] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const act = async (fn: () => Promise<unknown>) => { setErr(null); try { await fn(); await p.reload(); onChange(); } catch (e: any) { setErr(e.message); } };
  if (!p.data) return <ErrorBox error={p.error} />;
  const d = p.data;
  const free = colls.data?.filter((c) => !d.collections.includes(c.name)) ?? [];
  const del = async () => {
    if (!confirm(`Delete project "${d.name}"? Its collections and documents are kept.`)) return;
    await act(() => api.del(`/api/projects/${id}`));
    go("knowledge");
  };
  return (
    <div className="space-y-4">
      <ErrorBox error={err} />
      <Panel title={d.name} actions={<>
        <Button onClick={() => go(`search/p:${id}`)}><Search className="size-3.5" />Search project</Button>
        <Button variant="danger" onClick={del}><Trash2 className="size-3.5" />Delete</Button></>}>
        {d.description && <p className="mb-3 text-sm text-gray-600 dark:text-gray-400">{d.description}</p>}
        <div className="text-xs text-gray-500">Collections</div>
        <div className="mt-1 flex flex-wrap items-center gap-2">
          {d.collections.map((c) => (
            <span key={c} className="inline-flex items-center gap-1 rounded-md bg-gray-100 px-2 py-0.5 text-sm dark:bg-gray-800">
              <a className="underline" href={`#/vectors/${encodeURIComponent(c)}`}>{c}</a>
              <button title="Detach (collection is kept)" onClick={() => act(() => api.del(`/api/projects/${id}/collections/${encodeURIComponent(c)}`))}><X className="size-3" /></button>
            </span>
          ))}
          {!!free.length && <>
            <select className={input} value={add} onChange={(e) => setAdd(e.target.value)}>
              <option value="">Attach collection…</option>{free.map((c) => <option key={c.name}>{c.name}</option>)}
            </select>
            <Button disabled={!add} onClick={() => act(() => api.post(`/api/projects/${id}/collections`, { collection: add })).then(() => setAdd(""))}>Attach</Button>
          </>}
        </div>
      </Panel>
      <Panel title={`Documents in the knowledge base (${d.documents?.length ?? 0})`}>
        {!d.documents?.length ? <Empty>No vectorized documents in this project's collections.</Empty> : (
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-gray-500"><tr><th className="py-1">File</th><th>Collection</th><th>Chunks</th><th>Extraction</th><th>Updated</th></tr></thead>
            <tbody>
              {d.documents.map((x) => (
                <tr key={x.id} className="border-t border-gray-100 dark:border-gray-800">
                  <td className="py-1.5"><a className="underline" href={`#/documents/${x.id}`}>{x.filename}</a></td>
                  <td>{x.collection}</td><td>{x.chunk_count}</td><td><Badge>{x.extract_status}</Badge></td>
                  <td className="text-xs">{fmtDate(x.updated_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Panel>
    </div>
  );
}
