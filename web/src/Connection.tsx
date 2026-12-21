import { ArrowDown, X } from "lucide-react";
import { byId, kinds, type Item, type Link, type Model } from "./model";

function access(label: string) {
  return label
    .split("/")
    .map((v) => (v === "read" ? "Чтение" : v === "write" ? "Запись" : v))
    .join(" и ")
    .toLowerCase();
}

function action(e: Link) {
  switch (e.kind) {
    case "call":
      return "Вызов API";
    case "event":
      return "Входящее событие";
    case "publish":
      return "Публикация сообщения";
    case "consume":
      return "Получение сообщения";
    case "database":
      return "Доступ к БД";
    case "access":
      return "Доступ к таблице";
    case "cache":
      return "Обращение к кешу";
    case "er":
      return e.relationType === "orm"
        ? "Связь ORM"
        : e.relationType === "logical"
          ? "Логическая связь"
          : "Связь таблиц";
    default:
      return e.kind;
  }
}

function title(item: Item) {
  return item.schema ? item.schema + "." + item.name : item.name;
}

export default function Connection({
  links,
  model,
  choose,
  close,
}: {
  links: Link[];
  model: Model;
  choose: (id: string) => void;
  close: () => void;
}) {
  const index = byId(model);
  const first = links[0];
  const er = first.kind === "er";
  function endpoint(id: string, label: string) {
    const n = index.get(id)!;
    const [, Icon, color] = kinds[n.kind];
    return (
      <button className="row item" onClick={() => choose(id)}>
        <Icon color={color} size={19} />
        <div>
          <small>
            {[label, n.engine, n.broker, n.db?.slice(3)]
              .filter(Boolean)
              .join(" · ")}
          </small>
          <strong>{title(n)}</strong>
        </div>
      </button>
    );
  }
  return (
    <aside className="inspect connection" aria-label="Детали связи">
      <div className="line">
        <h2>{action(first)}</h2>
        <div className="grow" />
        <button aria-label="Закрыть детали связи" onClick={close}>
          <X size={17} />
        </button>
      </div>
      {endpoint(first.source, er ? "Таблица 1" : "Откуда")}
      {!er && <ArrowDown size={16} color="#195dba" aria-hidden />}
      {endpoint(first.target, er ? "Таблица 2" : "Куда")}
      <h4>{er ? "Описание связи" : "Операции · " + links.length}</h4>
      {links.map((e, i) => {
        const source = e.originalSource || e.source;
        const target = e.originalTarget || e.target;
        const tables =
          e.kind === "database"
            ? model.edges.filter(
                (t) =>
                  t.kind === "access" &&
                  t.source === source &&
                  index.get(t.target)?.db === target &&
                  (!e.schema || index.get(t.target)?.schema === e.schema),
              )
            : [];
        const data = ["database", "access", "cache"].includes(e.kind);
        return (
          <div key={i} className="operation">
            {e.originalSource && (
              <strong>
                {title(index.get(source)!)} → {title(index.get(target)!)}
              </strong>
            )}
            {data ? (
              <>
                {e.label && <div>Действие · {access(e.label)}</div>}
                {e.schema && <div>Схема · {e.schema}</div>}
                {e.owner && <div>Сервис владеет данными</div>}
                {e.key && (
                  <div>
                    Ключ · <code>{e.key}</code>
                  </div>
                )}
                {e.ttl != null && <div>TTL · {e.ttl} с</div>}
              </>
            ) : er ? (
              <>
                {e.label && <div>{e.label}</div>}
                <code>{e.cardinality}</code>
              </>
            ) : (
              <>
                {e.label && (
                  <div>
                    {e.kind === "call" ? "Протокол" : "Событие"} · {e.label}
                  </div>
                )}
                {e.endpoint && <code>{e.endpoint}</code>}
              </>
            )}
            {e.description && <div>{e.description}</div>}
            {tables.length > 0 && (
              <details open>
                <summary>Таблицы · {tables.length}</summary>
                {tables.map((t) => (
                  <button
                    className="row"
                    key={t.target + t.label}
                    onClick={() => choose(t.target)}
                  >
                    {title(index.get(t.target)!)}
                    <small>{access(t.label)}</small>
                  </button>
                ))}
              </details>
            )}
          </div>
        );
      })}
    </aside>
  );
}
