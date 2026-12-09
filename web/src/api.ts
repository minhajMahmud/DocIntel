export type Step = { name: string; status: "pending" | "processing" | "completed" | "failed"; detail: string | null };
export type Job = {
  id: string; doc_id: string; kind: "extract" | "vectorize"; status: string; steps: Step[];
  error: string | null; created_at: string; finished_at: string | null; filename?: string;
};
export type Doc = {
  id: string; filename: string; format: string; size: number; parent_id: string | null;
  extract_status: string; vector_status: string; collection: string | null; chunk_count: number | null;
  stage: string | null; stage_reason: string | null; stage_log?: { stage: string; reason: string | null; at: string }[];
  report: any; vector_report: any; created_at: string; updated_at: string;
  jobs?: { extract: Job | null; vectorize: Job | null };
  members?: Doc[]; preview?: { pages: number; reason?: string } | null;
};
export type Element = {
  id: string; type: string; text: string; norm: string; parent_id: string | null; section: string | null;
  page: number | null; position: any; method: string; status: string; source: string; attrs: any;
  issues: string[]; lang: string;
};
export type Extraction = { document: any; report: any; elements: Element[]; reviews: Record<string, string> };
export type Chunk = {
  id: string; type: string; text: string; section: string | null; pages: number[]; page: number | null;
  element_ids: string[]; sources: string[]; lang: string; status: string; parent_id: string | null; table?: any; image?: any;
};
export type Hit = {
  chunk_id: string; doc_id: string; filename: string; page: number | null; pages: number[]; section: string | null;
  type: string; text: string; sources: string[]; chunk_status: string; score: number; similarity: number | null;
  keyword_score: number | null; rerank_score: number | null; evidence: boolean; context?: string; model_version: string;
};
export type Project = { id: string; name: string; description: string | null; created_at: string; collections: string[]; documents?: Doc[] };
export type Transfer = {
  id: string; kind: "export_document" | "export_collection" | "import_collection"; target: string; params: any; status: string;
  detail: string | null; error: string | null; size: number | null; result: any; files?: { name: string; size: number; sha256: string; note: string | null }[];
  created_at: string; finished_at: string | null; download?: boolean;
};
export const EXPORT_FORMATS = ["json", "jsonl", "csv", "txt", "md", "html", "docx", "xlsx", "pdf"];

export type Collection = { name: string; model: string; dim: number; points: number | null; storage: string; documents?: number; docs?: Doc[] };

async function req<T>(method: string, url: string, body?: unknown, headers?: Record<string, string>): Promise<T> {
  const form = body instanceof FormData;
  const r = await fetch(url, {
    method,
    headers: { ...(body && !form ? { "Content-Type": "application/json" } : {}), ...headers },
    body: form ? body : body ? JSON.stringify(body) : undefined,
  });
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`;
    try {
      const j = await r.json();
      msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
    } catch {}
    throw new Error(msg);
  }
  return r.json();
}

export const api = {
  get: <T,>(url: string) => req<T>("GET", url),
  post: <T,>(url: string, body?: unknown, headers?: Record<string, string>) => req<T>("POST", url, body ?? {}, headers),
  put: <T,>(url: string, body: unknown) => req<T>("PUT", url, body),
  del: <T,>(url: string) => req<T>("DELETE", url),
};

export type UploadResult = { id?: string; filename: string; duplicate?: boolean; job_id?: string | null; error?: string; members?: any[]; skipped?: any[] };

/** XHR instead of fetch: fetch has no upload progress events. */
export function upload(file: File, onProgress: (pct: number) => void): Promise<UploadResult> {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    const fd = new FormData();
    fd.append("files", file);
    x.upload.onprogress = (e) => e.lengthComputable && onProgress(Math.round((e.loaded / e.total) * 100));
    x.onload = () => {
      if (x.status >= 200 && x.status < 300) resolve(JSON.parse(x.responseText)[0]);
      else {
        let msg = `${x.status}`;
        try { msg = JSON.parse(x.responseText).detail ?? msg; } catch {}
        reject(new Error(typeof msg === "string" ? msg : JSON.stringify(msg)));
      }
    };
    x.onerror = () => reject(new Error("network error"));
    x.open("POST", "/api/documents/upload");
    x.send(fd);
  });
}

export const EXTRACT_STEPS = ["File uploaded", "File validation", "Content extraction", "Extraction quality verification", "Content normalization"];
export const VECTOR_STEPS = ["Intelligent chunking", "Embedding generation", "Vector database storage", "Index verification", "Processing completed"];
export const FINAL_STAGES = ["RAG_READY", "NEEDS_REVIEW", "PROCESSING_FAILED", "EXTRACTED"];

export function fmtSize(n: number) {
  return n < 1024 ? `${n} B` : n < 2 ** 20 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 2 ** 20).toFixed(1)} MB`;
}
export function fmtDate(s: string) {
  return new Date(s).toLocaleString();
}
