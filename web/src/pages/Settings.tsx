import { useState } from "react";
import { api } from "../api";
import { cx, ErrorBox, Panel, useAsync } from "../ui";

function applyTheme(t: string) {
  localStorage.theme = t;
  const dark = t === "dark" || (t === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.classList.toggle("dark", dark);
}

export default function SettingsPage() {
  const [theme, setTheme] = useState(localStorage.theme || "system");
  const { data, error } = useAsync(() => api.get<any>("/api/settings"), []);
  return (
    <div className="mx-auto max-w-3xl space-y-4 px-6 py-8">
      <h1 className="text-xl font-semibold">Settings</h1>
      <Panel title="Theme">
        <div className="flex gap-2">
          {["light", "dark", "system"].map((t) => (
            <button key={t} onClick={() => { setTheme(t); applyTheme(t); }}
              className={cx("rounded-lg border px-3 py-1.5 text-sm capitalize", theme === t ? "border-gray-900 dark:border-white" : "border-gray-200 dark:border-gray-700")}>{t}</button>
          ))}
        </div>
      </Panel>
      <Panel title="Access & sharing">
        {data && <p className="text-sm">Admin login {data.auth_required ? "required" : "not required (local single-user mode)"} · sharing {data.sharing_enabled ? "enabled" : "disabled"}</p>}
        {data?.auth_required && <button className="mt-2 text-sm underline" onClick={async () => { await api.post("/api/auth/logout"); location.reload(); }}>Log out</button>}
      </Panel>
      <Panel title="Backend configuration (read-only, set via DOCINTEL_* environment variables)">
        <ErrorBox error={error} />
        {data && (
          <dl className="grid grid-cols-1 gap-y-1.5 text-sm sm:grid-cols-2">
            {[
              ["Embedding model", data.embed_model], ["Default collection", data.default_collection],
              ["Embedding batch size", data.embed_batch], ["Processing mode", data.processing_mode],
              ["Max upload size", `${data.max_upload_mb} MB`], ["Uncertain-content policy", data.vector_policy],
              ["Evidence similarity threshold", data.min_similarity],
              ["Audio / video", data.media_supported ? "supported" : "not available in this build"],
            ].map(([k, v]) => <div key={k}><dt className="text-xs text-gray-500">{k}</dt><dd>{String(v)}</dd></div>)}
            <div className="sm:col-span-2"><dt className="text-xs text-gray-500">Supported formats</dt><dd>{data.supported.join(", ")}</dd></div>
          </dl>
        )}
      </Panel>
    </div>
  );
}
