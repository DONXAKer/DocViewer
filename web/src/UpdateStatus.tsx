import { useEffect, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";

declare const __DOCVIEWER_BUILD__: string;
type Build = { frontend: string | null; backend: string };
type Info = { running: Build; installed: Build };
type Task = {
  object_id: string;
  state: string;
  error: string;
  description: boolean;
  status: { stage?: string; done?: number; total?: number | null };
};
type Scan = { stage: string; done: number; total: number | null };

export const restartHint =
  "Остановите сервер DocViewer в его терминале (Ctrl+C), запустите обновлённую версию и обновите страницу.";

const reloadHint =
  "В браузере открыта предыдущая сборка. Сохраните изменения и обновите страницу.";
async function readStatus(signal: AbortSignal) {
  const response = await fetch("/api/status", { cache: "no-store", signal });
  if (response.status === 404 || response.status === 405)
    return { message: restartHint };
  if (!response.ok)
    throw Error("Проверка сервера не удалась · HTTP " + response.status);
  const info: Info = await response.json();
  if (!info.running?.backend || !info.installed?.backend)
    throw Error("Не удалось определить версию сервера");
  if (!info.installed.frontend)
    return {
      info,
      message:
        "Не найдена сборка интерфейса. Обновите файлы DocViewer и перезапустите сервер.",
    };
  if (
    info.running.backend !== info.installed.backend ||
    info.running.frontend !== info.installed.frontend
  )
    return { info, message: restartHint };
  return {
    info,
    message: info.running.frontend !== __DOCVIEWER_BUILD__ ? reloadHint : "",
  };
}

export async function checkGenerationServer() {
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 5000);
  try {
    const { message } = await readStatus(controller.signal);
    if (message) throw Error(message);
  } finally {
    window.clearTimeout(timeout);
  }
}

type Page = {
  state: "ready" | "missing" | "stale" | "blocked" | "reload";
  path: string;
  message: string;
  revision: number;
};
function usePage(
  project: string,
  revision: number,
  attempt: number,
  scanning: boolean,
) {
  const [result, set] = useState<{ key: string; page: Page }>();
  const key = project + "/" + revision;
  useEffect(() => {
    if (!project || scanning) return;
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 30000);
    let live = true;
    async function load() {
      try {
        const r = await fetch(
          "/api/projects/" + encodeURIComponent(project) + "/html",
          { signal: controller.signal, cache: "no-store" },
        );
        const data = await r.json();
        if (!r.ok || !data.state)
          throw Error(data.detail || "Не удалось проверить HTML");
        if (live)
          set({
            key,
            page:
              data.revision === revision
                ? data
                : {
                    ...data,
                    state: "reload",
                    message:
                      "Карта обновлена в другом окне. Обновите страницу.",
                  },
          });
      } catch (e) {
        if (live)
          set({
            key,
            page: {
              revision,
              path: "",
              state: "blocked",
              message: controller.signal.aborted
                ? "Проверка HTML заняла слишком много времени."
                : String(e),
            },
          });
      } finally {
        window.clearTimeout(timeout);
      }
    }
    load();
    return () => {
      live = false;
      controller.abort();
      window.clearTimeout(timeout);
    };
  }, [project, revision, key, attempt, scanning]);
  return project && result?.key === key ? result.page : undefined;
}

export default function UpdateStatus({
  project,
  revision,
  busy,
  dirty,
  rebuild,
  scan,
  updated,
  tasks,
  failure,
  waiting,
}: {
  project: string;
  revision: number;
  busy: boolean;
  dirty: boolean;
  rebuild: () => void;
  failure: string;
  waiting: boolean;
  scan?: Scan;
  updated?: string;
  tasks: Task[];
}) {
  const [info, setInfo] = useState<Info>();
  const [problem, setProblem] = useState("");
  const [attempt, check] = useState(0);
  const [pending, setPending] = useState(true);
  const ref = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    let disposed = false;
    const controller = new AbortController();
    let next: number;
    async function probe() {
      const timeout = window.setTimeout(() => controller.abort(), 5000);
      try {
        const { info, message } = await readStatus(controller.signal);
        if (disposed) return;
        setInfo(info);
        setProblem(message);
      } catch {
        if (!disposed) {
          setInfo(undefined);
          setProblem("Нет ответа от DocViewer. Проверьте запуск сервера.");
        }
      } finally {
        window.clearTimeout(timeout);
        if (!disposed) {
          setPending(false);
          next = window.setTimeout(() => check((n) => n + 1), 30000);
        }
      }
    }
    function close(e: Event) {
      if (ref.current && !ref.current.contains(e.target as Node))
        ref.current.open = false;
    }
    function escape(e: KeyboardEvent) {
      if (e.key === "Escape" && ref.current) ref.current.open = false;
    }
    document.addEventListener("pointerdown", close);
    document.addEventListener("keydown", escape);
    probe();
    return () => {
      disposed = true;
      controller.abort();
      window.clearTimeout(next);
      document.removeEventListener("pointerdown", close);
      document.removeEventListener("keydown", escape);
    };
  }, [attempt]);
  const page = usePage(project, revision, attempt, !!scan);
  const attention = !!project && (dirty || !page || page.state !== "ready");
  const failed =
    problem ||
    failure ||
    page?.state === "blocked" ||
    tasks.some((j) => j.state === "failed");
  const paused = tasks.some((j) => j.state === "paused");
  const syncing =
    pending ||
    waiting ||
    scan ||
    tasks.some((j) => ["running", "queued", "pausing"].includes(j.state));
  const state = failed
    ? "failed"
    : syncing || paused || attention
      ? "syncing"
      : "ready";
  const label = failed
    ? "Ошибка"
    : syncing
      ? "Синхронизация"
      : paused
        ? "На паузе"
        : !project
          ? "Всё готово"
          : dirty
            ? "Есть правки"
            : !page
              ? "Проверяю HTML"
              : page.state === "ready"
                ? "HTML актуален"
                : page.state === "missing"
                  ? "HTML отсутствует"
                  : page.state === "reload"
                    ? "Обновите страницу"
                    : "HTML устарел";
  return (
    <details className="update-status" ref={ref}>
      <summary
        data-state={state}
        title={label}
        aria-label={"Статус обновления · " + label}
      >
        <i aria-hidden="true" className="status-light" />
        <span>{label}</span>
      </summary>
      <div className="status-panel">
        <strong>Статус обновления</strong>
        <p role="status">
          {problem ||
            (info ? "Сервер и интерфейс совместимы." : "Проверяю сервер…")}
        </p>
        {failure && <p className="error">{failure}</p>}
        {project && (
          <section className="html-info">
            <strong>Автономный HTML</strong>
            <p role="status">
              {scan
                ? "Обновляю карту…"
                : dirty
                  ? "Есть несохранённые правки. Сохраните их, чтобы обновить HTML."
                  : page?.message || "Проверяю файл…"}
            </p>
            {page?.path && <code>{page.path}</code>}
            {page && ["stale", "missing"].includes(page.state) && !dirty && (
              <button
                className="primary"
                disabled={busy || !!problem}
                onClick={rebuild}
              >
                Перечитать и обновить HTML
              </button>
            )}
          </section>
        )}
        <div>
          Интерфейс <code>{__DOCVIEWER_BUILD__}</code>
        </div>
        <div>
          Сервер <code>{info?.running.backend || "версия неизвестна"}</code>
        </div>
        {info && info.running.backend !== info.installed.backend && (
          <div>
            На диске <code>{info.installed.backend}</code>
          </div>
        )}
        {scan && (
          <p>
            {scan.stage}
            {scan.total ? " · " + scan.done + " из " + scan.total : ""}
          </p>
        )}
        {updated && (
          <p>Проект обновлён · {new Date(updated).toLocaleString("ru")}</p>
        )}
        {tasks.map((j) => (
          <p key={j.object_id + String(j.description)}>
            {j.object_id} · {j.description ? "описание" : "анализ"} ·{" "}
            {j.state === "running"
              ? j.status.stage || "идёт анализ"
              : (
                  {
                    ready: "готово",
                    failed: "ошибка",
                    paused: "на паузе",
                    queued: "в очереди",
                    pausing: "завершается этап",
                  } as Record<string, string>
                )[j.state]}
            {j.error && " · " + j.error}
            {j.state === "running" &&
              !!j.status.total &&
              " · " + j.status.done + " из " + j.status.total}
          </p>
        ))}
        <button
          className="outline"
          disabled={pending}
          onClick={() => {
            setPending(true);
            check((n) => n + 1);
          }}
        >
          <RefreshCw size={14} />
          Проверить ещё раз
        </button>
      </div>
    </details>
  );
}
