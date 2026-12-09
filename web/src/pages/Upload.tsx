import { useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, ExternalLink, Upload as UploadIcon } from "lucide-react";
import { api, Doc, fmtSize, upload } from "../api";
import { Badge, Button, ErrorBox, isActive, Steps, usePoll } from "../ui";

const ACCEPT = ".pdf,.docx,.doc,.xlsx,.xls,.pptx,.ppt,.csv,.txt,.md,.html,.htm,.json,.xml,.png,.jpg,.jpeg,.tif,.tiff,.bmp,.webp,.markdown,.tsv,.xlsm,.zip,.mp3,.wav,.m4a,.mp4,.mkv,.mov,.webm";

type Item = { key: string; file: File; progress: number; uploadStatus: "queued" | "uploading" | "uploaded" | "failed"; error?: string; docId?: string; duplicate?: boolean; members?: any[]; skipped?: any[]; doc?: Doc };

export default function UploadPage() {
  const [items, setItems] = useState<Item[]>([]);
  const [drag, setDrag] = useState(false);
  const [maxMb, setMaxMb] = useState(200);
  const inputRef = useRef<HTMLInputElement>(null);
  const patch = (key: string, p: Partial<Item>) => setItems((xs) => xs.map((x) => (x.key === key ? { ...x, ...p } : x)));

  useEffect(() => { api.get<any>("/api/settings").then((s) => setMaxMb(s.max_upload_mb)).catch(() => {}); }, []);

  const add = (files: FileList | File[]) => {
    const next = Array.from(files).map((f) => ({ key: crypto.randomUUID(), file: f, progress: 0, uploadStatus: "queued" as const }));
    setItems((xs) => [...next, ...xs]);
    next.forEach(async (it) => {
      if (it.file.size > maxMb * 2 ** 20) return patch(it.key, { uploadStatus: "failed", error: `exceeds ${maxMb} MB limit` });
      patch(it.key, { uploadStatus: "uploading" });
      try {
        const r = await upload(it.file, (progress) => patch(it.key, { progress }));
        if (r.error) return patch(it.key, { uploadStatus: "failed", error: r.error });
        patch(it.key, { uploadStatus: "uploaded", progress: 100, docId: r.id, duplicate: r.duplicate, members: r.members, skipped: r.skipped });
      } catch (e: any) {
        patch(it.key, { uploadStatus: "failed", error: e.message });
      }
    });
  };

  // Real backend status for every uploaded document.
  const tracked = items.filter((i) => i.docId);
  const active = tracked.some((i) => !i.doc || isActive(i.doc.jobs?.extract) || isActive(i.doc.jobs?.vectorize));
  usePoll(async () => {
    const docs = await Promise.all(tracked.map((i) => api.get<Doc>(`/api/documents/${i.docId}`).catch(() => undefined)));
    setItems((xs) => xs.map((x) => { const k = tracked.findIndex((t) => t.key === x.key); return k >= 0 && docs[k] ? { ...x, doc: docs[k] } : x; }));
  }, active);

  return (
    <div className="mx-auto max-w-4xl px-6 py-10">
      <h1 className="text-2xl font-semibold">Upload Documents</h1>
      <p className="mt-1 text-sm text-gray-500">Upload PDF, images, Word documents, spreadsheets or other supported files for extraction and vectorization.</p>

      <div
        onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e) => { e.preventDefault(); setDrag(false); add(e.dataTransfer.files); }}
        onClick={() => inputRef.current?.click()}
        className={`mt-6 flex cursor-pointer flex-col items-center justify-center rounded-2xl border-2 border-dashed px-6 py-16 text-center transition-colors ${drag ? "border-gray-500 bg-gray-50 dark:bg-gray-900" : "border-gray-300 hover:border-gray-400 dark:border-gray-700 dark:hover:border-gray-600"}`}
      >
        <UploadIcon className="size-8 text-gray-400" />
        <p className="mt-3 text-sm"><span className="font-medium">Drop files here</span> or click to browse</p>
        <p className="mt-1 text-xs text-gray-500">PDF · DOCX · DOC · XLSX · XLS · PPTX · PPT · CSV · TXT · MD · HTML · JSON · XML · PNG · JPG · TIFF · ZIP — max {maxMb} MB each</p>
        <input ref={inputRef} type="file" multiple accept={ACCEPT} className="hidden" onChange={(e) => { e.target.files && add(e.target.files); e.target.value = ""; }} />
      </div>

      {items.length > 0 && (
        <ul className="mt-6 divide-y divide-gray-200 rounded-xl border border-gray-200 dark:divide-gray-800 dark:border-gray-800">
          {items.map((it) => <Row key={it.key} it={it} />)}
        </ul>
      )}
    </div>
  );
}

function Row({ it }: { it: Item }) {
  const [open, setOpen] = useState(true);
  const ext = it.file.name.split(".").pop()?.toUpperCase();
  const d = it.doc;
  const processing = d ? (d.format === "zip" ? d.extract_status : d.vector_status !== "none" ? `vector: ${d.vector_status}` : d.extract_status) : it.uploadStatus === "uploaded" ? "queued" : "—";
  return (
    <li className="px-4 py-3">
      <div className="flex items-center gap-3">
        <button onClick={() => setOpen(!open)} className="text-gray-400">{open ? <ChevronDown className="size-4" /> : <ChevronRight className="size-4" />}</button>
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-medium">{it.file.name}</div>
          <div className="text-xs text-gray-500">{ext} · {it.file.type || "unknown type"} · {fmtSize(it.file.size)}</div>
        </div>
        <div className="flex items-center gap-2">
          {it.uploadStatus === "uploading" ? (
            <div className="h-1.5 w-24 overflow-hidden rounded-full bg-gray-200 dark:bg-gray-800"><div className="h-full bg-gray-900 dark:bg-white" style={{ width: `${it.progress}%` }} /></div>
          ) : (
            <Badge tone={it.uploadStatus === "failed" ? "red" : it.uploadStatus === "uploaded" ? "green" : "gray"}>upload: {it.uploadStatus}</Badge>
          )}
          {it.duplicate && <Badge tone="blue">already uploaded</Badge>}
          {d?.stage ? <span title={d.stage_reason ?? ""}><Badge>{d.stage}</Badge></span> : <Badge>{processing}</Badge>}
          {it.docId && <a href={`#/documents/${it.docId}`}><Button><ExternalLink className="size-3.5" />Review</Button></a>}
        </div>
      </div>
      {open && (
        <div className="mt-3 pl-7">
          <ErrorBox error={it.error} />
          {d?.stage_reason && <p className="mb-2 text-xs text-gray-500">{d.stage_reason}</p>}
          {d && d.format !== "zip" && <Steps extract={d.jobs?.extract} vectorize={d.jobs?.vectorize} />}
          {it.members && (
            <div className="space-y-1 text-sm">
              <div className="text-xs text-gray-500">Archive expanded into {it.members.length} documents{it.skipped?.length ? `, ${it.skipped.length} skipped` : ""}:</div>
              {it.members.map((m) => <div key={m.id}><a className="underline" href={`#/documents/${m.id}`}>{m.name}</a>{m.duplicate && " (already uploaded)"}</div>)}
              {it.skipped?.map((s) => <div key={s.name} className="text-amber-700 dark:text-amber-400">skipped {s.name}: {s.reason}</div>)}
            </div>
          )}
        </div>
      )}
    </li>
  );
}
