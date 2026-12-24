import {
  Boxes,
  Database,
  Table2,
  Globe,
  Radio,
  Layers,
  ListOrdered,
  Braces,
  Component,
  SquareFunction,
  LogIn,
  LogOut,
} from "lucide-react";
export const kinds = {
  service: ["Сервисы", Boxes, "#2665bf"],
  db: ["Базы данных", Database, "#087a69"],
  table: ["Таблицы", Table2, "#087a69"],
  cache: ["Кеши", Layers, "#be5043"],
  topic: ["Топики", Radio, "#a56507"],
  queue: ["Очереди", ListOrdered, "#a56507"],
  external: ["Внешние API", Globe, "#7255b5"],
  domain: ["Домены", Braces, "#2665bf"],
  internalDomain: ["Внутренние домены", Braces, "#2665bf"],
  module: ["Модули", Component, "#2665bf"],
  operation: ["Операции", SquareFunction, "#7255b5"],
  input: ["Входы", LogIn, "#087a69"],
  output: ["Выходы", LogOut, "#be5043"],
} as const;
export type Kind = keyof typeof kinds;
export type InternalStatus = "code" | "manual" | "inferred" | "unresolved";
export type InternalDomain = {
  id: string;
  name: string;
  description?: string;
  status: InternalStatus;
};
export type InternalModule = {
  id: string;
  name: string;
  domain?: string;
  paths: string[];
  kind: "functional" | "technical" | "shared";
  status: InternalStatus;
  missing?: boolean;
  evidence: string[];
};
export type InternalInput = {
  id: string;
  kind: string;
  name?: string;
  endpoint?: string;
  symbol?: string;
  description?: string;
  technical: boolean;
  status: InternalStatus;
  evidence: string[];
};
export type InternalOperation = {
  id: string;
  module?: string;
  name: string;
  symbol: string;
  description?: string;
  layer?: string;
  kind: "business" | "technical";
  status: InternalStatus;
  missing?: boolean;
  evidence: string[];
};
export type InternalOutput = {
  id: string;
  kind: string;
  name?: string;
  endpoint?: string;
  resource?: string;
  database?: string;
  schema?: string;
  table?: string;
  cache?: string;
  broker?: string;
  topic?: string;
  queue?: string;
  event?: string;
  path?: string;
  access?: "read" | "write";
  description?: string;
  technical: boolean;
  status: InternalStatus;
  evidence: string[];
};
export type InternalEdge = {
  from: string;
  to: string;
  type: string;
  status: InternalStatus;
  evidence: string[];
  candidates?: string[];
  reason?: string;
};
export type InternalRule = {
  id: string;
  kind: "module" | "domain" | "edge";
  target: string;
  action: "assign" | "confirm" | "reject";
  module?: string;
  domain?: string;
  paths?: string[];
  reason?: string;
  evidence: string[];
};
export type Internals = {
  internals_version: 1;
  domains: InternalDomain[];
  modules: InternalModule[];
  inputs: InternalInput[];
  operations: InternalOperation[];
  outputs: InternalOutput[];
  edges: InternalEdge[];
  rules: InternalRule[];
  conflicts: { kind: string; target: string; reason: string; candidates: string[] }[];
};
export type Column = {
  name: string;
  keys: string[];
  type: string;
  mandatory: boolean;
};
export type Item = {
  analysis?: import("./Analysis").Report;
  internals?: Internals;
  aliases?: string[];
  id: string;
  kind: Kind;
  name: string;
  color?: string;
  domain?: string;
  owner?: string;
  description?: string;
  endpoints?: string[];
  schedules?: {
    name: string;
    schedule: string;
    zone: string;
    source: string;
  }[];
  missing?: boolean;
  repository?: string;
  technology?: Record<string, string | number>;
  engine?: string;
  broker?: string;
  db?: string;
  schema?: string;
  fields?: Column[];
  definitions?: {
    service: string;
    origin: "migration" | "orm" | "diagram";
    source: string;
    count: number;
  }[];
  differences?: {
    name: string;
    conflicting: boolean;
    stale?: boolean;
    decision?: { column: Omit<Column, "name"> | null; note: string };
    values: (Column & { definition: number })[];
  }[];
  markdown?: string;
  diagrams?: Record<string, string>;
};
export function schemaProgress(item: Item) {
  const diffs = item.differences || [];
  const done = diffs.filter((d) => d.decision?.column && !d.stale).length;
  return done
    ? "решено " + done + " из " + diffs.length
    : "расхождений " + diffs.length;
}
export type Link = {
  originalSource?: string;
  originalTarget?: string;
  source: string;
  target: string;
  kind: string;
  label: string;
  endpoint?: string;
  description?: string;
  key?: string;
  ttl?: number;
  cardinality?: string;
  relationType?: "orm" | "logical";
  owner?: boolean;
  schema?: string;
};
export type Model = {
  object_merges?: [string, string][];
  schema_version?: number;
  folders?: Record<string, string>;
  nodes: Item[];
  edges: Link[];
  warnings: string[];
  revision: number;
};
export type Direction = "in" | "out" | "both";
export const describe = (n: Item) =>
  n.missing
    ? "Нет описания"
    : n.domain ||
      n.engine ||
      n.broker ||
      n.schema ||
      (
        {
          cache: "Cache",
          external: "External API",
          service: "Service",
          domain: "Домен",
        } as Partial<Record<Kind, string>>
      )[n.kind] ||
      kinds[n.kind][0];
export const relation = (e: Link) =>
  [
    e.relationType === "orm"
      ? "Связь ORM"
      : e.relationType === "logical"
        ? "Логическая связь"
        : "",
    e.cardinality,
    e.label || e.kind,
    e.owner ? "владелец" : "",
    e.schema,
    e.endpoint,
    e.key,
    e.ttl != null ? "TTL " + e.ttl + " s" : "",
    e.description,
  ]
    .filter(Boolean)
    .join(" · ");
export const byId = (m: Model) => new Map(m.nodes.map((n) => [n.id, n]));
export function walk(
  m: Model,
  id: string,
  direction: Direction,
  depth: number,
) {
  const dist = new Map([[id, 0]]);
  const adj = new Map<string, string[]>();
  function add(a: string, b: string) {
    if (!adj.has(a)) adj.set(a, []);
    adj.get(a)!.push(b);
  }
  for (const e of m.edges) {
    if (e.kind === "er") continue;
    if (direction !== "in") add(e.source, e.target);
    if (direction !== "out") add(e.target, e.source);
  }
  for (const [a, d] of dist)
    if (d < depth)
      for (const b of adj.get(a) || []) if (!dist.has(b)) dist.set(b, d + 1);
  return dist;
}
export function domainView(m: Model) {
  const nodes = new Map<string, Item>(),
    refs = new Map<string, string>();
  for (const n of m.nodes) {
    const name = n.domain || "Без домена";
    const item: Item =
      n.kind === "service" ? { id: "domain:" + name, kind: "domain", name } : n;
    nodes.set(item.id, item);
    refs.set(n.id, item.id);
  }
  const edges = m.edges
    .map((e) => ({
      ...e,
      originalSource: e.source,
      originalTarget: e.target,
      source: refs.get(e.source)!,
      target: refs.get(e.target)!,
    }))
    .filter((e) => e.source !== e.target);
  return { ...m, nodes: [...nodes.values()], edges };
}

export function edgeKey(e: Link) {
  const pair = [e.source, e.target];
  return encodeURIComponent(
    JSON.stringify(
      e.kind === "er"
        ? [...pair, e.relationType, e.label, e.cardinality]
        : pair,
    ),
  );
}
