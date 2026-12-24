import { useMemo, useState } from "react";
import { ArrowLeft, Save, Sparkles } from "lucide-react";
import MapView from "./Map";
import {
  kinds,
  type InternalEdge,
  type Internals,
  type Item,
  type Link,
  type Model,
} from "./model";

type Request = (url: string, options?: RequestInit) => Promise<any>;
type Props = {
  item: Item;
  revision: number;
  project?: string;
  close: () => void;
  busy?: boolean;
  save?: (internals: Internals) => Promise<void>;
  request?: Request;
  applied?: (model: Model) => void;
};

const edgeKey = (edge: InternalEdge) =>
  JSON.stringify([
    edge.from,
    edge.to,
    edge.type,
    ...(edge.status === "unresolved" && !edge.to
      ? [...(edge.candidates || [])].sort()
      : []),
  ]);
const clone = (value: Internals) => JSON.parse(JSON.stringify(value)) as Internals;

function hash(value: string) {
  let result = 2166136261;
  for (let i = 0; i < value.length; i++) {
    result ^= value.charCodeAt(i);
    result = Math.imul(result, 16777619);
  }
  return (result >>> 0).toString(16).padStart(8, "0");
}
function manualId(prefix: string, value: string) {
  const name =
    value
      .toLowerCase()
      .replace(/[^a-z0-9а-я_]+/gi, "-")
      .replace(/^-+|-+$/g, "") || "item";
  return `${prefix}:${name.slice(0, 70)}-${hash(value)}`;
}

function nodeName(internals: Internals, id: string) {
  const all = [
    ...internals.inputs,
    ...internals.operations,
    ...internals.outputs,
    ...internals.modules,
    ...internals.domains,
  ];
  const node = all.find((item) => item.id === id);
  if (!node) return id;
  return (
    node.name ||
    ("endpoint" in node ? node.endpoint : "") ||
    ("symbol" in node ? node.symbol : "") ||
    id
  );
}

const inputTypes: Record<string, { label: string; color: string }> = {
  http: { label: "HTTP API", color: "#2665bf" },
  webhook: { label: "Webhook API", color: "#2665bf" },
  schedule: { label: "Планировщик", color: "#a56507" },
  topic: { label: "Kafka / топик", color: "#a56507" },
  queue: { label: "Очередь сообщений", color: "#a56507" },
  telegram: { label: "Telegram", color: "#7255b5" },
  cli: { label: "Команда CLI", color: "#52677f" },
  websocket: { label: "WebSocket", color: "#087a69" },
  file: { label: "Файловое событие", color: "#087a69" },
};
const statusLabels: Record<string, string> = {
  code: "Подтверждено кодом",
  manual: "Подтверждено вручную",
  inferred: "Предположение",
  unresolved: "Требует проверки",
};
const stackLabels: Record<string, string> = {
  language: "Языки",
  framework: "Фреймворки и библиотеки",
  versions: "Версии",
};

const flowLabels: Record<string, string> = {
  handles: "обрабатывает",
  calls: "вызывает",
  dispatches: "передаёт",
  returns: "ответ",
  reads: "читает",
  writes: "записывает",
  publishes: "публикует",
  scenario: "в сценарии",
};

function interfaceModel(
  internals: Internals,
  start: string,
  view: "api" | "data",
  inferred: boolean,
  access: "all" | "read" | "write",
  showTechnical: boolean,
) {
  const inputs = new Map(internals.inputs.map((entry) => [entry.id, entry]));
  const operations = new Map(internals.operations.map((entry) => [entry.id, entry]));
  const outputs = new Map(internals.outputs.map((entry) => [entry.id, entry]));
  const edges = internals.edges.filter(
    (edge) =>
      edge.status !== "unresolved" &&
      edge.to &&
      (edge.status !== "inferred" || inferred),
  );
  const reachable = new Set<string>(start ? [start] : []);
  const queue = start ? [start] : [];
  while (queue.length) {
    const current = queue.shift()!;
    for (const edge of edges) {
      if (
        edge.from !== current ||
        !["handles", "calls", "dispatches"].includes(edge.type) ||
        !operations.has(edge.to) ||
        reachable.has(edge.to)
      )
        continue;
      reachable.add(edge.to);
      queue.push(edge.to);
    }
  }

  let links: Link[] = [];
  if (view === "api" && start) {
    links = edges
      .filter((edge) => {
        if (!["handles", "calls", "dispatches", "returns"].includes(edge.type)) return false;
        if (edge.type === "handles") return edge.from === start && reachable.has(edge.to);
        if (!reachable.has(edge.from)) return false;
        if (reachable.has(edge.to)) return edge.type !== "returns";
        const output = outputs.get(edge.to);
        return !!output && ["http", "http_response"].includes(output.kind);
      })
      .map((edge) => ({
        source: edge.from,
        target: edge.to,
        kind: edge.type,
        label: flowLabels[edge.type] || edge.type,
      }));
  }
  if (view === "data") {
    const resources = edges.filter((edge) => {
      if (!["reads", "writes", "publishes"].includes(edge.type)) return false;
      if (start && !reachable.has(edge.from)) return false;
      if (access !== "all" && edge.type !== (access === "read" ? "reads" : "writes"))
        return false;
      const output = outputs.get(edge.to);
      return !!output && !["http", "http_response"].includes(output.kind);
    });
    links = resources.map((edge) => ({
      source: edge.from,
      target: edge.to,
      kind: edge.type,
      label: flowLabels[edge.type] || edge.type,
    }));
    if (start && resources.length)
      links.push(
        ...[...new Set(resources.map((edge) => edge.from))].map((id) => ({
          source: start,
          target: id,
          kind: "scenario",
          label: flowLabels.scenario,
        })),
      );
  }

  if (!showTechnical) {
    const technical = new Set(
      internals.operations.filter((entry) => entry.kind === "technical").map((entry) => entry.id),
    );
    for (const id of technical) {
      const incoming = links.filter((edge) => edge.target === id);
      const outgoing = links.filter((edge) => edge.source === id);
      links = links.filter((edge) => edge.source !== id && edge.target !== id);
      for (const before of incoming)
        for (const after of outgoing) {
          if (before.source === after.target) continue;
          links.push({ ...after, source: before.source, target: after.target });
        }
    }
  }

  const ids = new Set(links.flatMap((edge) => [edge.source, edge.target]));
  const nodes: Item[] = [];
  for (const id of ids) {
    const input = inputs.get(id);
    if (input) {
      const type = inputTypes[input.kind];
      nodes.push({
        id,
        kind: "input",
        name: input.name || input.endpoint || id,
        color: type?.color,
        domain: type?.label || input.kind,
      });
      continue;
    }
    const operation = operations.get(id);
    if (operation) {
      nodes.push({
        id,
        kind: "operation",
        name: operation.name,
        domain: operation.layer || "операция",
      });
      continue;
    }
    const output = outputs.get(id);
    if (!output) continue;
    const kind: Item["kind"] = output.table
      ? "table"
      : output.database
        ? "db"
        : output.cache
          ? "cache"
          : output.topic
            ? "topic"
            : output.queue
              ? "queue"
              : output.kind === "http"
                ? "external"
                : "output";
    nodes.push({
      id,
      kind,
      name:
        output.name ||
        output.endpoint ||
        output.resource ||
        [output.database, output.schema, output.table].filter(Boolean).join(" · ") ||
        id,
    });
  }
  return { nodes, edges: links, warnings: [], revision: 0 } as Model;
}

function NodeDetails({
  internals,
  id,
  technology,
}: {
  internals: Internals;
  id: string;
  technology?: Record<string, string | number>;
}) {
  const [stackOpen, setStackOpen] = useState(false);
  const input = internals.inputs.find((entry) => entry.id === id);
  const operation = internals.operations.find((entry) => entry.id === id);
  const output = internals.outputs.find((entry) => entry.id === id);
  const node = input || operation || output;
  if (!node) return <p>Выберите узел на схеме, чтобы увидеть подробности.</p>;
  const name = node.name || ("endpoint" in node ? node.endpoint : "") || id;
  const type = input
    ? inputTypes[input.kind]?.label || input.kind
    : operation
      ? "Метод / операция"
      : output?.kind === "http_response"
        ? "Ответ API"
        : output?.kind === "http"
          ? "Внешний API"
          : output?.kind === "database"
            ? "Таблица базы данных"
            : output?.kind === "cache"
              ? "Кэш"
              : output?.kind === "topic"
                ? "Kafka / топик"
                : output?.kind === "queue"
                  ? "Очередь сообщений"
                  : output?.kind || "Выход";
  const resource = output
    ? [output.database, output.schema, output.table, output.cache, output.broker, output.topic, output.queue, output.path]
        .filter(Boolean)
        .join(" · ")
    : "";
  return (
    <section className="node-details">
      <small>{type}</small>
      <h3>{name}</h3>
      <span className={`badge ${node.status}`}>{statusLabels[node.status] || node.status}</span>
      <div>
        <button
          className="outline node-stack-button"
          aria-expanded={stackOpen}
          onClick={() => setStackOpen((open) => !open)}
        >
          Стек
        </button>
        {stackOpen && (
          <dl className="node-stack">
            {Object.entries(technology || {}).map(([key, value]) => (
              <div key={key}>
                <dt>{stackLabels[key] || key}</dt>
                <dd>{value}</dd>
              </div>
            ))}
            {!Object.keys(technology || {}).length && <p>Сведения о стеке не найдены.</p>}
          </dl>
        )}
      </div>
      {node.description && <p>{node.description}</p>}
      {operation?.symbol && (
        <div><small>Квалифицированное имя</small><code>{operation.symbol}</code></div>
      )}
      {input?.endpoint && input.endpoint !== name && (
        <div><small>Адрес / расписание</small><code>{input.endpoint}</code></div>
      )}
      {!!resource && <div><small>Ресурс</small><code>{resource}</code></div>}
      {operation?.module && (
        <div><small>Модуль</small><span>{nodeName(internals, operation.module)}</span></div>
      )}
      <div>
        <small>Файл и строка</small>
        {!!node.evidence.length && (
          <ul>{node.evidence.map((ref) => <li key={ref}><code>{ref}</code></li>)}</ul>
        )}
        {!node.evidence.length && <p>Ссылка на исходник не найдена.</p>}
      </div>
    </section>
  );
}

export default function InternalsView({
  item,
  revision,
  project,
  close,
  busy,
  save,
  request,
  applied,
}: Props) {
  const [draft, setDraft] = useState(() => clone(item.internals!));
  const initialInput =
    item.internals!.inputs.find((input) =>
      item.internals!.edges.some(
        (edge) => edge.from === input.id && edge.type === "handles" && edge.status !== "unresolved",
      ),
    ) || item.internals!.inputs[0];
  const [inferred, setInferred] = useState(false);
  const [showTechnical, setShowTechnical] = useState(false);
  const [selectedFlow, setSelectedFlow] = useState("");
  const [hidden, setHidden] = useState<string[]>([]);
  const [excludedTypes, setExcludedTypes] = useState<string[]>([]);
  const [inputQuery, setInputQuery] = useState(
    initialInput?.name || initialInput?.endpoint || "",
  );
  const [start, setStart] = useState(initialInput?.id || "");
  const [access, setAccess] = useState<"all" | "read" | "write">("all");
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState("");
  const [waiting, setWaiting] = useState(false);
  const [proposals, setProposals] = useState<any>();
  const [selectedDomains, setSelectedDomains] = useState<number[]>([]);
  const [selectedOperations, setSelectedOperations] = useState<number[]>([]);
  const apiGraph = useMemo(() => {
    const value = interfaceModel(draft, start, "api", inferred, "all", showTechnical);
    value.nodes = value.nodes.filter((node) => !hidden.includes(node.id));
    value.edges = value.edges.filter(
      (edge) => !hidden.includes(edge.source) && !hidden.includes(edge.target),
    );
    return value;
  }, [draft, start, inferred, showTechnical, hidden]);
  const dataGraph = useMemo(() => {
    const value = interfaceModel(draft, start, "data", inferred, access, showTechnical);
    value.nodes = value.nodes.filter((node) => !hidden.includes(node.id));
    value.edges = value.edges.filter(
      (edge) => !hidden.includes(edge.source) && !hidden.includes(edge.target),
    );
    return value;
  }, [draft, start, inferred, access, showTechnical, hidden]);
  const availableGraph = useMemo(() => {
    const nodes = new Map(
      [...apiGraph.nodes, ...dataGraph.nodes].map((node) => [node.id, node]),
    );
    const edges = new Map(
      [...apiGraph.edges, ...dataGraph.edges].map((edge) => [
        JSON.stringify([edge.source, edge.target, edge.kind]),
        edge,
      ]),
    );
    return {
      nodes: [...nodes.values()],
      edges: [...edges.values()],
      warnings: [],
      revision: 0,
    } as Model;
  }, [apiGraph, dataGraph]);
  const connectionGraph = useMemo(() => {
    const inputKinds = new Map(draft.inputs.map((input) => [input.id, input.kind]));
    const typeOf = (node: Item) =>
      node.kind === "input" ? `input:${inputKinds.get(node.id)}` : node.kind;
    const nodes = availableGraph.nodes.filter((node) => !excludedTypes.includes(typeOf(node)));
    const ids = new Set(nodes.map((node) => node.id));
    return {
      ...availableGraph,
      nodes,
      edges: availableGraph.edges.filter((edge) => ids.has(edge.source) && ids.has(edge.target)),
    };
  }, [draft, availableGraph, excludedTypes]);
  const visibleInputs = draft.inputs.filter((input) =>
    `${input.name || ""} ${input.endpoint || ""} ${input.kind}`
      .toLowerCase()
      .includes(inputQuery.toLowerCase()),
  );
  const inputLegend = [...new Set(draft.inputs.map((input) => input.kind))];
  const nodeLegend = [
    ...new Map(
      availableGraph.nodes
        .filter((node) => node.kind !== "input")
        .map((node) => [node.kind, node]),
    ).values(),
  ];

  function toggleType(type: string) {
    setExcludedTypes((old) =>
      old.includes(type) ? old.filter((value) => value !== type) : [...old, type],
    );
  }

  function update(change: (value: Internals) => void) {
    const next = clone(draft);
    change(next);
    setDraft(next);
    setDirty(true);
  }
  async function persist() {
    setError("");
    try {
      await save?.(draft);
      setDirty(false);
    } catch (reason) {
      setError(String(reason));
    }
  }
  async function suggest() {
    if (!request) return;
    setWaiting(true);
    setError("");
    try {
      setProposals(
        await request("internals/suggest", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ project, service: item.id, revision }),
        }),
      );
      setSelectedDomains([]);
      setSelectedOperations([]);
    } catch (reason) {
      setError(String(reason));
    } finally {
      setWaiting(false);
    }
  }
  async function applyProposals() {
    if (!request || !proposals) return;
    setWaiting(true);
    setError("");
    try {
      const model = await request("internals/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          project,
          service: item.id,
          revision,
          token: proposals.token,
          domains: selectedDomains,
          operations: selectedOperations,
        }),
      });
      applied?.(model);
      setProposals(undefined);
    } catch (reason) {
      setError(String(reason));
    } finally {
      setWaiting(false);
    }
  }

  return (
    <div className="internals-view">
      <div className="line internal-heading">
        <button className="outline" onClick={close}>
          <ArrowLeft size={16} /> К общей карте
        </button>
        <div>
          <h1>{item.name}</h1>
          <small>Внутренняя карта · формат internals v{draft.internals_version}</small>
        </div>
        <div className="grow" />
        {request && (
          <button className="outline" disabled={waiting || busy} onClick={suggest}>
            <Sparkles size={16} /> Предложить с ИИ
          </button>
        )}
        {save && (
          <button className="primary" disabled={!dirty || busy} onClick={persist}>
            <Save size={16} /> Сохранить решения
          </button>
        )}
      </div>
      {!!draft.conflicts.length && (
        <div className="internal-conflicts">
          <strong>Требуют проверки</strong>
          {draft.conflicts.map((conflict, i) => (
            <div key={i}>{conflict.kind} · {conflict.target} · {conflict.reason}</div>
          ))}
        </div>
      )}
      {error && <p className="error">{error}</p>}
      {proposals && (
        <section className="ai-proposals">
          <h3>Предложения ИИ</h3>
          {proposals.domains.map((proposal: any, index: number) => (
            <label className="row" key={index}>
              <input
                type="checkbox"
                checked={selectedDomains.includes(index)}
                onChange={(event) =>
                  setSelectedDomains((old) =>
                    event.target.checked ? [...old, index] : old.filter((i) => i !== index),
                  )
                }
              />
              Модуль {nodeName(draft, proposal.module)} → домен {proposal.domain}
              <small>{proposal.evidence.join(", ")}</small>
            </label>
          ))}
          {proposals.operations.map((proposal: any, index: number) => (
            <label className="row" key={index}>
              <input
                type="checkbox"
                checked={selectedOperations.includes(index)}
                onChange={(event) =>
                  setSelectedOperations((old) =>
                    event.target.checked ? [...old, index] : old.filter((i) => i !== index),
                  )
                }
              />
              {nodeName(draft, proposal.id)} · {proposal.description}
              <small>{proposal.evidence.join(", ")}</small>
            </label>
          ))}
          {!proposals.domains.length && !proposals.operations.length && (
            <p>Нет предложений с проверяемыми ссылками.</p>
          )}
          <button
            className="primary"
            disabled={waiting || (!selectedDomains.length && !selectedOperations.length)}
            onClick={applyProposals}
          >
            Применить выбранные
          </button>
        </section>
      )}
      <label
        className="internal-inferred"
        title="Связи, найденные по совпадению имён или предложенные ИИ. Они не подтверждены однозначно исходным кодом."
      >
        <input
          type="checkbox"
          checked={inferred}
          onChange={(event) => setInferred(event.target.checked)}
        />
        Предположительные связи
      </label>
      <label
        className="internal-inferred"
        title="Показать технические операции из общих и служебных модулей. По умолчанию они сворачиваются без потери последующих связей."
      >
        <input
          type="checkbox"
          checked={showTechnical}
          onChange={(event) => setShowTechnical(event.target.checked)}
        />
        Служебные операции
      </label>

      <>
          <div className="line internal-controls">
            <input
              className="internal-search"
              aria-label="Вход и поиск"
              placeholder="Вход: API, Kafka, расписание…"
              autoComplete="off"
              list={`internals-inputs-${item.id}`}
              value={inputQuery}
              onFocus={(event) => event.target.select()}
              onChange={(event) => {
                const query = event.target.value;
                setInputQuery(query);
                const label = (input: (typeof draft.inputs)[number]) =>
                  input.name || input.endpoint || input.id;
                const match =
                  draft.inputs.find((input) => label(input) === query) ||
                  draft.inputs.find((input) =>
                    `${input.name || ""} ${input.endpoint || ""} ${input.kind}`
                      .toLowerCase()
                      .includes(query.toLowerCase()),
                  );
                if (match) {
                  setStart(match.id);
                  setSelectedFlow("");
                }
              }}
            />
            <datalist id={`internals-inputs-${item.id}`}>
              {visibleInputs.map((input) => (
                <option value={input.name || input.endpoint || input.id} key={input.id}>
                  {inputTypes[input.kind]?.label || input.kind}
                </option>
              ))}
            </datalist>
            <select
              aria-label="Доступ на общей схеме"
              value={access}
              onChange={(event) => setAccess(event.target.value as typeof access)}
            >
              <option value="all">Чтение и запись</option>
              <option value="read">Только чтение</option>
              <option value="write">Только запись</option>
            </select>
            <span>{connectionGraph.nodes.length} объектов · {connectionGraph.edges.length} связей</span>
            {!!(hidden.length || excludedTypes.length) && (
              <button
                className="outline"
                onClick={() => {
                  setHidden([]);
                  setExcludedTypes([]);
                }}
              >
                Показать все
              </button>
            )}
          </div>
          <p>Все связи выбранного входа на одном полотне: обработчики, ответы API, внешние вызовы и ресурсы данных.</p>
          {!!connectionGraph.edges.length && (
            <div className="internal-workspace">
              <div className="internal-board">
                <MapView
                  model={connectionGraph}
                  active={selectedFlow}
                  choose={setSelectedFlow}
                  selectedEdge=""
                  pickEdge={() => {}}
                  view={`internals-connections:${item.id}:${start}:${access}`}
                  toggleObject={(id) =>
                    setHidden((old) => (old.includes(id) ? old.filter((x) => x !== id) : [...old, id]))
                  }
                />
              </div>
              <aside className="internal-sidebar">
                <NodeDetails internals={draft} id={selectedFlow} technology={item.technology} />
                <section className="internal-legend">
                  <h3>Легенда и типы</h3>
                  <small>Снимите галочку, чтобы скрыть тип узлов и его связи.</small>
                  {inputLegend.map((kind) => {
                    const type = `input:${kind}`;
                    return (
                      <label key={kind}>
                        <input
                          type="checkbox"
                          checked={!excludedTypes.includes(type)}
                          onChange={() => toggleType(type)}
                        />
                        <i style={{ background: inputTypes[kind]?.color || "#087a69" }} />
                        <span>{inputTypes[kind]?.label || kind}</span>
                      </label>
                    );
                  })}
                  {nodeLegend.map((node) => (
                    <label key={node.kind}>
                      <input
                        type="checkbox"
                        checked={!excludedTypes.includes(node.kind)}
                        onChange={() => toggleType(node.kind)}
                      />
                      <i style={{ background: kinds[node.kind][2] }} />
                      <span>{kinds[node.kind][0]}</span>
                    </label>
                  ))}
                </section>
              </aside>
            </div>
          )}
          {!connectionGraph.edges.length && <p>Для выбранного входа связи не найдены.</p>}
          {save && (
            <details className="manual-connections">
            <summary>Переходы и ручные решения</summary>
            {draft.edges.map((edge, index) => (
              <div className="edge-editor" key={`${edgeKey(edge)}:${index}`}>
                <div>
                  <strong>{nodeName(draft, edge.from)} → {nodeName(draft, edge.to) || "не установлена"}</strong>
                  <small>{edge.type} · {edge.status} · {edge.evidence.join(", ")}</small>
                  {!!edge.candidates?.length && <small>Кандидаты: {edge.candidates.map((id) => nodeName(draft, id)).join(", ")}</small>}
                </div>
                <div className="line">
                    {edge.status === "unresolved" && !!edge.candidates?.length && (
                      <select
                        aria-label="Цель перехода"
                        value={edge.to}
                        onChange={(event) =>
                          update((value) => { value.edges[index].to = event.target.value; })
                        }
                      >
                        <option value="">Выберите цель</option>
                        {edge.candidates.map((candidate) => <option value={candidate} key={candidate}>{nodeName(draft, candidate)}</option>)}
                      </select>
                    )}
                    <button
                      className="outline"
                      disabled={!edge.to}
                      onClick={() =>
                        update((value) => {
                          const target = value.edges[index];
                          target.status = "manual";
                          target.candidates = undefined;
                          const key = edgeKey(target);
                          value.rules.push({
                            id: manualId("rule", key),
                            kind: "edge",
                            target: key,
                            action: "confirm",
                            evidence: target.evidence,
                          });
                        })
                      }
                    >
                      Подтвердить
                    </button>
                    <button
                      className="outline"
                      onClick={() =>
                        update((value) => {
                          const [target] = value.edges.splice(index, 1);
                          value.rules.push({
                            id: manualId("rule", edgeKey(target)),
                            kind: "edge",
                            target: edgeKey(target),
                            action: "reject",
                            reason: "Отклонено пользователем",
                            evidence: target.evidence,
                          });
                        })
                      }
                    >
                      Отклонить
                    </button>
                </div>
              </div>
            ))}
            </details>
          )}
      </>
    </div>
  );
}
