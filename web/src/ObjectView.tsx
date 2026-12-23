import { ArrowRight, Clock3, Eye, ListTree, Network, Route } from "lucide-react";
import { Findings, StudyButton } from "./Analysis";
import { MergeButton } from "./MergeObjects";
import ServiceEditor, { type Editor } from "./ServiceEditor";
import Markdown from "react-markdown";
import {
  byId,
  kinds,
  relation,
  type Item,
  type Link,
  type Model,
} from "./model";

type Props = {
  item: Item;
  editor?: Editor;
  merge?: () => void;
  study?: () => void;
  model: Model;
  choose: (uid: string) => void;
  hide: (uid: string) => void;
  openER: () => void;
  openInternals?: () => void;
};

const labels = {
  service: "Сервис",
  db: "База данных",
  cache: "Кеш",
  queue: "Очередь",
  topic: "Топик",
  table: "Таблица",
  external: "Внешний API",
  domain: "Домен",
  internalDomain: "Внутренний домен",
  module: "Модуль",
  operation: "Операция",
  input: "Вход",
  output: "Выход",
};
function scheduleText(schedule: string) {
  return schedule
    .replace(/fixedDelay · /g, "Пауза после завершения · ")
    .replace(/fixedRate · /g, "Интервал · ")
    .replace(/initialDelay · /g, "Задержка первого запуска · ")
    .replace(/\b(\d+) milliseconds\b/g, (_, n) =>
      Number(n) % 60000 === 0
        ? Number(n) / 60000 + " мин"
        : Number(n) % 1000 === 0
          ? Number(n) / 1000 + " с"
          : n + " мс",
    )
    .replace(/\bhours\b/g, "ч")
    .replace(/\bminutes\b/g, "мин")
    .replace(/\bseconds\b/g, "с");
}
const access = (value: string) =>
  value
    .split("/")
    .map((v) => (v === "write" ? "запись" : v === "read" ? "чтение" : v))
    .join(" и ");
function describeLink(link: Link) {
  switch (link.kind) {
    case "publish":
      return "Публикация" + (link.label ? " · " + link.label : "");
    case "consume":
      return "Подписка" + (link.label ? " · " + link.label : "");
    case "database":
      return [link.schema, access(link.label), link.owner && "владелец"]
        .filter(Boolean)
        .join(" · ");
    case "cache":
      return [
        access(link.label),
        link.key,
        link.ttl && "TTL " + link.ttl + " с",
      ]
        .filter(Boolean)
        .join(" · ");
    default:
      return relation(link);
  }
}

export default function ObjectView({
  item,
  editor,
  merge,
  study,
  model,
  choose,
  hide,
  openER,
  openInternals,
}: Props) {
  const index = byId(model);
  const tables = model.nodes.filter((n) => n.db === item.id);
  const jobs = item.schedules || [];
  const endpoints = item.endpoints || [];
  const [, Icon, color] = kinds[item.kind];
  const sides = [new Map<string, Link[]>(), new Map<string, Link[]>()];
  for (const e of model.edges) {
    if (e.kind === "er") continue;
    const incoming = e.target === item.id;
    if (!incoming && e.source !== item.id) continue;
    const neighbor = index.get(incoming ? e.source : e.target);
    if (!neighbor) continue;
    const id = neighbor.db || neighbor.id;
    if (!index.has(id)) continue;
    const groups = sides[incoming ? 0 : 1];
    if (!groups.has(id)) groups.set(id, []);
    groups.get(id)!.push(e);
  }

  function lane(side: number) {
    const groups = sides[side];
    return (
      <div className="flow-lane">
        <h3>
          {side ? "Исходящие" : "Входящие"} <small>{groups.size}</small>
        </h3>
        {!groups.size && <p className="flow-empty">Связи не обнаружены</p>}
        {[...groups].map(([uid, links]) => {
          const n = index.get(uid)!;
          const [, Symbol, ink] = kinds[n.kind];
          const entries = links.filter((e) => e.kind !== "access");
          const accesses = links.filter((e) => e.kind === "access");
          const rows = entries.map((link, i) => (
            <div className="flow-route" key={i}>
              {describeLink(link)}
            </div>
          ));
          return (
            <div className="flow-peer" key={uid}>
              <div className="line">
                <button className="flow-target" onClick={() => choose(uid)}>
                  <Symbol size={18} color={ink} />
                  <span>
                    {n.name}
                    <small>
                      {[labels[n.kind], n.engine, n.broker]
                        .filter(Boolean)
                        .join(" · ")}
                    </small>
                  </span>
                </button>
                <button
                  className="eye"
                  title={"Скрыть " + n.name}
                  onClick={() => hide(uid)}
                >
                  <Eye size={16} />
                </button>
              </div>
              {rows.length > 6 ? (
                <details>
                  <summary>Операции · {rows.length}</summary>
                  {rows}
                </details>
              ) : (
                rows
              )}
              {accesses.length > 0 && (
                <details open={accesses.length < 5}>
                  <summary>Таблицы · {accesses.length}</summary>
                  {accesses.map((e, i) => {
                    const table = index.get(e.target)!;
                    return (
                      <button
                        key={i}
                        className="row"
                        onClick={() => choose(table.id)}
                      >
                        {table.schema}.{table.name}
                        <small>{access(e.label)}</small>
                      </button>
                    );
                  })}
                </details>
              )}
            </div>
          );
        })}
      </div>
    );
  }
  return (
    <div className="object-scroll">
      <div className="object-flow">
        {lane(0)}
        <ArrowRight className="flow-arrow" aria-hidden size={24} />
        <div className="flow-core" style={{ borderTopColor: color }}>
          <div className="line">
            <Icon size={20} color={color} />
            <small>{labels[item.kind]}</small>
          </div>
          <h1>{item.name}</h1>
          {item.aliases && (
            <p>Объединены с этим объектом · {item.aliases.join(", ")}</p>
          )}
          {study && item.kind === "db" && <StudyButton open={study} />}
          {merge && !editor && <MergeButton open={merge} />}
          <small>
            {[
              item.domain,
              item.engine,
              item.broker,
              ...Object.values(item.technology || {}),
            ]
              .filter(Boolean)
              .join(" · ")}
          </small>
          {item.owner && <p>Команда · {item.owner}</p>}
          {editor ? (
            <ServiceEditor item={item} editor={editor} />
          ) : (
            item.description &&
            item.description !== item.name && <p>{item.description}</p>
          )}
          {item.internals && openInternals && (
            <button className="primary row" onClick={openInternals}>
              <Network size={16} /> Внутренняя карта · {item.internals.operations.length} операций
            </button>
          )}
          {item.analysis && (
            <details className="saved-analysis">
              <summary>Отчёт по исходникам</summary>
              <Findings report={item.analysis} />
            </details>
          )}
          {item.missing && <p>Нет описания объекта</p>}
          {item.repository && /^https?:\/\//.test(item.repository) && (
            <a href={item.repository}>Репозиторий</a>
          )}
          {jobs.length > 0 && (
            <details open className="flow-jobs">
              <summary>
                <Clock3 size={16} /> Задачи по расписанию · {jobs.length}
              </summary>
              {jobs.map((job, i) => (
                <div className="flow-job" key={i}>
                  <strong>{job.name}</strong>
                  <code>{scheduleText(job.schedule)}</code>
                  {job.zone && <small>{job.zone}</small>}
                  {job.source && (
                    <small title={job.source}>
                      {job.source.split(/[\\/]/).pop()}
                    </small>
                  )}
                </div>
              ))}
            </details>
          )}
          {endpoints.length > 0 && (
            <details open={endpoints.length <= 6}>
              <summary>
                <Route size={16} /> API и контракты · {endpoints.length}
              </summary>
              {endpoints.map((endpoint) => (
                <div className="flow-route" key={endpoint}>
                  {endpoint}
                </div>
              ))}
            </details>
          )}
          {tables.length > 0 && (
            <>
              <button className="primary row" onClick={openER}>
                <ListTree size={16} />
                Открыть ER · {tables.length} таблиц
              </button>
              <details open={tables.length <= 6}>
                <summary>Таблицы · {tables.length}</summary>
                {tables.map((t) => (
                  <button
                    className="row"
                    key={t.id}
                    onClick={() => choose(t.id)}
                  >
                    {t.schema}.{t.name}
                  </button>
                ))}
              </details>
            </>
          )}
          {Object.entries(item.diagrams || {}).map(([file, text]) => (
            <details key={file}>
              <summary>PlantUML · {file}</summary>
              <pre>{text}</pre>
            </details>
          ))}
          {item.markdown && (
            <details>
              <summary>Документация</summary>
              <Markdown skipHtml components={{ img: () => null }}>
                {item.markdown}
              </Markdown>
            </details>
          )}
        </div>
        <ArrowRight className="flow-arrow" aria-hidden size={24} />
        {lane(1)}
      </div>
    </div>
  );
}
