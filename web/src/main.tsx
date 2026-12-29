import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import Markdown from "react-markdown";
import {
  FolderPlus,
  Folder,
  RefreshCw,
  Eye,
  EyeOff,
  Upload,
  Download,
  History,
  Search,
  X,
  Network,
  ChevronRight,
  ChevronLeft,
  SlidersHorizontal,
  FileArchive,
  ArrowRight,
  Waypoints,
  PanelLeft,
} from "lucide-react";
import Connection from "./Connection";
import MapView from "./Map";
import MergeObjects, { MergeButton } from "./MergeObjects";
import Analysis, { JobList, useJobs } from "./Analysis";
import UpdateStatus, {
  restartHint,
  checkGenerationServer,
} from "./UpdateStatus";
import ObjectView from "./ObjectView";
import InternalsView from "./Internals";
import TableFields from "./TableFields";
import {
  type Item,
  type Model,
  type Direction,
  kinds,
  type Kind,
  describe,
  relation,
  domainView,
  edgeKey,
  schemaProgress,
  byId,
  walk,
} from "./model";
import { openSnapshot, type SnapshotSource } from "./snapshot";
import "./style.css";

const snapshot = document.getElementById("snapshot");
const offline = !!snapshot;
const empty: Model = { nodes: [], edges: [], warnings: [], revision: 0 };
type Preview = {
  schema_version: number;
  token: string | null;
  changes: Record<string, string>;
  warnings: string[];
};
type Version = {
  schema_version: number;
  revision: number;
  created: string;
  changes: Record<string, string>;
};
async function api(url: string, options?: RequestInit) {
  const r = await fetch("/api/" + url, options);
  if (
    r.status === 405 ||
    (r.status === 404 &&
      url === "analysis/jobs" &&
      options?.method === "POST" &&
      !r.headers.get("X-DocViewer-Schema-Version"))
  ) {
    throw Error(
      "Сервер не поддерживает " +
        (options?.method || "GET") +
        " /api/" +
        url.split("?")[0] +
        " (HTTP " +
        r.status +
        "). " +
        restartHint,
    );
  }
  const data = await r.json();
  if (!r.ok)
    throw Error(
      Array.isArray(data.detail) &&
        data.detail.some((x: { loc: string[] }) => x.loc.includes("db_schema"))
        ? "В имени схемы допустимы латинские буквы, цифры, дефис и подчёркивание"
        : typeof data.detail === "string"
          ? data.detail
          : JSON.stringify(data.detail),
    );
  return data;
}
type ScanStatus = {
  stage: string;
  current: string;
  done: number;
  total: number | null;
};
function Progress({ status }: { status: ScanStatus }) {
  const { stage, current, done, total } = status;
  return (
    <div className="scan-progress" role="status">
      <div className="line">
        <strong>{stage}</strong>
        {!!total && (
          <small>
            {done} из {total} · осталось {total - done}
          </small>
        )}
      </div>
      <progress
        aria-label={stage}
        value={total ? done : undefined}
        max={total || 1}
      />
      <small title={current}>{current}</small>
    </div>
  );
}
function Diff({ changes }: { changes: Preview["changes"] }) {
  return (
    <>
      {Object.entries(changes).map(([id, text]) => (
        <details open key={id}>
          <summary>{id}</summary>
          <pre>
            {text.split("\n").map((line, i) => (
              <div
                key={i}
                className={
                  line.startsWith("+")
                    ? "plus"
                    : line.startsWith("-")
                      ? "minus"
                      : ""
                }
              >
                {line}
              </div>
            ))}
          </pre>
        </details>
      ))}
    </>
  );
}
function ItemIcon({ n }: { n: Item }) {
  const [, Icon, color] = kinds[n.kind];
  return <Icon size={17} color={color} />;
}
const readHash = () => {
  try {
    return decodeURIComponent(location.hash.slice(1));
  } catch {
    return "";
  }
};
type Project = {
  id: string;
  name: string;
  folder: string;
  db_schema?: string | null;
  updated: string;
  revision: number;
};
type Directory = { path: string; parent: string | null; children: string[] };
function App({ source }: { source?: SnapshotSource }) {
  const [projects, setProjects] = useState<Project[]>([]);
  const [project, setProject] = useState("");
  const jobs = useJobs(offline ? "" : project, api);
  const [name, setName] = useState("");
  const [dbSchema, setDbSchema] = useState("");
  const [editing, setEditing] = useState(false);
  const [folder, setFolder] = useState("");
  const [directory, setDirectory] = useState<Directory>();
  const selectedProject = projects.find((p) => p.id === project);
  const [picking, setPicking] = useState(false);
  function browse(path?: string) {
    run(async () => {
      setPicking(true);
      try {
        if (!path) {
          const result = await api("projects/pick-folder", {
            method: "POST",
            headers: { "X-DocViewer-Picker": "1" },
          });
          if (result.native) {
            if (result.path) setFolder(result.path);
            return;
          }
        }
        setDirectory(
          await api("projects/folders?path=" + encodeURIComponent(path || ".")),
        );
      } finally {
        setPicking(false);
      }
    });
  }
  async function switchProject(pid: string, data?: Model) {
    if (pid) setModel(data || (await api("projects/" + pid)));
    else await refresh();
    setProject(pid);
    const url = new URL(location.href);
    if (pid) url.searchParams.set("project", pid);
    else url.searchParams.delete("project");
    window.history.replaceState(null, "", url);
    if (pid !== project) {
      overview();
      setConcealed([]);
    } else if (data) {
      const ids = new Set(data.nodes.map((n) => n.id));
      if (anchor && !ids.has(anchor)) overview();
      else if (id && !ids.has(id)) choose("");
      setConcealed((old) => old.filter((i) => ids.has(i)));
    }
  }
  function openProject(edit: boolean) {
    const data = edit ? selectedProject : undefined;
    setEditing(!!data);
    setDbSchema(data?.db_schema || "");
    setName(data?.name || "");
    setFolder(data?.folder || "");
    setDirectory(undefined);
    modal("project");
  }
  const [progress, setProgress] = useState<ScanStatus>();
  function scanProject(create: boolean) {
    run(async () => {
      const token = Array.from(
        crypto.getRandomValues(new Uint8Array(16)),
        (x) => x.toString(16).padStart(2, "0"),
      ).join("");
      const path = create
        ? editing
          ? "projects/" + project
          : "projects"
        : "projects/" + project + "/rescan";
      let active = true;
      let timer: number | undefined;
      setProgress({
        stage: "Поиск файлов",
        current: create ? folder : selectedProject?.folder || "",
        done: 0,
        total: null,
      });
      async function poll() {
        try {
          const value = await api("projects/progress/" + token);
          if (active && value) setProgress(value);
        } catch {
          /* The scan request reports any terminal error. */
        }
        if (active) timer = window.setTimeout(poll, 350);
      }
      timer = window.setTimeout(poll, 150);
      try {
        const data = await api(
          path +
            "?progress_id=" +
            token +
            (create ? "" : "&revision=" + model.revision),
          {
            method: create && editing ? "PUT" : "POST",
            headers: { "Content-Type": "application/json" },
            body: create
              ? JSON.stringify({
                  name: name.trim(),
                  folder: folder.trim(),
                  db_schema: dbSchema.trim() || null,
                })
              : undefined,
          },
        );
        setProjects(await api("projects"));
        await switchProject(data.id, data);
        modal("");
      } finally {
        active = false;
        window.clearTimeout(timer);
        setProgress(undefined);
      }
    });
  }

  const [model, setModel] = useState<Model>(() =>
    source?.model ?? empty,
  );
  const [id, select] = useState(readHash);
  const navigation = React.useRef(id);
  const [mode, setMode] = useState<
    "all" | "domains" | "er" | "impact" | "object" | "internals"
  >("all");
  const [selectedEdge, pickEdge] = useState("");
  useEffect(() => pickEdge(""), [mode, project, model, id]);
  useEffect(() => {
    if (!selectedEdge) return;
    const cancel = (e: KeyboardEvent) => {
      if (e.key === "Escape") pickEdge("");
    };
    window.addEventListener("keydown", cancel);
    return () => window.removeEventListener("keydown", cancel);
  }, [selectedEdge]);
  const [anchor, setAnchor] = useState("");
  const [query, search] = useState("");
  const [kind, filter] = useState<Kind | "">("");
  const [domain, setDomain] = useState("");
  const [protocol, setProtocol] = useState("");
  const [tech, setTech] = useState("");
  const [concealed, setConcealed] = useState<string[]>([]);
  function toggleObject(uid: string) {
    if (mode === "object" && uid === id) overview();
    setConcealed((old) =>
      old.includes(uid) ? old.filter((x) => x !== uid) : [...old, uid],
    );
  }
  const [showLogical, setShowLogical] = useState(true);
  const [hidden, hide] = useState<string[]>([]);
  const [depth, setDepth] = useState(2);
  const [direction, setDirection] = useState<Direction>("both");
  const [dialog, open] = useState("");
  const [error, setError] = useState("");
  const [preview, setPreview] = useState<Preview>();
  const [history, setHistory] = useState<Version[]>([]);
  const [target, setTarget] = useState("");
  const [busy, setBusy] = useState(false);
  const [editorStatus, setEditorStatus] = useState<{
    failure: string;
    waiting: boolean;
    dirty?: boolean;
  }>({
    failure: "",
    waiting: false,
  });
  const [left, setLeft] = useState(innerWidth > 740);
  const [loading, setLoading] = useState(!offline);
  const index = React.useMemo(() => byId(model), [model]);
  const detailId = mode === "er" ? anchor : index.get(id)?.db || id;
  const [detailStatus, setDetailStatus] = useState("");
  useEffect(() => {
    let active = true;
    const pending = source?.details(detailId);
    setDetailStatus(pending ? "Загрузка деталей…" : "");
    pending?.then((details) => {
      if (!active) return;
      setModel((previous) => ({
        ...previous,
        nodes: previous.nodes.map((node) => details[node.id] ? { ...node, ...details[node.id] } : node),
      }));
      setDetailStatus("");
    }).catch((err) => {
      if (active) setDetailStatus(String(err));
    });
    return () => { active = false; };
  }, [source, detailId]);
  const current = index.get(id);
  const analysisJob = jobs.items.find(
    (j) => j.object_id === id && !!j.description === (dialog === "describe"),
  );
  const root = index.get(anchor);
  const services = model.nodes.filter(
    (n) => n.kind === "service" && !n.missing,
  );
  const protocols = [
    ...new Set(
      model.edges
        .filter((e) => ["call", "event"].includes(e.kind))
        .map((e) => e.label),
    ),
  ];
  const technologies = [
    ...new Set(
      services.flatMap((n) => Object.values(n.technology || {}).map(String)),
    ),
  ];
  const groups = [...new Set(services.map((n) => n.domain || "Без домена"))];
  const demo = !model.revision && !offline;
  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
      setLoading(false);
    }
  };
  async function refresh() {
    const data = await api("catalog");
    setModel(data.revision ? data : await api("demo"));
  }
  useEffect(() => {
    if (!offline)
      run(async () => {
        const pid = new URLSearchParams(location.search).get("project");
        const items: Project[] = await api("projects");
        setProjects(items);
        if (pid && items.some((p) => p.id === pid)) {
          setProject(pid);
          setModel(await api("projects/" + pid));
        } else await refresh();
      });
    const update = () => {
      const selected = readHash();
      if (selected === navigation.current) return;
      navigation.current = selected;
      select(selected);
      setMode("all");
      setAnchor("");
      setDomain("");
      hide([]);
      setProtocol("");
      setTech("");
    };
    window.addEventListener("hashchange", update);
    return () => window.removeEventListener("hashchange", update);
  }, []);
  useEffect(() => {
    if (current && mode === "all") {
      setMode(current.db ? "er" : "object");
      setAnchor(current.db || current.id);
    }
  }, [current, mode]);
  function choose(uid: string) {
    pickEdge("");
    if (uid.startsWith("domain:")) {
      overview();
      setDomain(uid.slice(7));
      return;
    }
    select(uid);
    if (innerWidth <= 740) setLeft(false);
    const table = index.get(uid)?.db;
    if (uid) {
      if (concealed.includes(uid))
        setConcealed((ids) => ids.filter((x) => x !== uid));
      setMode(table ? "er" : "object");
      setAnchor(table || uid);
    } else if (!uid && mode === "object") {
      setMode("all");
      setAnchor("");
    }
    navigation.current = uid;
    if (uid !== readHash()) location.hash = encodeURIComponent(uid);
  }
  function overview() {
    setMode("all");
    setAnchor("");
    setDomain("");
    hide([]);
    setProtocol("");
    setTech("");
    filter("");
    search("");
    choose("");
  }
  function modal(name: string) {
    setPreview(undefined);
    setError("");
    open(name);
    setTarget(
      current?.kind === "service" && !current.missing && !demo
        ? current.id.slice(8)
        : "",
    );
    if (name === "history") run(async () => setHistory(await api("history")));
  }
  function upload(
    files: File[] | FileList,
    example = false,
    directory = false,
  ) {
    return run(async () => {
      const data = new FormData();
      if (example) {
        const r = await fetch("/api/examples/demo");
        data.append("files", await r.blob(), "demo.zip");
      } else if (directory) {
        let count = 0;
        for (const file of Array.from(files)) {
          const path = file.webkitRelativePath.split("/").slice(1).join("/");
          if (path === "manifest.json") data.append("files", file, path);
          if (
            path.startsWith("services/") &&
            /\.(ya?ml|puml|md)$/i.test(path)
          ) {
            data.append("files", file, path.slice("services/".length));
            if (/\.ya?ml$/i.test(path)) count++;
          }
        }
        if (!count)
          throw Error(
            "Выберите папку docviewer-output с каталогом services и файлами service.yaml",
          );
      } else Array.from(files).forEach((f) => data.append("files", f));
      data.append("target", target);
      setPreview(await api("import/preview", { method: "POST", body: data }));
    });
  }
  function apply() {
    run(async () => {
      await api("import/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: preview?.token }),
      });
      await refresh();
      setConcealed([]);
      overview();
      modal("");
    });
  }
  const matches = model.nodes.filter(
    (n) =>
      (!kind || n.kind === kind) &&
      (!query || [
        n.name,
        ...(n.internals?.operations.map((op) => op.name) ?? source?.terms(n.id) ?? []),
        n.id,
        ...(n.aliases || []),
        n.domain,
        n.owner,
        n.description,
        n.broker,
        n.engine,
        ...Object.values(n.technology || {}),
        ...(n.fields?.map((f) => f.name) || []),
        ...(n.endpoints || []),
        ...(n.schedules?.map((job) => job.name) || []),
      ]
        .join(" ")
        .toLowerCase()
        .includes(query.toLowerCase())),
  );
  const list = kind || query ? matches : services;
  function catalogRow(n: Item) {
    return (
      <div key={n.id} className="object-row">
        <button
          className={"row item " + (id === n.id ? "selected" : "")}
          title={n.id}
          onClick={() => choose(n.id)}
        >
          <ItemIcon n={n} />
          <div>
            {n.name}
            <small>
              {n.db
                ? kind === "db" || kind === "table"
                  ? n.schema
                  : n.db.slice(3) + " · " + n.schema
                : describe(n)}
            </small>
          </div>
        </button>
        <button
          className="eye"
          title={(concealed.includes(n.id) ? "Показать " : "Скрыть ") + n.name}
          aria-pressed={concealed.includes(n.id)}
          onClick={() => toggleObject(n.id)}
        >
          {concealed.includes(n.id) ? <EyeOff size={16} /> : <Eye size={16} />}
        </button>
      </div>
    );
  }
  function databaseList() {
    const tables = new Map<string, Item[]>();
    for (const n of kind === "table" ? matches : model.nodes) {
      if (!n.db) continue;
      if (!tables.has(n.db)) tables.set(n.db, []);
      tables.get(n.db)!.push(n);
    }
    const databases = (kind === "db" ? matches : model.nodes)
      .filter((n) => n.kind === "db" && (kind === "db" || tables.has(n.id)))
      .sort((a, b) => a.name.localeCompare(b.name));
    return databases.map((db) => {
      const children = (tables.get(db.id) || []).sort((a, b) =>
        (a.schema + "." + a.name).localeCompare(b.schema + "." + b.name),
      );
      return (
        <div key={db.id} className="db-group">
          {catalogRow(db)}
          {children.length > 0 && (
            <details
              open={
                !!query ||
                current?.db === db.id ||
                id === db.id ||
                databases.length === 1
              }
            >
              <summary>Таблицы · {children.length}</summary>
              {children.map(catalogRow)}
            </details>
          )}
        </div>
      );
    });
  }
  const distances =
    mode === "impact" ? walk(model, anchor, direction, depth) : undefined;
  const home = mode === "all" || mode === "domains";
  const visibleModel = {
    ...model,
    nodes: model.nodes.filter((n) => !concealed.includes(n.id)),
    edges: model.edges.filter(
      (e) => !concealed.includes(e.source) && !concealed.includes(e.target),
    ),
  };
  const graph = mode === "domains" ? domainView(visibleModel) : visibleModel;
  const allowed = new Set(
    graph.nodes
      .filter((n) => {
        if (concealed.includes(n.id)) return false;
        if (mode === "er") return n.db === anchor;
        if (distances) return distances.has(n.id);
        return (
          n.kind !== "table" &&
          !hidden.includes(n.kind) &&
          (!tech ||
            n.kind !== "service" ||
            Object.values(n.technology || {})
              .map(String)
              .includes(tech)) &&
          (!domain ||
            n.kind !== "service" ||
            (n.domain || "Без домена") === domain)
        );
      })
      .map((n) => n.id),
  );
  let edges = graph.edges.filter(
    (e) =>
      allowed.has(e.source) &&
      allowed.has(e.target) &&
      (mode === "er" ? e.kind === "er" : e.kind !== "er"),
  );
  const hasLogical = mode === "er" && edges.some((e) => !!e.relationType);
  if (hasLogical && !showLogical) edges = edges.filter((e) => !e.relationType);
  if (protocol && home)
    edges = edges.filter(
      (e) => ["call", "event"].includes(e.kind) && e.label === protocol,
    );
  if (home && (domain || tech || protocol)) {
    const connected = new Set(edges.flatMap((e) => [e.source, e.target]));
    for (const uid of allowed)
      if (
        (protocol || index.get(uid)?.kind !== "service") &&
        !connected.has(uid)
      )
        allowed.delete(uid);
  }
  const selectedLinks = selectedEdge
    ? edges.filter((e) => edgeKey(e) === selectedEdge)
    : [];
  useEffect(() => {
    if (!selectedLinks.length) pickEdge("");
  }, [selectedLinks.length]);
  const shown = {
    ...graph,
    edges,
    nodes: graph.nodes.filter((n) => allowed.has(n.id)),
  };
  const related = model.edges.filter((e) => e.source === id || e.target === id);
  const tables = model.nodes.filter((n) => n.db === id);
  const differences = model.nodes.filter((n) => n.differences?.length);
  const goImpact = (level: number) => {
    setAnchor(id);
    setMode("impact");
    setDirection("both");
    setDepth(level);
  };
  const exportUrl = (fmt: string, scope = "") =>
    "/api/export/" +
    fmt +
    "?revision=" +
    model.revision +
    "&service=" +
    encodeURIComponent(scope) +
    (project ? "&project=" + encodeURIComponent(project) : "");
  const cycleModel = {
    ...model,
    edges: model.edges.filter((e) =>
      ["call", "publish", "consume"].includes(e.kind),
    ),
  };
  const forward = walk(cycleModel, id, "out", Infinity);
  const cycle = [...walk(cycleModel, id, "in", Infinity).keys()].filter(
    (k) => k !== id && forward.has(k),
  );
  if (loading) return <div className="empty">Загрузка карты…</div>;
  return (
    <>
      <header>
        <button className="icon" title="Каталог" onClick={() => setLeft(!left)}>
          <PanelLeft size={18} />
        </button>
        <button className="brand" onClick={overview}>
          <Waypoints size={24} />
          DocViewer
        </button>
        <span className="revision">
          {offline ? "Снимок" : demo ? "Демо" : "Редакция " + model.revision} ·
          Формат v{model.schema_version ?? 1}
        </span>
        {detailStatus && <span role="status">{detailStatus}</span>}
        {!offline && (
          <UpdateStatus
            project={project}
            revision={model.revision}
            dirty={!!editorStatus.dirty}
            busy={busy}
            rebuild={() => scanProject(false)}
            failure={error || editorStatus.failure || jobs.problem}
            waiting={jobs.waiting || editorStatus.waiting}
            scan={progress}
            updated={selectedProject?.updated}
            tasks={jobs.items}
          />
        )}
        <div className="grow" />
        {!offline && (
          <>
            <button
              className="primary open-project"
              title="Открыть проект"
              disabled={busy}
              onClick={() => openProject(false)}
            >
              <FolderPlus size={16} />
              Открыть проект
            </button>
            {project ? (
              <button
                className="outline"
                title="Перечитать"
                disabled={busy}
                onClick={() => scanProject(false)}
              >
                <RefreshCw size={16} />
                <span>{progress ? "Чтение…" : "Перечитать"}</span>
              </button>
            ) : (
              <>
                <button onClick={() => modal("history")} title="История">
                  <History size={17} />
                  <span>История</span>
                </button>
                <button
                  onClick={() => modal("import")}
                  title="Импорт"
                  className="outline"
                >
                  <Upload size={16} />
                  <span>Импорт</span>
                </button>
              </>
            )}
            {project && (
              <a
                className="project-zip"
                title="ZIP проекта"
                aria-label="ZIP проекта"
                href={exportUrl("project")}
                download
              >
                <FileArchive size={16} />
                <span>ZIP проекта</span>
              </a>
            )}
            <button
              disabled={busy}
              onClick={() => modal("export")}
              title="Экспорт"
              className="outline"
            >
              <Download size={16} />
              <span>Экспорт</span>
            </button>
          </>
        )}
      </header>
      <main>
        {left && (
          <aside className="catalog">
            {!offline && projects.length > 0 && (
              <div className="project-selector">
                <select
                  aria-label="Проект"
                  disabled={busy}
                  value={project}
                  onChange={(e) => {
                    const pid = e.target.value;
                    run(() => switchProject(pid));
                  }}
                >
                  <option value="">Общий каталог</option>
                  {projects.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                </select>
                {selectedProject && (
                  <small>
                    Файлы сканирования
                    <br />
                    {selectedProject.folder}/docviewer-output/
                    <br />
                    {new Date(selectedProject.updated).toLocaleString("ru")}
                  </small>
                )}
              </div>
            )}
            <JobList
              items={jobs.items}
              index={index}
              open={(uid, description) => {
                choose(uid);
                modal(description ? "describe" : "study");
              }}
            />
            <div className="search">
              <Search size={16} />
              <input
                placeholder="Поиск по карте"
                aria-label="Сервис, операция, таблица или поле"
                value={query}
                onChange={(e) => search(e.target.value)}
              />
              {query && (
                <button onClick={() => search("")}>
                  <X size={14} />
                </button>
              )}
            </div>
            <button
              className={"row " + (home && !kind && !query ? "selected" : "")}
              onClick={overview}
            >
              <Network size={17} />
              Общая карта
            </button>
            {(Object.keys(kinds) as Kind[])
              .filter((k) => k !== "domain")
              .map((k) => {
                const [label, Icon, color] = kinds[k];
                return (
                  <button
                    key={k}
                    className={"row " + (kind === k ? "selected" : "")}
                    aria-pressed={kind === k}
                    onClick={() => filter(kind === k ? "" : k)}
                  >
                    <Icon color={color} size={17} />
                    {label}
                    <small>
                      {model.nodes.filter((n) => n.kind === k).length}
                    </small>
                  </button>
                );
              })}
            {differences.length > 0 && (
              <details className="schema-index">
                <summary>Расхождения схем · {differences.length}</summary>
                {differences.map((n) => (
                  <button
                    className={"row item" + (n.id === id ? " selected" : "")}
                    key={n.id}
                    onClick={() => {
                      choose(n.id);
                    }}
                  >
                    <ItemIcon n={n} />
                    <div>
                      {n.schema}.{n.name}
                      <small>
                        {n.db?.slice(3)} · {schemaProgress(n)}
                      </small>
                    </div>
                  </button>
                ))}
              </details>
            )}
            {project && !query && !kind && (
              <details className="structure">
                <summary>Структура проекта</summary>
                {services.map((service) => {
                  const targets = new Set(
                    model.edges
                      .filter((e) => e.source === service.id)
                      .map((e) => e.target),
                  );
                  const resources = model.nodes.filter(
                    (n) => targets.has(n.id) && n.kind !== "table",
                  );
                  return (
                    <details key={service.id}>
                      <summary>
                        {model.folders?.[service.id] || service.name}
                      </summary>
                      <button
                        className="row"
                        onClick={() => choose(service.id)}
                      >
                        <ItemIcon n={service} />
                        {service.name}
                      </button>
                      {resources.map((n) => (
                        <React.Fragment key={n.id}>
                          <button className="row" onClick={() => choose(n.id)}>
                            <ItemIcon n={n} />
                            {n.name}
                          </button>
                          {n.kind === "db" &&
                            model.nodes
                              .filter((t) => t.db === n.id)
                              .map((t) => (
                                <button
                                  key={t.id}
                                  className="row child"
                                  onClick={() => choose(t.id)}
                                >
                                  {t.schema}.{t.name}
                                </button>
                              ))}
                        </React.Fragment>
                      ))}
                    </details>
                  );
                })}
              </details>
            )}
            <h4>
              {query
                ? "Найдено · " + list.length
                : kind
                  ? kinds[kind][0]
                  : "Все сервисы"}
            </h4>
            {kind === "db" || kind === "table"
              ? databaseList()
              : list.map(catalogRow)}
            {model.warnings.length > 0 && (
              <details>
                <summary>Предупреждения · {model.warnings.length}</summary>
                {model.warnings.map((w) => (
                  <p key={w}>{w}</p>
                ))}
              </details>
            )}
          </aside>
        )}
        <section>
          {progress && !dialog && <Progress status={progress} />}
          <div className="toolbar">
            {!home && (
              <button onClick={overview} title="Общая карта">
                <ChevronLeft size={18} />
              </button>
            )}
            <h2>
              {home
                ? selectedProject?.name || "Карта системы"
                : (mode === "er"
                    ? "ER · "
                    : mode === "object"
                      ? "Связи · "
                      : mode === "internals"
                        ? "Внутренняя карта · "
                        : "Влияние · ") + (mode === "internals" ? current?.name : root?.name)}
            </h2>
            <div className="grow" />
            {home && !offline && !demo && !!model.object_merges?.length && (
              <button
                className="outline"
                disabled={busy}
                onClick={() => modal("undoMerge")}
              >
                Отменить объединение
              </button>
            )}
            {selectedProject && home && (
              <button
                className="outline"
                disabled={busy}
                onClick={() => openProject(true)}
                title="Настройки проекта"
              >
                <SlidersHorizontal size={15} />
                Схема БД · {selectedProject.db_schema || "Авто"}
              </button>
            )}
            {hasLogical && (
              <button
                className="outline orm-switch"
                aria-pressed={showLogical}
                onClick={() => setShowLogical((v) => !v)}
              >
                {showLogical ? <Eye size={16} /> : <EyeOff size={16} />}{" "}
                Логические связи
              </button>
            )}
            {home && (
              <>
                <select
                  aria-label="Группировка"
                  value={mode === "domains" ? "*" : domain}
                  onChange={(e) => {
                    overview();
                    if (e.target.value === "*") setMode("domains");
                    else setDomain(e.target.value);
                  }}
                >
                  <option value="">Все домены</option>
                  <option value="*">Свернуть домены</option>
                  {groups.map((g) => (
                    <option key={g}>{g}</option>
                  ))}
                </select>
                <button
                  className="outline"
                  onClick={() => modal("filter")}
                  title="Фильтры"
                >
                  <SlidersHorizontal size={15} />
                  {hidden.length + Number(!!protocol) + Number(!!tech) ||
                    "Фильтры"}
                </button>
              </>
            )}
            {mode === "object" && (
              <>
                <button className="outline" onClick={() => goImpact(1)}>
                  <Network size={16} /> На графе
                </button>
                <button className="primary" onClick={() => goImpact(2)}>
                  Анализ влияния
                </button>
              </>
            )}
            {mode === "impact" && (
              <>
                <select
                  aria-label="Направление"
                  value={direction}
                  onChange={(e) => setDirection(e.target.value as Direction)}
                >
                  <option value="both">Все связи</option>
                  <option value="in">Входящие</option>
                  <option value="out">Исходящие</option>
                </select>
                <select
                  aria-label="Глубина"
                  value={depth}
                  onChange={(e) => setDepth(+e.target.value)}
                >
                  {[1, 2, 3, 4, 5, 10].map((d) => (
                    <option key={d} value={d}>
                      Глубина {d}
                    </option>
                  ))}
                </select>
              </>
            )}
          </div>
          {demo && (
            <div className="notice">
              Показан пример. Импортируйте свои файлы или сохраните демо.
              <button
                onClick={() => {
                  modal("import");
                  upload([], true);
                }}
              >
                Загрузить демо <ArrowRight size={14} />
              </button>
            </div>
          )}
          {error && !dialog && <p className="error">{error}</p>}
          {concealed.length > 0 && (
            <div className="notice">
              <span>Скрыто объектов · {concealed.length}</span>
              <button onClick={() => setConcealed([])}>
                <Eye size={15} />
                Показать все
              </button>
            </div>
          )}
          {mode === "internals" && current?.internals ? (
            <InternalsView
              key={[project, model.revision, current.id].join(":")}
              item={current}
              revision={model.revision}
              project={project}
              close={() => {
                setMode("all");
                setAnchor("");
                select("");
                navigation.current = "";
                if (readHash()) location.hash = "";
              }}
              busy={busy}
              save={
                !offline && !demo
                  ? async (internals) => {
                      setBusy(true);
                      try {
                        const data = await api("internals", {
                          method: "PATCH",
                          headers: { "Content-Type": "application/json" },
                          body: JSON.stringify({
                            project,
                            service: current.id,
                            revision: model.revision,
                            internals,
                          }),
                        });
                        setModel(data);
                        if (project) setProjects(await api("projects"));
                      } finally {
                        setBusy(false);
                      }
                    }
                  : undefined
              }
              request={project && !offline ? api : undefined}
              applied={(data) => {
                setModel(data);
                if (project) void api("projects").then(setProjects);
              }}
            />
          ) : mode === "object" && current ? (
            <ObjectView
              key={[project, model.revision, current.id].join(":")}
              item={current}
              study={project && !offline ? () => modal("study") : undefined}
              merge={!offline && !demo ? () => modal("merge") : undefined}
              editor={
                !offline &&
                !demo &&
                !current.missing &&
                current.kind === "service"
                  ? {
                      services,
                      onStatus: setEditorStatus,
                      merge: () => modal("merge"),
                      study: project ? () => modal("study") : undefined,
                      generate: project
                        ? async () => {
                            await checkGenerationServer();
                            const job = await api("analysis/jobs", {
                              method: "POST",
                              headers: { "Content-Type": "application/json" },
                              body: JSON.stringify({
                                project,
                                object_id: current.id,
                                revision: model.revision,
                                full: true,
                                description: true,
                              }),
                            });
                            if (!job.description)
                              throw Error(
                                "Сервер не поддерживает описание по исходникам. " +
                                  restartHint,
                              );
                            jobs.sync(job);
                            modal("describe");
                            return "";
                          }
                        : async () =>
                            (
                              await api("services/describe", {
                                method: "POST",
                                headers: { "Content-Type": "application/json" },
                                body: JSON.stringify({
                                  project,
                                  service: current.id,
                                  revision: model.revision,
                                }),
                              })
                            ).description,
                      save: async (fields) => {
                        setBusy(true);
                        try {
                          const data = await api("services", {
                            method: "PATCH",
                            headers: { "Content-Type": "application/json" },
                            body: JSON.stringify({
                              project,
                              service: current.id,
                              revision: model.revision,
                              ...fields,
                            }),
                          });
                          setModel((prev) => (prev === model ? data : prev));
                          if (project) setProjects(await api("projects"));
                          if (fields.domain !== undefined) setDomain("");
                        } finally {
                          setBusy(false);
                        }
                      },
                    }
                  : undefined
              }
              model={visibleModel}
              choose={choose}
              hide={toggleObject}
              openER={() => {
                setMode("er");
                setAnchor(current.id);
              }}
              openInternals={() => setMode("internals")}
            />
          ) : (
            <>
              <MapView
                selectedEdge={selectedLinks.length ? selectedEdge : ""}
                pickEdge={(uid) => {
                  pickEdge(uid);
                  if (uid && innerWidth <= 740) setLeft(false);
                }}
                toggleObject={toggleObject}
                model={shown}
                active={id}
                choose={choose}
                view={[mode, anchor, domain, project].join(":")}
                dist={distances}
              />
              <footer>
                <span>{shown.nodes.length} объектов</span>
                <span>{edges.length} связей</span>
                <div className="grow" />
                {mode === "impact" ? (
                  "1 — прямые · 2+ — потенциальные"
                ) : mode === "er" ? (
                  <>
                    <span className="er-key">Связь ER</span>
                    {hasLogical && showLogical && (
                      <span className="er-key logical">ORM / логическая</span>
                    )}
                    <span>* обязательное поле</span>
                  </>
                ) : (
                  "── Вызов / доступ 　 ┄┄ Событие"
                )}
              </footer>
            </>
          )}
        </section>
        {selectedLinks.length > 0 && !["object", "internals"].includes(mode) ? (
          <Connection
            key={selectedEdge}
            links={selectedLinks}
            model={{
              ...visibleModel,
              nodes: [
                ...visibleModel.nodes,
                ...shown.nodes.filter((n) => n.kind === "domain"),
              ],
            }}
            choose={choose}
            close={() => pickEdge("")}
          />
        ) : (
          current &&
          !["object", "internals"].includes(mode) && (
            <aside className="inspect" key={current.id}>
              <div className="line">
                <ItemIcon n={current} />
                <small>{describe(current)}</small>
                <div className="grow" />
                <button onClick={() => choose("")}>
                  <X size={17} />
                </button>
              </div>
              <h1>{current.name}</h1>
              <code>{current.id}</code>
              {current.aliases && (
                <p>Объединены с этим объектом · {current.aliases.join(", ")}</p>
              )}
              {!offline && !demo && (
                <MergeButton open={() => modal("merge")} disabled={busy} />
              )}
              <p>{current.description}</p>
              {current.owner && <p>Команда · {current.owner}</p>}
              {current.technology && (
                <p>{Object.values(current.technology).join(" · ")}</p>
              )}
              {current.repository &&
                /^https?:\/\//.test(current.repository) && (
                  <a href={current.repository}>Репозиторий</a>
                )}
              {current.missing && <p>Добавьте описание при импорте.</p>}
              <button className="primary row" onClick={() => goImpact(2)}>
                <Network size={16} />
                Анализ влияния
              </button>
              {!current.db && (
                <button
                  className="outline row"
                  onClick={() => {
                    setMode("object");
                    setAnchor(id);
                  }}
                >
                  Открыть связи
                </button>
              )}
              {current.kind === "service" && (
                <button className="outline row" onClick={() => goImpact(1)}>
                  Окружение сервиса
                </button>
              )}
              {current.db && (
                <button
                  className="outline row"
                  onClick={() => {
                    choose(current.db!);
                    setAnchor(current.db!);
                    setMode("er");
                  }}
                >
                  ER · {index.get(current.db)?.name}
                </button>
              )}
              {tables.length > 0 && (
                <>
                  <button
                    className="outline row"
                    onClick={() => {
                      setAnchor(id);
                      setMode("er");
                    }}
                  >
                    Открыть ER · {tables.length} таблиц
                  </button>
                  {tables.map((n) => (
                    <button
                      className="row"
                      key={n.id}
                      onClick={() => choose(n.id)}
                    >
                      <ItemIcon n={n} />
                      {n.schema}.{n.name}
                    </button>
                  ))}
                </>
              )}
              {current.fields && (
                <TableFields
                  key={project + ":" + current.id}
                  table={current}
                  editor={
                    offline || demo
                      ? undefined
                      : {
                          busy,
                          onStatus: setEditorStatus,
                          request: async (field, changes) => {
                            if (changes) setBusy(true);
                            try {
                              const data = await api(
                                changes ? "schema" : "schema/suggest",
                                {
                                  method: changes ? "PATCH" : "POST",
                                  headers: {
                                    "Content-Type": "application/json",
                                  },
                                  body: JSON.stringify({
                                    project,
                                    revision: model.revision,
                                    table: current.id,
                                    field,
                                    ...changes,
                                  }),
                                },
                              );
                              if (changes) {
                                setModel((prev) =>
                                  prev === model ? data : prev,
                                );
                                if (project) setProjects(await api("projects"));
                              }
                              return data;
                            } finally {
                              if (changes) setBusy(false);
                            }
                          },
                        }
                  }
                />
              )}
              {(cycle.length > 0 ||
                cycleModel.edges.some(
                  (e) => e.source === id && e.target === id,
                )) && (
                <details>
                  <summary>Есть цикл взаимодействий</summary>
                  {cycle.map((k) => (
                    <button key={k} className="row" onClick={() => choose(k)}>
                      {index.get(k)?.name}
                    </button>
                  ))}
                </details>
              )}
              {mode === "impact" && distances && (
                <>
                  <h4>От {root?.name}</h4>
                  {[...distances].slice(1).map(([k, d]) => (
                    <button key={k} className="row" onClick={() => choose(k)}>
                      {index.get(k)?.name}
                      <small>{d === 1 ? "Прямая" : "Косвенная · " + d}</small>
                    </button>
                  ))}
                </>
              )}
              {["in", "out"].map((side) => {
                const links = related.filter((e) =>
                  side === "in" ? e.target === id : e.source === id,
                );
                return links.length ? (
                  <React.Fragment key={side}>
                    <h4>
                      {side === "in" ? "Входящие" : "Исходящие"} ·{" "}
                      {links.length}
                    </h4>
                    {links.map((e, i) => {
                      const n = index.get(side === "in" ? e.source : e.target)!;
                      return (
                        <button
                          className="row item"
                          key={i}
                          onClick={() => choose(n.id)}
                        >
                          <ItemIcon n={n} />
                          <div>
                            {n.name}
                            <small>{relation(e)}</small>
                          </div>
                          <ChevronRight size={14} />
                        </button>
                      );
                    })}
                  </React.Fragment>
                ) : null;
              })}
              {Object.entries(current.diagrams || {}).map(([file, text]) => (
                <details key={file}>
                  <summary>PlantUML · {file}</summary>
                  <pre>{text}</pre>
                </details>
              ))}
              <Markdown skipHtml components={{ img: () => null }}>
                {current.markdown}
              </Markdown>
            </aside>
          )
        )}
      </main>
      {dialog && (
        <div
          className="shade"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget && !busy) modal("");
          }}
        >
          <article role="dialog">
            <div className="line">
              <h2>
                {
                  {
                    project: editing ? "Настройки проекта" : "Открыть проект",
                    import: "Импорт архитектуры",
                    history: "История изменений",
                    export: "Экспорт карты",
                    filter: "Слои карты",
                    merge: "Объединить объекты",
                    study: "Анализ исходников",
                    describe: "Описание по исходникам",
                    undoMerge: "Отменить последнее объединение",
                  }[dialog]
                }
              </h2>
              <div className="grow" />
              <button disabled={busy} onClick={() => modal("")}>
                <X size={19} />
              </button>
            </div>
            {(dialog === "study" || dialog === "describe") &&
              current &&
              project && (
                <Analysis
                  key={[project, current.id, dialog, analysisJob?.id].join(":")}
                  job={analysisJob}
                  description={dialog === "describe"}
                  sync={jobs.sync}
                  close={() => modal("")}
                  item={current}
                  project={project}
                  revision={model.revision}
                  busy={busy}
                  api={api}
                  run={run}
                  finish={(data) => {
                    jobs.sync();
                    setModel(data);
                    modal("");
                    void api("projects")
                      .then(setProjects)
                      .catch((e) => setError(String(e)));
                  }}
                />
              )}
            {(dialog === "merge" || dialog === "undoMerge") && (
              <MergeObjects
                model={model}
                item={dialog === "merge" ? current : undefined}
                busy={busy}
                apply={(source, target, undo) =>
                  run(async () => {
                    const data = await api("objects/merge", {
                      method: "POST",
                      headers: { "Content-Type": "application/json" },
                      body: JSON.stringify({
                        project,
                        revision: model.revision,
                        source,
                        target,
                        undo,
                      }),
                    });
                    setModel(data);
                    modal("");
                    overview();
                    if (!undo) choose(target);
                    if (project) setProjects(await api("projects"));
                  })
                }
              />
            )}
            {dialog === "project" && !progress && (
              <form
                className="project-form"
                onSubmit={(e) => {
                  e.preventDefault();
                  scanProject(true);
                }}
              >
                {!editing && projects.length > 0 && (
                  <>
                    <select
                      disabled={busy}
                      aria-label="Открыть сохранённый проект"
                      defaultValue=""
                      onChange={(e) => {
                        const pid = e.target.value;
                        if (pid)
                          run(async () => {
                            await switchProject(pid);
                            modal("");
                          });
                      }}
                    >
                      <option value="">Открыть сохранённый проект…</option>
                      {projects.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.name} · {p.db_schema || "Авто"}
                        </option>
                      ))}
                    </select>
                    <h2>Новый проект</h2>
                  </>
                )}
                <label>
                  Название проекта
                  <input
                    required
                    maxLength={100}
                    autoFocus
                    placeholder="Например, Маркетплейс"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                  />
                </label>
                <div className="folder-field">
                  <label htmlFor="project-folder">Папка исходников</label>
                  <div className="folder-controls">
                    <input
                      id="project-folder"
                      required
                      placeholder="Путь к проекту"
                      value={folder}
                      disabled={picking}
                      onChange={(e) => setFolder(e.target.value)}
                    />
                    <button
                      type="button"
                      className="outline"
                      disabled={busy}
                      onClick={() => directory ? setDirectory(undefined) : browse()}
                    >
                      <Folder size={16} />
                      {picking ? "Открываю…" : directory ? "Отмена" : "Обзор…"}
                    </button>
                  </div>
                </div>
                {directory && (
                  <div className="directories">
                    <button
                      type="button"
                      className="row"
                      disabled={busy}
                      onClick={() => {
                        setFolder(directory.path);
                        setDirectory(undefined);
                      }}
                    >
                      Выбрать эту папку · {directory.path}
                    </button>
                    {directory.parent && (
                      <button
                        type="button"
                        className="row"
                        disabled={busy}
                        onClick={() => browse(directory.parent!)}
                      >
                        <ChevronLeft size={16} />
                        На уровень выше
                      </button>
                    )}
                    {directory.children.map((child) => (
                      <button
                        type="button"
                        className="row"
                        key={child}
                        disabled={busy}
                        onClick={() => browse(directory.path + "/" + child)}
                      >
                        <Folder size={16} />
                        {child}
                      </button>
                    ))}
                  </div>
                )}
                <label>
                  Схема БД
                  <input
                    placeholder="Автоматически, например public"
                    maxLength={81}
                    value={dbSchema}
                    onChange={(e) => setDbSchema(e.target.value)}
                  />
                </label>
                <p>
                  Схема для таблиц без префикса, например sales. Пустое поле
                  берёт схему из настроек проекта или public.
                </p>
                <button
                  type="submit"
                  className="primary"
                  disabled={busy || !folder.trim() || !name.trim()}
                >
                  {busy && !picking
                    ? "Чтение…"
                    : editing
                      ? "Сохранить и перечитать"
                      : "Создать и сканировать"}
                </button>
              </form>
            )}
            {dialog === "filter" && (
              <>
                <select
                  aria-label="Протокол"
                  value={protocol}
                  onChange={(e) => setProtocol(e.target.value)}
                >
                  <option value="">Все связи</option>
                  {protocols.map((t) => (
                    <option key={t} value={t}>
                      Только {t}
                    </option>
                  ))}
                </select>
                {mode === "all" && (
                  <select
                    aria-label="Технология"
                    value={tech}
                    onChange={(e) => setTech(e.target.value)}
                  >
                    <option value="">Все технологии</option>
                    {technologies.map((t) => (
                      <option key={t}>{t}</option>
                    ))}
                  </select>
                )}
                {Object.entries(kinds)
                  .filter(([k]) => !["domain", "table", "service"].includes(k))
                  .map(([k, [label]]) => (
                    <label key={k}>
                      <input
                        type="checkbox"
                        checked={!hidden.includes(k)}
                        onChange={() =>
                          hide(
                            hidden.includes(k)
                              ? hidden.filter((x) => x !== k)
                              : [...hidden, k],
                          )
                        }
                      />
                      {label}
                    </label>
                  ))}
                <button className="primary" onClick={() => modal("")}>
                  Показать
                </button>
              </>
            )}
            {dialog === "import" && (
              <>
                {!preview ? (
                  <>
                    <p>
                      Выберите service.yaml с файлами .puml и .md или ZIP с
                      каталогами сервисов. До 8 МБ.
                    </p>
                    {!demo && (
                      <select
                        value={target}
                        onChange={(e) => setTarget(e.target.value)}
                      >
                        <option value="">
                          Для .puml или .md без YAML выберите сервис
                        </option>
                        {services.map((n) => (
                          <option value={n.id.slice(8)} key={n.id}>
                            {n.name}
                          </option>
                        ))}
                      </select>
                    )}
                    <label className="file">
                      <FileArchive />
                      Выбрать файлы
                      <input
                        type="file"
                        multiple
                        disabled={busy}
                        onChange={(e) => {
                          if (e.target.files?.length) upload(e.target.files);
                          e.target.value = "";
                        }}
                      />
                    </label>
                    <label className="file">
                      <Folder size={18} />
                      Выбрать папку docviewer-output
                      <input
                        type="file"
                        multiple
                        {...{ webkitdirectory: "" }}
                        disabled={busy}
                        onChange={(e) => {
                          if (e.target.files?.length)
                            upload(Array.from(e.target.files), false, true);
                          e.target.value = "";
                        }}
                      />
                    </label>
                    <p>
                      Импортёр v1 читает описания из services. Файлы без версии
                      считаются v1.{" "}
                      <a
                        href="/api/import/v1/schema"
                        target="_blank"
                        rel="noreferrer"
                      >
                        Схема service.yaml
                      </a>
                    </p>
                    <div className="line">
                      <a href="/api/examples/template">Скачать шаблон</a>
                      <a href="/api/examples/demo">Демопроект</a>
                    </div>
                    <p>
                      YAML заменяет описание сервиса целиком. Отдельные вложения
                      обновляются по имени.
                    </p>
                  </>
                ) : (
                  <>
                    <p>Формат v{preview.schema_version}</p>
                    {preview.warnings.map((w) => (
                      <p key={w}>{w}</p>
                    ))}
                    <p>
                      {preview.token
                        ? "Проверьте изменения перед публикацией."
                        : "Изменений нет"}
                    </p>
                    <Diff changes={preview.changes} />
                    <div className="line sticky">
                      <button onClick={() => setPreview(undefined)}>
                        Назад
                      </button>
                      {preview.token && (
                        <button
                          className="primary"
                          disabled={busy}
                          onClick={apply}
                        >
                          Применить изменения
                        </button>
                      )}
                    </div>
                  </>
                )}
              </>
            )}
            {dialog === "history" && (
              <>
                {!history.length && !busy && (
                  <p>Опубликованных версий пока нет.</p>
                )}
                {history.map((h) => (
                  <details key={h.revision}>
                    <summary>
                      Редакция {h.revision} · Формат v{h.schema_version ?? 1} ·{" "}
                      {new Date(h.created).toLocaleString("ru")}
                    </summary>
                    <Diff changes={h.changes} />
                    <a
                      href={exportUrl("html").replace(
                        "revision=" + model.revision,
                        "revision=" + h.revision,
                      )}
                    >
                      Скачать снимок
                    </a>
                  </details>
                ))}
              </>
            )}
            {dialog === "export" && (
              <>
                <select
                  value={target}
                  onChange={(e) => setTarget(e.target.value)}
                >
                  <option value="">Вся система</option>
                  {services.map((n) => (
                    <option key={n.id} value={n.id.slice(8)}>
                      {n.name} и окружение
                    </option>
                  ))}
                </select>
                {project && !target && (
                  <a className="download" href={exportUrl("zip")}>
                    <Download size={16} />
                    Файлы для импорта · ZIP
                  </a>
                )}
                {Object.entries({
                  html: "Автономный HTML",
                  modular: "HTML с подгрузкой деталей · ZIP",
                  markdown: "Markdown + Mermaid · ZIP",
                  json: "Модель JSON",
                }).map(([fmt, name]) => (
                  <a
                    className="download"
                    key={fmt}
                    href={exportUrl(fmt, target ? "service:" + target : "")}
                  >
                    <Download size={16} />
                    {name}
                  </a>
                ))}
              </>
            )}
            {progress ? (
              <Progress status={progress} />
            ) : (
              busy && <p>Загрузка…</p>
            )}
            {error && <p className="error">{error}</p>}
          </article>
        </div>
      )}
    </>
  );
}
const container = document.getElementById("root")!;
const root = createRoot(container);
if (snapshot) {
  root.render(<p role="status">Открываем карту…</p>);
  openSnapshot(snapshot)
    .then((source) => root.render(<App source={source} />))
    .catch(() => root.render(<p role="alert">Не удалось прочитать снимок. Проверьте файл и версию браузера.</p>));
} else root.render(<App />);
