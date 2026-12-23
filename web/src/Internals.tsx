import { useMemo, useState } from "react";
import { ArrowLeft, GitBranch, Network, Save, Sparkles } from "lucide-react";
import MapView from "./Map";
import {
  type InternalEdge,
  type Internals,
  type Item,
  type Link,
  type Model,
} from "./model";

type Tab = "modules" | "registry" | "scenarios" | "impact";
type TracePath = {
  nodes: string[];
  edges: string[];
  complete: boolean;
  cycle: boolean;
  cycle_to?: string;
  truncated: boolean;
  unresolved: string[];
};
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

const execution = new Set([
  "handles",
  "calls",
  "dispatches",
  "publishes",
  "reads",
  "writes",
  "returns",
]);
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

export function internalTrace(
  internals: Internals,
  start: string,
  direction: "in" | "out",
  depth: number,
  inferred: boolean,
  access: "all" | "read" | "write" = "all",
) {
  const outgoing = new Map<string, InternalEdge[]>();
  const incoming = new Map<string, InternalEdge[]>();
  const unresolved = new Map<string, InternalEdge[]>();
  const add = (map: Map<string, InternalEdge[]>, key: string, edge: InternalEdge) => {
    if (!map.has(key)) map.set(key, []);
    map.get(key)!.push(edge);
  };
  for (const edge of internals.edges) {
    if (!execution.has(edge.type)) continue;
    if (
      access !== "all" &&
      ["reads", "writes"].includes(edge.type) &&
      edge.type !== (access === "read" ? "reads" : "writes")
    )
      continue;
    if (edge.status === "unresolved") {
      add(unresolved, edge.from, edge);
      continue;
    }
    if (edge.status === "inferred" && !inferred) continue;
    add(outgoing, edge.from, edge);
    add(incoming, edge.to, edge);
  }
  const adjacency = direction === "out" ? outgoing : incoming;
  const outputIds = new Set(internals.outputs.map((item) => item.id));
  const inputIds = new Set(internals.inputs.map((item) => item.id));
  const paths: TracePath[] = [];
  let visits = 0;
  function walk(nodes: string[], edges: string[]) {
    if (paths.length >= 500 || visits >= 10000) return;
    visits++;
    const current = nodes[nodes.length - 1];
    const terminal = direction === "out" ? outputIds.has(current) : inputIds.has(current);
    const broken = direction === "out" ? unresolved.get(current) || [] : [];
    const next = adjacency.get(current) || [];
    if (!edges.length && !next.length && !broken.length) return;
    if (terminal || edges.length >= depth || !next.length || broken.length) {
      paths.push({
        nodes: [...nodes],
        edges: [...edges],
        complete: terminal && !broken.length,
        cycle: false,
        truncated: edges.length >= depth && !!next.length,
        unresolved: broken.map(edgeKey),
      });
      if (terminal) return;
    }
    for (const edge of next) {
      const other = direction === "out" ? edge.to : edge.from;
      if (nodes.includes(other)) {
        paths.push({
          nodes: [...nodes, other],
          edges: [...edges, edgeKey(edge)],
          complete: false,
          cycle: true,
          cycle_to: other,
          truncated: false,
          unresolved: [],
        });
      } else walk([...nodes, other], [...edges, edgeKey(edge)]);
      if (paths.length >= 500) break;
    }
  }
  walk([start], []);
  return { paths, limited: paths.length >= 500 || visits >= 10000 };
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

function moduleModel(internals: Internals, collapsed: boolean, inferred: boolean) {
  const operations = new Map(internals.operations.map((item) => [item.id, item]));
  const refs = new Map<string, string>();
  const nodes: Item[] = [];
  for (const module of internals.modules) {
    const id = collapsed && module.domain ? module.domain : module.id;
    refs.set(module.id, id);
    if (!nodes.some((item) => item.id === id))
      nodes.push({
        id,
        kind: collapsed && module.domain ? "internalDomain" : "module",
        name:
          collapsed && module.domain
            ? internals.domains.find((domain) => domain.id === module.domain)?.name || id
            : module.name,
        missing: module.missing,
      });
  }
  const edges: Link[] = [];
  const counts = new Map<string, number>();
  for (const edge of internals.edges) {
    if (edge.status === "unresolved" || (edge.status === "inferred" && !inferred)) continue;
    let source = edge.from;
    let target = edge.to;
    if (edge.type !== "depends_on") {
      const from = operations.get(source);
      const to = operations.get(target);
      if (!from?.module || !to?.module) continue;
      source = from.module;
      target = to.module;
    }
    source = refs.get(source) || source;
    target = refs.get(target) || target;
    if (source === target) continue;
    const key = `${source}\0${target}\0${edge.type}`;
    counts.set(key, (counts.get(key) || 0) + 1);
    if (counts.get(key)! > 1) continue;
    edges.push({
      source,
      target,
      kind: edge.type,
      label: edge.type,
    });
  }
  for (const edge of edges) {
    const key = `${edge.source}\0${edge.target}\0${edge.kind}`;
    edge.label = `${counts.get(key)} · ${edge.kind}`;
  }
  return { nodes, edges, warnings: [], revision: 0 } as Model;
}

function PathList({
  internals,
  paths,
}: {
  internals: Internals;
  paths: TracePath[];
}) {
  const edges = new Map(internals.edges.map((edge) => [edgeKey(edge), edge]));
  if (!paths.length) return <p>Пути с выбранными фильтрами не найдены.</p>;
  return (
    <div className="internal-paths">
      {paths.map((path, index) => (
        <article className="internal-path" key={index}>
          <div className="line">
            <strong>Ветвь {index + 1}</strong>
            {path.complete && <span className="badge code">завершена</span>}
            {path.cycle && <span className="badge unresolved">цикл → {nodeName(internals, path.cycle_to!)}</span>}
            {path.truncated && <span className="badge inferred">ограничение глубины</span>}
            {!path.complete && !path.cycle && !path.truncated && (
              <span className="badge unresolved">обрыв</span>
            )}
          </div>
          <ol>
            {path.nodes.map((id, i) => {
              const edge = edges.get(path.edges[i]);
              return (
                <li key={`${id}:${i}`}>
                  <span>{nodeName(internals, id)}</span>
                  <small title={id}>{id}</small>
                  {edge && (
                    <div className="evidence">
                      {edge.type} · {edge.status} · {edge.evidence.join(", ") || "без ссылки"}
                      {!!edge.candidates?.length && (
                        <> · кандидаты: {edge.candidates.map((candidate) => nodeName(internals, candidate)).join(", ")}</>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ol>
          {path.unresolved.map((key) => {
            const edge = edges.get(key);
            if (!edge) return null;
            return (
              <div className="internal-conflicts" key={key}>
                {edge.reason || "Цель не установлена"} · {edge.evidence.join(", ")}
                {!!edge.candidates?.length && (
                  <div>Кандидаты: {edge.candidates.map((id) => nodeName(internals, id)).join(", ")}</div>
                )}
              </div>
            );
          })}
        </article>
      ))}
    </div>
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
  const [tab, setTab] = useState<Tab>("modules");
  const [collapsed, setCollapsed] = useState(false);
  const [inferred, setInferred] = useState(false);
  const [selectedModule, setSelectedModule] = useState("");
  const [hidden, setHidden] = useState<string[]>([]);
  const [direction, setDirection] = useState("");
  const [kind, setKind] = useState("");
  const [technical, setTechnical] = useState("");
  const [confidence, setConfidence] = useState("");
  const [query, setQuery] = useState("");
  const [start, setStart] = useState(item.internals!.inputs[0]?.id || "");
  const [resource, setResource] = useState(item.internals!.outputs[0]?.id || "");
  const [depth, setDepth] = useState(8);
  const [access, setAccess] = useState<"all" | "read" | "write">("all");
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState("");
  const [waiting, setWaiting] = useState(false);
  const [newDomain, setNewDomain] = useState("");
  const [newPath, setNewPath] = useState("");
  const [proposals, setProposals] = useState<any>();
  const [selectedDomains, setSelectedDomains] = useState<number[]>([]);
  const [selectedOperations, setSelectedOperations] = useState<number[]>([]);
  const graph = useMemo(() => {
    const value = moduleModel(draft, collapsed, inferred);
    value.nodes = value.nodes.filter((node) => !hidden.includes(node.id));
    value.edges = value.edges.filter(
      (edge) => !hidden.includes(edge.source) && !hidden.includes(edge.target),
    );
    return value;
  }, [draft, collapsed, inferred, hidden]);
  const scenarios = start
    ? internalTrace(draft, start, "out", depth, inferred)
    : { paths: [], limited: false };
  const impact = resource
    ? internalTrace(draft, resource, "in", depth, inferred, access)
    : { paths: [], limited: false };
  const kinds = [...new Set([...draft.inputs, ...draft.outputs].map((entry) => entry.kind))];
  const registry = [...draft.inputs.map((entry) => ({ ...entry, side: "in" })), ...draft.outputs.map((entry) => ({ ...entry, side: "out" }))]
    .filter(
      (entry) =>
        (!direction || entry.side === direction) &&
        (!kind || entry.kind === kind) &&
        (!technical || (technical === "technical") === entry.technical) &&
        (!confidence || entry.status === confidence) &&
        `${entry.name || ""} ${entry.endpoint || ""} ${entry.id}`
          .toLowerCase()
          .includes(query.toLowerCase()),
    );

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
      <nav className="internal-tabs" aria-label="Внутренняя карта">
        {(
          [
            ["modules", "Модули и домены"],
            ["registry", "Входы и выходы"],
            ["scenarios", "Сценарии"],
            ["impact", "Анализ влияния"],
          ] as [Tab, string][]
        ).map(([value, label]) => (
          <button
            key={value}
            className={tab === value ? "selected" : ""}
            onClick={() => setTab(value)}
          >
            {label}
          </button>
        ))}
      </nav>
      <label className="internal-inferred">
        <input
          type="checkbox"
          checked={inferred}
          onChange={(event) => setInferred(event.target.checked)}
        />
        Показывать гипотезы
      </label>

      {tab === "modules" && (
        <>
          <div className="line internal-controls">
            <label>
              <input
                type="checkbox"
                checked={collapsed}
                onChange={(event) => setCollapsed(event.target.checked)}
              />
              Свернуть модули в домены
            </label>
            <span>{graph.nodes.length} объектов · {graph.edges.length} связей</span>
            {!!hidden.length && (
              <button className="outline" onClick={() => setHidden([])}>Показать все</button>
            )}
          </div>
          <div className="internal-board">
            <MapView
              model={graph}
              active={selectedModule}
              choose={setSelectedModule}
              selectedEdge=""
              pickEdge={() => {}}
              view={`internals:${item.id}:${collapsed}`}
              toggleObject={(id) =>
                setHidden((old) => (old.includes(id) ? old.filter((x) => x !== id) : [...old, id]))
              }
            />
          </div>
          {selectedModule && (
            <section>
              <h3>Операции · {nodeName(draft, selectedModule)}</h3>
              {draft.operations
                .filter((operation) => operation.module === selectedModule)
                .map((operation) => (
                  <div className="registry-row" key={operation.id}>
                    <strong>{operation.name}</strong>
                    <small>{operation.symbol} · {operation.evidence.join(", ")}</small>
                    {save && (
                      <select
                        aria-label={`Модуль операции ${operation.name}`}
                        value={operation.module || ""}
                        onChange={(event) =>
                          update((value) => {
                            const target = value.operations.find((entry) => entry.id === operation.id)!;
                            target.module = event.target.value || undefined;
                            target.status = "manual";
                          })
                        }
                      >
                        <option value="">Не назначен</option>
                        {draft.modules.map((module) => (
                          <option value={module.id} key={module.id}>{module.name}</option>
                        ))}
                      </select>
                    )}
                  </div>
                ))}
            </section>
          )}
          <section>
            <h3>Исходные переходы между операциями</h3>
            {draft.edges
              .filter((edge) => ["calls", "dispatches", "depends_on"].includes(edge.type))
              .map((edge) => (
                <details key={edgeKey(edge)}>
                  <summary>
                    {nodeName(draft, edge.from)} → {nodeName(draft, edge.to)} · {edge.type} · {edge.status}
                  </summary>
                  <div className="evidence">{edge.evidence.join(", ") || edge.reason}</div>
                </details>
              ))}
          </section>
          {save && (
            <section className="manual-modules">
              <h3>Ручные границы</h3>
              {draft.modules.map((module, moduleIndex) => (
                <div className="module-editor" key={module.id}>
                  <strong>{module.name}</strong>
                  <input
                    aria-label={`Пути модуля ${module.name}`}
                    value={module.paths.join(", ")}
                    onChange={(event) =>
                      update((value) => {
                        value.modules[moduleIndex].paths = event.target.value
                          .split(",")
                          .map((path) => path.trim())
                          .filter(Boolean);
                        value.modules[moduleIndex].status = "manual";
                      })
                    }
                  />
                  <select
                    aria-label={`Домен модуля ${module.name}`}
                    value={module.domain || ""}
                    onChange={(event) =>
                      update((value) => {
                        value.modules[moduleIndex].domain = event.target.value || undefined;
                        value.modules[moduleIndex].status = "manual";
                      })
                    }
                  >
                    <option value="">Без домена</option>
                    {draft.domains.map((domain) => (
                      <option value={domain.id} key={domain.id}>{domain.name}</option>
                    ))}
                  </select>
                </div>
              ))}
              <div className="line">
                <input
                  aria-label="Новый домен"
                  placeholder="Новый домен"
                  value={newDomain}
                  onChange={(event) => setNewDomain(event.target.value)}
                />
                <button
                  className="outline"
                  disabled={!newDomain.trim()}
                  onClick={() =>
                    update((value) => {
                      const name = newDomain.trim();
                      value.domains.push({ id: manualId("domain", name), name, status: "manual" });
                      setNewDomain("");
                    })
                  }
                >
                  Добавить домен
                </button>
              </div>
              <div className="line">
                <input
                  aria-label="Путь нового модуля"
                  placeholder="src/orders/"
                  value={newPath}
                  onChange={(event) => setNewPath(event.target.value)}
                />
                <button
                  className="outline"
                  disabled={!newPath.trim()}
                  onClick={() =>
                    update((value) => {
                      const path = newPath.trim();
                      const id = manualId("module", path);
                      if (value.modules.some((module) => module.id === id)) return;
                      value.modules.push({
                        id,
                        name: path,
                        paths: [path],
                        kind: "functional",
                        status: "manual",
                        evidence: [],
                      });
                      for (const operation of value.operations)
                        if (operation.evidence.some((ref) => ref.startsWith(path))) {
                          operation.module = id;
                          operation.status = "manual";
                        }
                      setNewPath("");
                    })
                  }
                >
                  Назначить модуль по пути
                </button>
              </div>
            </section>
          )}
        </>
      )}

      {tab === "registry" && (
        <>
          <div className="registry-filters">
            <select aria-label="Направление операции" value={direction} onChange={(event) => setDirection(event.target.value)}>
              <option value="">Все направления</option>
              <option value="in">Входы</option>
              <option value="out">Выходы</option>
            </select>
            <select aria-label="Тип операции" value={kind} onChange={(event) => setKind(event.target.value)}>
              <option value="">Все типы</option>
              {kinds.map((value) => <option key={value}>{value}</option>)}
            </select>
            <select aria-label="Служебные операции" value={technical} onChange={(event) => setTechnical(event.target.value)}>
              <option value="">Все операции</option>
              <option value="business">Бизнес</option>
              <option value="technical">Служебные</option>
            </select>
            <select aria-label="Достоверность" value={confidence} onChange={(event) => setConfidence(event.target.value)}>
              <option value="">Любая достоверность</option>
              <option value="code">code</option>
              <option value="manual">manual</option>
              <option value="inferred">inferred</option>
              <option value="unresolved">unresolved</option>
            </select>
            <input aria-label="Поиск по реестру" placeholder="Поиск" value={query} onChange={(event) => setQuery(event.target.value)} />
          </div>
          <div className="registry">
            {registry.map((entry) => (
              <div className="registry-row" key={entry.id}>
                <span className={`badge ${entry.status}`}>{entry.side === "in" ? "вход" : "выход"}</span>
                <strong>{entry.name || entry.endpoint || entry.id}</strong>
                <small>{entry.kind} · {entry.status}{entry.technical ? " · служебная" : ""}</small>
                <code>{entry.evidence.join(", ")}</code>
              </div>
            ))}
          </div>
          {draft.operations.some((operation) => !operation.module) && (
            <section>
              <h3>Непривязанные операции</h3>
              {draft.operations.filter((operation) => !operation.module).map((operation) => (
                <div className="registry-row" key={operation.id}>{operation.symbol} · {operation.evidence.join(", ")}</div>
              ))}
            </section>
          )}
          <section>
            <h3>Переходы и ручные решения</h3>
            {draft.edges.map((edge, index) => (
              <div className="edge-editor" key={`${edgeKey(edge)}:${index}`}>
                <div>
                  <strong>{nodeName(draft, edge.from)} → {nodeName(draft, edge.to) || "не установлена"}</strong>
                  <small>{edge.type} · {edge.status} · {edge.evidence.join(", ")}</small>
                  {!!edge.candidates?.length && <small>Кандидаты: {edge.candidates.map((id) => nodeName(draft, id)).join(", ")}</small>}
                </div>
                {save && (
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
                )}
              </div>
            ))}
          </section>
        </>
      )}

      {tab === "scenarios" && (
        <>
          <div className="line internal-controls">
            <GitBranch size={18} />
            <select aria-label="Вход сценария" value={start} onChange={(event) => setStart(event.target.value)}>
              {draft.inputs.map((input) => (
                <option value={input.id} key={input.id}>{input.name || input.endpoint || input.id}</option>
              ))}
            </select>
            <label>Глубина <input type="number" min={1} max={20} value={depth} onChange={(event) => setDepth(Number(event.target.value))} /></label>
          </div>
          <p>Ветви показывают возможные переходы. Порядок, обязательность и атомарность эффектов по ним не устанавливаются. Внешнее сообщение или задание начинает отдельный запуск.</p>
          <PathList internals={draft} paths={scenarios.paths} />
          {scenarios.limited && <p>Часть ветвей скрыта из-за ограничения обхода.</p>}
        </>
      )}

      {tab === "impact" && (
        <>
          <div className="line internal-controls">
            <Network size={18} />
            <select aria-label="Ресурс влияния" value={resource} onChange={(event) => setResource(event.target.value)}>
              {draft.outputs.map((output) => (
                <option value={output.id} key={output.id}>{output.name || output.endpoint || output.id}</option>
              ))}
            </select>
            <select aria-label="Операция с ресурсом" value={access} onChange={(event) => setAccess(event.target.value as typeof access)}>
              <option value="all">Чтение и запись</option>
              <option value="read">Только чтение</option>
              <option value="write">Только запись</option>
            </select>
            <label>Глубина <input type="number" min={1} max={20} value={depth} onChange={(event) => setDepth(Number(event.target.value))} /></label>
          </div>
          <PathList internals={draft} paths={impact.paths} />
          {impact.limited && <p>Часть ветвей скрыта из-за ограничения обхода.</p>}
        </>
      )}
    </div>
  );
}
