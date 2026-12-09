import { api, fmtDate, Job } from "../api";
import { Badge, Empty, ErrorBox, isActive, useAsync, usePoll } from "../ui";

export default function HistoryPage() {
  const { data, error, reload } = useAsync(() => api.get<Job[]>("/api/jobs?limit=200"), []);
  usePoll(reload, !!data?.some(isActive), 2000);
  return (
    <div className="mx-auto max-w-6xl px-6 py-8">
      <h1 className="text-xl font-semibold">Extraction History</h1>
      <div className="mt-4"><ErrorBox error={error} /></div>
      {data?.length === 0 && <Empty>No jobs yet.</Empty>}
      <ul className="mt-4 divide-y divide-gray-200 rounded-xl border border-gray-200 dark:divide-gray-800 dark:border-gray-800">
        {data?.map((j) => {
          const cur = j.steps.find((s) => s.status === "failed") ?? [...j.steps].reverse().find((s) => s.status !== "pending");
          return (
            <li key={j.id} className="px-4 py-3 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <a href={`#/documents/${j.doc_id}`} className="font-medium hover:underline">{j.filename}</a>
                <Badge tone="gray">{j.kind}</Badge>
                <Badge>{j.status}</Badge>
                <span className="ml-auto text-xs text-gray-500">{fmtDate(j.created_at)}{j.finished_at && ` → ${new Date(j.finished_at).toLocaleTimeString()}`}</span>
              </div>
              {cur && <div className="mt-1 text-xs text-gray-500">{cur.name}: {cur.detail}</div>}
              {j.error && <div className="mt-1 text-xs text-red-600 dark:text-red-400">{j.error}</div>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
