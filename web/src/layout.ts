import dagre from "dagre";

export type LayoutRequest = {
  nodes: { id: string; width: number; height: number }[];
  edges: [string, string][];
  vertical: boolean;
};

export type Placement = { x: number; y: number; width: number; height: number };

export function arrange({ nodes, edges, vertical }: LayoutRequest): Map<string, Placement> {
  // Disconnected services otherwise occupy a single very wide rank.
  if (!edges.length && nodes.length > 12) {
    const columns = Math.ceil(Math.sqrt(nodes.length));
    const dx = Math.max(...nodes.map((node) => node.width)) + 40;
    const dy = Math.max(...nodes.map((node) => node.height)) + 64;
    return new Map(nodes.map(({ id, width, height }, i) => [
      id, { width, height, x: (i % columns + 0.5) * dx, y: (Math.floor(i / columns) + 0.5) * dy },
    ]));
  }
  const graph = new dagre.graphlib.Graph()
    .setGraph({
      rankdir: vertical ? "TB" : "LR",
      nodesep: 40,
      ranksep: vertical ? 80 : 172,
      marginx: 20,
      marginy: 20,
    })
    .setDefaultEdgeLabel(() => ({}));
  for (const { id, width, height } of nodes) graph.setNode(id, { width, height });
  for (const [source, target] of edges) graph.setEdge(source, target);
  dagre.layout(graph);
  return new Map(nodes.map(({ id }) => [id, graph.node(id)]));
}
