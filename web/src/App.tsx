import { useEffect, useState } from "react";
import { BookOpen, Database, FileText, History, PanelLeft, Plus, Search, Settings, Share2 } from "lucide-react";
import { api } from "./api";
import { Button, cx, ErrorBox, input, useAsync } from "./ui";
import UploadPage from "./pages/Upload";
import DocumentsPage from "./pages/Documents";
import DocumentPage from "./pages/Document";
import HistoryPage from "./pages/History";
import VectorsPage from "./pages/Vectors";
import SearchPage from "./pages/Search";
import SettingsPage from "./pages/Settings";
import ProjectsPage from "./pages/Projects";
import ExportsPage from "./pages/Exports";
import SharedPage from "./pages/Shared";

const NAV = [
  { path: "upload", label: "New Upload", icon: Plus },
  { path: "documents", label: "Documents", icon: FileText },
  { path: "history", label: "Processing History", icon: History },
  { path: "vectors", label: "Vector Collections", icon: Database },
  { path: "search", label: "Search & Retrieval", icon: Search },
  { path: "knowledge", label: "Knowledge Base", icon: BookOpen },
  { path: "exports", label: "Export & Share", icon: Share2 },
  { path: "settings", label: "Settings", icon: Settings },
];

function useHash() {
  const [h, setH] = useState(location.hash.slice(2) || "upload");
  useEffect(() => {
    const on = () => setH(location.hash.slice(2) || "upload");
    addEventListener("hashchange", on);
    return () => removeEventListener("hashchange", on);
  }, []);
  return h;
}

export const go = (path: string) => (location.hash = "#/" + path);

/** Admin token login; shown only when the server runs with DOCINTEL_ADMIN_TOKEN. */
function Login({ onDone }: { onDone: () => void }) {
  const [tok, setTok] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const submit = async () => {
    try { await api.post("/api/auth/login", { token: tok }); onDone(); } catch (e: any) { setErr(e.message); }
  };
  return (
    <div className="mx-auto mt-24 max-w-sm space-y-3 px-6">
      <h1 className="text-xl font-semibold">DocIntel admin login</h1>
      <input autoFocus type="password" className={cx(input, "w-full")} placeholder="Admin token" value={tok} onChange={(e) => setTok(e.target.value)} onKeyDown={(e) => e.key === "Enter" && submit()} />
      <Button variant="primary" disabled={!tok} onClick={submit}>Log in</Button>
      <ErrorBox error={err} />
    </div>
  );
}

export default function App() {
  const route = useHash();
  const [open, setOpen] = useState(innerWidth > 768);
  const [section, id] = route.split("/");
  // An older API without /api/auth/status has no login: don't block the app on it.
  const auth = useAsync(() => api.get<{ auth_required: boolean; authenticated: boolean }>("/api/auth/status")
    .catch(() => ({ auth_required: false, authenticated: true })), []);

  if (section === "shared" && id) return <SharedPage token={id} />;
  if (!auth.data) return <div className="p-6"><ErrorBox error={auth.error} /></div>;
  if (auth.data.auth_required && !auth.data.authenticated) return <Login onDone={auth.reload} />;

  let page: React.ReactNode;
  if (section === "documents" && id) page = <DocumentPage id={id} />;
  else if (section === "documents") page = <DocumentsPage />;
  else if (section === "history") page = <HistoryPage />;
  else if (section === "vectors") page = <VectorsPage name={id ? decodeURIComponent(id) : undefined} />;
  else if (section === "search") page = <SearchPage scope={id} />;
  else if (section === "knowledge") page = <ProjectsPage id={id} />;
  else if (section === "exports") page = <ExportsPage />;
  else if (section === "settings") page = <SettingsPage />;
  else page = <UploadPage />;

  return (
    <div className="flex h-full">
      <aside
        className={cx(
          "flex shrink-0 flex-col border-r border-gray-200 bg-gray-50 transition-[width] duration-150 dark:border-gray-800 dark:bg-[#0d0d0d]",
          open ? "w-60" : "w-14",
        )}
      >
        <div className="flex h-14 items-center gap-2 px-3">
          <button onClick={() => setOpen(!open)} className="rounded-lg p-1.5 hover:bg-gray-200 dark:hover:bg-gray-800" aria-label="Toggle sidebar">
            <PanelLeft className="size-5" />
          </button>
          {open && <span className="font-semibold">DocIntel</span>}
        </div>
        <nav className="flex flex-col gap-0.5 px-2">
          {NAV.map(({ path, label, icon: Icon }) => (
            <a
              key={path}
              href={`#/${path}`}
              title={label}
              className={cx(
                "flex items-center gap-3 rounded-lg px-2.5 py-2 text-sm",
                section === path || (path === "upload" && !section)
                  ? "bg-gray-200 font-medium dark:bg-gray-800"
                  : "text-gray-700 hover:bg-gray-200 dark:text-gray-300 dark:hover:bg-gray-800",
              )}
            >
              <Icon className="size-4 shrink-0" />
              {open && label}
            </a>
          ))}
        </nav>
      </aside>
      <main className="min-w-0 flex-1 overflow-y-auto">{page}</main>
    </div>
  );
}
