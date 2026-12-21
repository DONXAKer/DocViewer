import { useState, useEffect } from "react";
import { FileSearch } from "lucide-react";
import type { Item, Model } from "./model";

const sections = {
  processes: "Бизнес-процессы",
  inputs: "Входящие взаимодействия",
  outputs: "Исходящие взаимодействия",
  storage: "Хранилища",
  jobs: "Фоновые задачи",
  sources: "Источники",
};
export type Report = Record<keyof typeof sections, string[]> & {
  summary: string;
  traces?: string[];
  coverage?: Record<string, number>;
  model: string;
  connections: {
    source: string;
    target: string;
    label: string;
    evidence: string;
  }[];
};
type Draft = {
  token: string;
  report: Report;
  steps: number;
  reused: number;
  files: number;
  indexed: number;
  excerpts: Record<string, string>;
};
type Status = {
  stage: string;
  current: string;
  done: number;
  total: number | null;
};

const labels = {
  queued: "В очереди",
  running: "Анализирую",
  pausing: "Завершаю этап",
  paused: "На паузе",
  failed: "Ошибка анализа",
  ready: "Отчёт готов",
};
type Job = {
  id: string;
  project: string;
  revision: number;
  object_id: string;
  state: keyof typeof labels;
  status: Status;
  error: string;
  full: boolean;
  description: boolean;
};
type Api = (url: string, options?: RequestInit) => Promise<any>;
const active = (j: Job) => ["running", "queued", "pausing"].includes(j.state);

export function useJobs(project: string, api: Api) {
  const [items, set] = useState<Job[]>([]);
  const [epoch, update] = useState(0);
  const [problem, fail] = useState("");
  const [waiting, wait] = useState(!!project);
  useEffect(() => {
    fail("");
    wait(!!project);
    if (!project) return;
    let cancelled = false;
    let timer: number;
    async function poll() {
      let delay = 2000;
      try {
        const values = await api(
          "analysis/jobs?project=" + encodeURIComponent(project),
        );
        if (cancelled) return;
        if (!Array.isArray(values)) throw Error("Нет списка задач");
        fail("");
        wait(false);
        set((old) =>
          JSON.stringify(old) === JSON.stringify(values) ? old : values,
        );
        delay = values.some(active) ? 900 : 9000;
      } catch {
        if (!cancelled) {
          wait(false);
          fail("Не удалось обновить список задач ИИ.");
        }
      }
      if (!cancelled) timer = window.setTimeout(poll, delay);
    }
    poll();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [project, epoch, api]);
  function sync(job?: Job) {
    if (job)
      set((old) => [
        ...old.filter(
          (x) =>
            x.object_id !== job.object_id ||
            x.project !== job.project ||
            x.description !== job.description,
        ),
        job,
      ]);
    update((i) => i + 1);
  }
  return {
    items: items.filter((x) => x.project === project),
    sync,
    problem,
    waiting,
  };
}
export function JobList({
  items,
  index,
  open,
}: {
  items: Job[];
  index: Map<string, Item>;
  open: (id: string, description: boolean) => void;
}) {
  if (!items.length) return null;
  return (
    <div className="analysis-jobs">
      <small>Анализ исходников</small>
      {items.map((j) => (
        <button
          key={j.id}
          disabled={!index.has(j.object_id)}
          onClick={() => open(j.object_id, j.description)}
        >
          <strong>{index.get(j.object_id)?.name || j.object_id}</strong>
          <span>
            {j.description && "Описание · "}
            {j.state === "ready" && j.description
              ? "Черновик готов"
              : j.state === "running" && j.status.stage
                ? j.status.stage
                : labels[j.state]}
            {active(j) &&
              !!j.status.total &&
              " · " + j.status.done + " из " + j.status.total}
          </span>
        </button>
      ))}
    </div>
  );
}

export function StudyButton({
  open,
  disabled,
}: {
  open: () => void;
  disabled?: boolean;
}) {
  return (
    <button
      className="outline"
      onClick={open}
      disabled={disabled}
      title={
        disabled
          ? "Сохраните изменения карточки"
          : "Исследовать проект с помощью ИИ"
      }
    >
      <FileSearch size={16} />
      Изучить исходники
    </button>
  );
}

export function Findings({
  report,
  excerpts,
}: {
  report: Report;
  excerpts?: Record<string, string>;
}) {
  return (
    <div className="findings">
      <p>{report.summary}</p>
      {!!report.traces?.length && (
        <details>
          <summary>Точки входа · {report.traces.length}</summary>
          <ul>
            {report.traces.map((text, i) => (
              <li key={i}>{text}</li>
            ))}
          </ul>
        </details>
      )}
      {(Object.keys(sections) as (keyof typeof sections)[]).map(
        (k) =>
          report[k].length > 0 && (
            <details key={k} open={k === "processes"}>
              <summary>
                {sections[k]} · {report[k].length}
              </summary>
              <ul>
                {report[k].map((line, i) => (
                  <li key={i}>
                    {k === "sources" ? (
                      <>
                        <code>{line}</code>
                        {excerpts?.[line] && <pre>{excerpts[line]}</pre>}
                      </>
                    ) : (
                      line
                    )}
                  </li>
                ))}
              </ul>
            </details>
          ),
      )}
      <small>{report.model}</small>
    </div>
  );
}

export default function Analysis({
  item,
  description,
  project,
  revision,
  busy,
  api,
  run,
  finish,
  job,
  sync,
  close,
}: {
  item: Item;
  description: boolean;
  job?: Job;
  sync: (job?: Job) => void;
  close: () => void;
  project: string;
  revision: number;
  busy: boolean;
  api: (url: string, options?: RequestInit) => Promise<any>;
  run: (task: () => Promise<void>) => Promise<void>;
  finish: (model: Model) => void;
}) {
  const [draft, setDraft] = useState<Draft>();
  const [text, edit] = useState("");
  const [full, setFull] = useState(job?.full ?? true);
  const [loadError, fail] = useState("");
  const status = job?.status;
  useEffect(() => {
    if (job?.state !== "ready") return;
    let live = true;
    api("analysis/jobs/" + job.id)
      .then((x) => {
        if (live) {
          setDraft(x.result);
          edit(x.result.report.summary);
        }
      })
      .catch((e) => {
        if (live) fail(String(e));
      });
    return () => {
      live = false;
    };
  }, [job?.id, job?.state, api]);
  const [refresh, setRefresh] = useState(false);
  const [useDescription, replace] = useState(false);
  const [checked, check] = useState<number[]>([]);
  const post = (path: string, data: object) =>
    api("analysis/" + path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ project, revision, object_id: item.id, ...data }),
    });
  function start() {
    run(async () =>
      sync(
        await post("jobs", { refresh, full: description || full, description }),
      ),
    );
  }
  function discard() {
    if (!job) return;
    run(async () => {
      await api("analysis/jobs/" + job.id, { method: "DELETE" });
      sync();
      if (!active(job)) close();
    });
  }
  return (
    <div className="analysis-review">
      <strong>{item.name}</strong>
      {job && active(job) ? (
        <>
          <div className="scan-progress" role="status">
            <div>
              {job.state === "running"
                ? status?.stage || labels.running
                : labels[job.state]}
              {status?.total
                ? " · готово " + status.done + " из " + status.total
                : ""}
            </div>
            <progress
              max={status?.total || 1}
              value={status?.total ? status.done : undefined}
            />
            <small>{status?.current}</small>
          </div>
          <p>
            Можно закрыть вкладку. Оставьте DocViewer и модель запущенными.
            Результат появится в списке задач проекта.
          </p>
          <div className="line">
            <button className="primary" onClick={close}>
              В фон
            </button>
            <button
              disabled={busy || job.state === "pausing"}
              onClick={discard}
            >
              Приостановить
            </button>
          </div>
        </>
      ) : job?.state === "ready" && !draft ? (
        <p>{loadError || "Открываю черновик…"}</p>
      ) : !draft ? (
        <>
          {job?.error && <p role="status">{job.error}</p>}
          {!description && (
            <label>
              Режим анализа
              <select
                value={full ? "full" : "quick"}
                onChange={(e) => setFull(e.target.value === "full")}
              >
                <option value="full">Полный · по этапам</option>
                <option value="quick">Быстрый · до 6 шагов</option>
              </select>
            </label>
          )}
          {full && (
            <p>
              Проверим каждую найденную точку входа, затем схему БД и доступные
              части файлов. Большой проект может потребовать много запросов к
              модели.
            </p>
          )}
          <p>
            Локальная модель получит фрагменты кода и настроек{" "}
            {item.kind === "db"
              ? "сервисов, связанных с этой базой"
              : "этого сервиса"}
            . Проверьте, что локальный API не пересылает запросы во внешние
            модели.
          </p>
          <p>
            Отчёт и новые связи попадут на карту только после вашего
            подтверждения.
          </p>
          <label>
            <input
              type="checkbox"
              checked={refresh}
              onChange={(e) => setRefresh(e.target.checked)}
            />
            Повторить анализ без кеша
          </label>
          <button className="primary" disabled={busy} onClick={start}>
            {job?.state === "paused" && !refresh
              ? "Продолжить"
              : job
                ? "Повторить анализ"
                : "Начать анализ"}
          </button>
          {job && (
            <button disabled={busy} onClick={discard}>
              Убрать из списка
            </button>
          )}
        </>
      ) : (
        <>
          <p>
            <small>
              Изучено файлов · {draft.files} из {draft.indexed} в индексе. Шагов
              · {draft.steps}, из кеша · {draft.reused}
            </small>
          </p>
          {job && job.revision !== revision && (
            <p className="error">
              Карта изменилась. Для сохранения повторите анализ.
            </p>
          )}
          {description ? (
            <>
              <label htmlFor="description-draft">Черновик описания</label>
              <textarea
                id="description-draft"
                rows={6}
                maxLength={4000}
                value={text}
                onChange={(e) => edit(e.target.value)}
              />
              <details>
                <summary>
                  Основания в коде · {draft.report.sources.length}
                </summary>
                {draft.report.sources.map((ref) => (
                  <div key={ref}>
                    <code>{ref}</code>
                    <pre>{draft.excerpts[ref]}</pre>
                  </div>
                ))}
              </details>
              <button
                className="primary"
                disabled={busy || job?.revision !== revision || !text.trim()}
                onClick={() =>
                  run(async () =>
                    finish(
                      await post("apply", {
                        token: draft.token,
                        edited_description: text,
                      }),
                    ),
                  )
                }
              >
                {busy ? "Сохраняю…" : "Сохранить описание"}
              </button>
            </>
          ) : (
            <>
              <Findings report={draft.report} excerpts={draft.excerpts} />
              <h3>Предложенные связи · {draft.report.connections.length}</h3>
              {draft.report.connections.map((c, i) => (
                <label key={i}>
                  <input
                    type="checkbox"
                    checked={checked.includes(i)}
                    onChange={(e) =>
                      check(
                        e.target.checked
                          ? [...checked, i]
                          : checked.filter((v) => v !== i),
                      )
                    }
                  />
                  <span>
                    <b>
                      {c.source} → {c.target}
                    </b>
                    <br />
                    {c.label}
                    <br />
                    <code>{c.evidence}</code>
                    <pre>{draft.excerpts[c.evidence]}</pre>
                  </span>
                </label>
              ))}
              {item.kind === "service" && (
                <label>
                  <input
                    type="checkbox"
                    checked={useDescription}
                    onChange={(e) => replace(e.target.checked)}
                  />
                  Заменить описание сервиса выводом ИИ
                </label>
              )}
              <button
                className="primary"
                disabled={busy || job?.revision !== revision}
                onClick={() =>
                  run(async () =>
                    finish(
                      await post("apply", {
                        token: draft.token,
                        connections: checked,
                        use_description: useDescription,
                      }),
                    ),
                  )
                }
              >
                {busy
                  ? "Сохраняю…"
                  : checked.length
                    ? "Сохранить отчёт и связи (" + checked.length + ")"
                    : "Сохранить отчёт"}
              </button>
            </>
          )}
          <button disabled={busy} onClick={discard}>
            Отклонить черновик
          </button>
        </>
      )}
    </div>
  );
}
