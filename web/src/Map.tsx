import { Eye } from "lucide-react";
import { createContext, useContext, useEffect, useMemo, useState } from "react";
import {
  ReactFlow,
  Background,
  Controls,
  Handle,
  Position,
  MarkerType,
  useNodesState,
  ReactFlowProvider,
  useReactFlow,
  type Node,
  type NodeProps,
  type Edge,
  BaseEdge,
  EdgeLabelRenderer,
  type EdgeProps,
} from "@xyflow/react";
import { arrange, type LayoutRequest, type Placement } from "./layout";
import LayoutWorker from "./layout.worker?worker&inline";
import {
  schemaProgress,
  edgeKey,
  kinds,
  describe,
  type Model,
  type Item,
} from "./model";
import "@xyflow/react/dist/style.css";

const PickEdge = createContext<(id: string) => void>(() => {});
const Visibility = createContext<(uid: string) => void>(() => {});
type Box = Node<
  { item: Item; active: boolean; distance?: number; vertical: boolean },
  "box"
>;
function BoxView({ data }: NodeProps<Box>) {
  const toggle = useContext(Visibility);
  const { item: n, active, distance } = data;
  const [, Icon, defaultColor] = kinds[n.kind];
  const color = n.color || defaultColor;
  return (
    <div
      className={
        "box " + (active ? "active " : "") + (n.missing ? "missing" : "")
      }
      style={{ "--ink": color } as React.CSSProperties}
    >
      <Handle
        position={data.vertical ? Position.Top : Position.Left}
        type="target"
      />
      <button
        className="node-eye nodrag nopan"
        title={"Скрыть " + n.name}
        onClick={(e) => {
          e.stopPropagation();
          toggle(n.id);
        }}
      >
        <Eye size={15} />
      </button>
      <div className="boxtitle">
        <Icon size={20} />
        <div>
          <strong title={n.name}>{n.name}</strong>
          <small>
            {describe(n)}
            {n.differences?.length ? (
              <span className="schema-count"> · {schemaProgress(n)}</span>
            ) : null}
          </small>
        </div>
        {distance !== undefined && distance > 0 && <em>{distance}</em>}
      </div>
      {n.fields?.map((f) => (
        <div className="field" key={f.name}>
          <b>{f.keys.join(" ")}</b>
          <span>
            {f.name}
            {f.mandatory ? " *" : ""}
          </span>
          <code>{f.type}</code>
        </div>
      ))}
      <Handle
        position={data.vertical ? Position.Bottom : Position.Right}
        type="source"
      />
    </div>
  );
}
// Route feedback paths around the graph instead of through intervening nodes.
function Feedback({
  id,
  sourceX: x,
  sourceY: y,
  targetX: u,
  targetY: v,
  data,
  style,
  label,
  markerEnd,
}: EdgeProps) {
  const pick = useContext(PickEdge);
  const lane = Math.min(x, u, Number(data?.lane)) - 45;
  const path =
    "M " +
    x +
    " " +
    y +
    " V " +
    (y + 22) +
    " H " +
    lane +
    " V " +
    (v - 22) +
    " H " +
    u +
    " V " +
    v;
  return (
    <>
      <BaseEdge path={path} markerEnd={markerEnd} style={style} />
      <EdgeLabelRenderer>
        <button
          onClick={() => pick(id)}
          className="feedback nodrag nopan"
          style={{ left: lane, top: (y + v) / 2 }}
        >
          {label}
        </button>
      </EdgeLabelRenderer>
    </>
  );
}
function Related({
  id,
  sourceX: x,
  sourceY: y,
  targetX: u,
  targetY: v,
  data,
  style,
  label,
}: EdgeProps) {
  const pick = useContext(PickEdge);
  const lane = Number(data?.offset || 0);
  const mx = (x + u) / 2,
    my = (y + v) / 2 + lane;
  const path =
    x >= u
      ? "M " +
        x +
        " " +
        y +
        " C " +
        (x + 90) +
        " " +
        (y - 200 + lane) +
        " " +
        (u - 90) +
        " " +
        (v - 200 + lane) +
        " " +
        u +
        " " +
        v
      : "M " +
        x +
        " " +
        y +
        " C " +
        mx +
        " " +
        (y + (lane * 4) / 3) +
        " " +
        mx +
        " " +
        (v + (lane * 4) / 3) +
        " " +
        u +
        " " +
        v;
  return (
    <>
      <BaseEdge path={path} style={style} />
      <EdgeLabelRenderer>
        <button
          onClick={() => pick(id)}
          className="er-label nodrag nopan"
          style={{
            left: mx,
            top: x >= u ? my - 150 : my,
            color: style?.stroke,
          }}
        >
          {label}
        </button>
      </EdgeLabelRenderer>
    </>
  );
}
const edgeTypes = { feedback: Feedback, related: Related };
const nodeTypes = { box: BoxView };
type Props = {
  selectedEdge: string;
  pickEdge: (id: string) => void;
  model: Model;
  active: string;
  choose: (id: string) => void;
  view: string;
  dist?: Map<string, number>;
};
function Board({
  model,
  active,
  choose,
  view,
  dist,
  selectedEdge,
  pickEdge,
}: Props) {
  const { fitView } = useReactFlow();
  const [layout, setLayout] = useState(0);
  const storage = "docviewer:v1:" + view;
  const [nodes, setNodes, onNodesChange] = useNodesState<Box>([]);
  const [edges, setEdges] = useState<Edge[]>([]);
  // Detail chunks do not affect node geometry or labels.
  const key = useMemo(() => JSON.stringify([
    model.nodes.map(({ internals, markdown, ...node }) => node),
    model.edges,
  ]), [model]);
  useEffect(() => {
    const vertical = !view.startsWith("er:");
    const request: LayoutRequest = {
      vertical,
      nodes: model.nodes.map((n) => ({
        id: n.id,
        width: n.kind === "table" ? 318 : 208,
        height: 64 + (n.fields?.length || 0) * 31,
      })),
      edges: model.edges.map((e) => [e.source, e.target]),
    };
    const grouped = new Map<string, Edge>();
    const bundles = new Map<string, Edge[]>();
    for (const e of model.edges) {
      const pair = JSON.stringify([e.source, e.target]);
      const er = e.kind === "er";
      const logical = !!e.relationType;
      const id = edgeKey(e);
      const label = e.cardinality || e.label || e.kind;
      const old = grouped.get(id);
      if (old) {
        if (old.label !== label) old.label = "несколько";
        continue;
      }
      const event = ["consume", "publish", "event"].includes(e.kind);
      const color = logical
        ? "#7850ae"
        : event
          ? "#b28035"
          : e.kind === "er"
            ? "#308976"
            : "#8394a9";
      grouped.set(id, {
        id,
        source: e.source,
        target: e.target,
        ariaLabel: e.source + " → " + e.target + " · " + label,
        interactionWidth: 24,
        type: er ? "related" : "default",
        label: logical
          ? (e.relationType === "orm" ? "ORM" : "Логика") + " · " + label
          : label,
        markerEnd:
          e.kind === "er"
            ? undefined
            : { type: MarkerType.ArrowClosed, color, width: 17, height: 17 },
        style: {
          stroke: color,
          strokeWidth: 1.55,
          strokeDasharray: logical ? "7 4" : event ? "6 4" : undefined,
        },
        labelStyle: { fill: "#465569", fontSize: 12, fontWeight: 500 },
        labelBgStyle: { fill: "#f7f9fc" },
      });
      if (er) {
        if (!bundles.has(pair)) bundles.set(pair, []);
        bundles.get(pair)!.push(grouped.get(id)!);
      }
    }
    for (const group of bundles.values())
      group.forEach((e, i) => {
        e.data = { offset: (i - (group.length - 1) / 2) * 28 };
      });
    let timer: number | undefined;
    let worker: Worker | undefined;
    function applyLayout(placed: Map<string, Placement>) {
      if (vertical) {
        let lane = 10;
        for (const edge of grouped.values()) {
          if (placed.get(edge.source)!.y >= placed.get(edge.target)!.y) {
            edge.type = "feedback";
            edge.data = { lane };
            lane -= 32;
          }
        }
      }
      let positions: Record<string, { x: number; y: number }> = {};
      try {
        positions = JSON.parse(localStorage.getItem(storage) || "{}");
      } catch {}
      setNodes(
        model.nodes.map((item) => {
          const n = placed.get(item.id)!;
          return {
            id: item.id,
            type: "box",
            data: { item, active: false, vertical },
            position: positions[item.id] || {
              x: n.x - n.width / 2,
              y: n.y - n.height / 2,
            },
            style: { width: n.width },
          };
        }),
      );
      setEdges([...grouped.values()]);
      timer = window.setTimeout(() => fitView({ padding: 0.1, maxZoom: 1.15 }), 70);
    }
    if (request.nodes.length > 150 && typeof Worker !== "undefined") {
      setNodes([]);
      setEdges([]);
      try {
        worker = new LayoutWorker();
        worker.onmessage = ({ data }) => applyLayout(data);
        worker.onerror = (error) => {
          error.preventDefault();
          applyLayout(arrange(request));
        };
        worker.postMessage(request);
      } catch {
        applyLayout(arrange(request));
      }
    } else applyLayout(arrange(request));
    return () => {
      worker?.terminate();
      window.clearTimeout(timer);
    };
  }, [key, layout, storage]);
  const selected = edges.find((e) => e.id === selectedEdge);
  const highlighted = selected
    ? edges.map((e) =>
        e === selected
          ? {
              ...e,
              selected: true,
              markerEnd:
                typeof e.markerEnd === "object"
                  ? { ...e.markerEnd, color: "#195dba", width: 10, height: 10 }
                  : e.markerEnd,
              style: { ...e.style, stroke: "#195dba", strokeWidth: 3.2 },
              labelStyle: { ...e.labelStyle, fill: "#fff" },
              labelBgStyle: { fill: "#195dba" },
            }
          : e,
      )
    : edges;
  const inspect = Boolean(active || selectedEdge);
  useEffect(() => {
    const t = setTimeout(() => fitView({ padding: 0.14, maxZoom: 1.15 }), 100);
    return () => clearTimeout(t);
  }, [inspect, fitView]);
  const shown = useMemo(
    () =>
      nodes.map((n) => ({
        ...n,
        data: {
          ...n.data,
          active: selected
            ? n.id === selected.source || n.id === selected.target
            : n.id === active,
          distance: dist?.get(n.id),
        },
      })),
    [nodes, active, dist, selected],
  );
  return (
    <div className="board">
      <ReactFlow<Box>
        onlyRenderVisibleElements={shown.length > 150}
        nodes={shown}
        edges={highlighted}
        onEdgeClick={(_, e) => pickEdge(e.id)}
        onPaneClick={() => pickEdge("")}
        onEdgesChange={(changes) => {
          for (const change of changes)
            if (change.type === "select" && change.selected)
              pickEdge(change.id);
        }}
        onNodesChange={onNodesChange}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        nodesConnectable={false}
        minZoom={0.06}
        maxZoom={2.5}
        deleteKeyCode={null}
        onNodeClick={(_, n) => choose(n.id)}
        onNodeDragStop={(_, n) => {
          try {
            localStorage.setItem(
              storage,
              JSON.stringify({
                ...JSON.parse(localStorage.getItem(storage) || "{}"),
                [n.id]: n.position,
              }),
            );
          } catch {}
        }}
      >
        <Background gap={22} size={1.2} color="#c6d1de" />
        <Controls showInteractive={false} />
      </ReactFlow>
      <button
        className="layout"
        onClick={() => {
          try {
            localStorage.removeItem(storage);
          } catch {}
          setLayout(layout + 1);
        }}
      >
        Автораскладка
      </button>
      {!nodes.length && (
        <div className="empty">Нет объектов для отображения</div>
      )}
    </div>
  );
}
export default function MapView(
  props: Props & { toggleObject: (id: string) => void },
) {
  return (
    <ReactFlowProvider>
      <Visibility.Provider value={props.toggleObject}>
        <PickEdge.Provider value={props.pickEdge}>
          <Board {...props} />
        </PickEdge.Provider>
      </Visibility.Provider>
    </ReactFlowProvider>
  );
}
