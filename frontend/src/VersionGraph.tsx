import {useId} from 'react';
import type {GraphLink, GraphVersion} from './api';

export type VersionSnapshot = {
  versions: readonly GraphVersion[];
  links: readonly GraphLink[];
};

export function versionColumns({versions, links}: VersionSnapshot): string[][] | null {
  if (!Array.isArray(versions) || versions.length > 256 ||
      !Array.isArray(links) || links.length > 1024) return null;
  const children = new Map<string, Set<string>>();
  const incoming = new Map<string, number>();
  const depth = new Map<string, number>();
  const recordings = new Set<string>();
  for (const version of versions) {
    if (typeof version?.version_id !== 'string' || !version.version_id ||
        typeof version.recording_id !== 'string' || !version.recording_id ||
        children.has(version.version_id) || recordings.has(version.recording_id)) return null;
    children.set(version.version_id, new Set());
    incoming.set(version.version_id, 0);
    depth.set(version.version_id, 0);
    recordings.add(version.recording_id);
  }
  for (const link of links) {
    if (!link || link.state !== 'manual' || link.parent_id === link.child_id) return null;
    const siblings = children.get(link.parent_id);
    const degree = incoming.get(link.child_id);
    if (!siblings || degree === undefined || siblings.has(link.child_id)) return null;
    siblings.add(link.child_id);
    incoming.set(link.child_id, degree + 1);
  }

  const ids = [...children.keys()].sort();
  const queue = ids.filter(id => incoming.get(id) === 0);
  for (let index = 0; index < queue.length; index++) {
    const parent = queue[index];
    for (const child of children.get(parent)!) {
      depth.set(child, Math.max(depth.get(child)!, depth.get(parent)! + 1));
      const remaining = incoming.get(child)! - 1;
      incoming.set(child, remaining);
      if (remaining === 0) queue.push(child);
    }
  }
  if (queue.length !== versions.length) return null;

  const columns: string[][] = [];
  for (const id of ids) {
    (columns[depth.get(id)!] ??= []).push(id);
  }
  return columns;
}

const CARD_WIDTH = 176;
const CARD_HEIGHT = 82;
const ROW_GAP = 28;
const PADDING = 16;
const TRACK_SPACE = 5;
const GAP_PADDING = 20;

type Point = {x: number; y: number};
type Card = {column: number; index: number; x: number; y: number};
type NodeText = {number: number; title: string; filename: string};

function placeGraph(columns: string[][], links: readonly GraphLink[]) {
  const cards = new Map<string, Card>();
  const connections = new Map(columns.flat().map(id => [id, {in: 0, out: 0}]));
  const tracks = columns.map(() => 0);
  let overpasses = 0;
  let index = 1;
  columns.forEach((ids, column) => ids.forEach(id => {
    cards.set(id, {column, index: index++, x: 0, y: 0});
  }));

  // The card order also gives edges, ports and routing tracks a stable order.
  const edges = links.map(link => {
    const parent = cards.get(link.parent_id)!;
    const child = cards.get(link.child_id)!;
    return {link, parent, child};
  }).sort((a, b) => a.parent.index - b.parent.index || a.child.index - b.child.index)
    .map(({link, parent, child}) => {
      const startPort = ++connections.get(link.parent_id)!.out;
      const endPort = ++connections.get(link.child_id)!.in;
      const startTrack = tracks[parent.column]++;
      const overpass = child.column > parent.column + 1 ? overpasses++ : null;
      const endTrack = overpass === null ? startTrack : tracks[child.column - 1]++;
      return {link, parent, child, startPort, endPort, startTrack, endTrack, overpass};
    });

  const tallest = Math.max(1, ...columns.map(ids => ids.length));
  const top = PADDING + overpasses * TRACK_SPACE;
  let left = PADDING;
  columns.forEach((ids, column) => {
    const offset = (tallest - ids.length) * (CARD_HEIGHT + ROW_GAP) / 2;
    ids.forEach((id, row) => {
      const card = cards.get(id)!;
      card.x = left;
      card.y = top + offset + row * (CARD_HEIGHT + ROW_GAP);
    });
    left += CARD_WIDTH;
    if (column < columns.length - 1) {
      left += GAP_PADDING * 2 + tracks[column] * TRACK_SPACE;
    }
  });

  const port = (cardY: number, slot: number, total: number) =>
    cardY + 10 + slot * (CARD_HEIGHT - 20) / (total + 1);
  const routes = edges.map(edge => {
    const startX = edge.parent.x + CARD_WIDTH;
    const endX = edge.child.x;
    const startY = port(edge.parent.y, edge.startPort, connections.get(edge.link.parent_id)!.out);
    const endY = port(edge.child.y, edge.endPort, connections.get(edge.link.child_id)!.in);
    const startTrackX = startX + GAP_PADDING + edge.startTrack * TRACK_SPACE;
    const points = [{x: startX, y: startY}, {x: startTrackX, y: startY}];
    if (edge.overpass !== null) {
      const overpassY = PADDING + edge.overpass * TRACK_SPACE;
      const endTrackX = endX - GAP_PADDING - (tracks[edge.child.column - 1] - edge.endTrack) * TRACK_SPACE;
      points.push({x: startTrackX, y: overpassY}, {x: endTrackX, y: overpassY}, {x: endTrackX, y: endY});
    } else {
      points.push({x: startTrackX, y: endY});
    }
    points.push({x: endX, y: endY});
    return points;
  });
  return {cards, routes, width: left + PADDING, height: top + tallest * (CARD_HEIGHT + ROW_GAP) - ROW_GAP + PADDING};
}

function Connection({points}: {points: Point[]}) {
  const end = points[points.length - 1];
  return <div className="version-graph-connection">
    {points.slice(1).map((point, index) => {
      const from = points[index];
      return <span key={index} className="version-graph-line" style={{
        left: Math.min(from.x, point.x),
        top: Math.min(from.y, point.y),
        width: Math.max(2, Math.abs(from.x - point.x)),
        height: Math.max(2, Math.abs(from.y - point.y)),
      }} />;
    })}
    <span className="version-graph-arrow" style={{left: end.x - 7, top: end.y + 1}} />
  </div>;
}

export default function VersionGraph({columns, links, textFor}: {
  columns: string[][];
  links: readonly GraphLink[];
  textFor: (id: string) => NodeText;
}) {
  const heading = useId();
  const instructions = useId();
  const {cards, routes, width, height} = placeGraph(columns, links);
  return <div className="version-graph">
    <h4 id={heading}>Version graph</h4>
    <p id={instructions}>Arrows point from parent to child. Placement follows manual links. Scroll to explore, or read the nodes and links below.</p>
    <div className="version-graph-viewport" role="region" aria-labelledby={heading}
      aria-describedby={instructions} tabIndex={0}>
      <div className="version-graph-canvas" aria-hidden="true" style={{width, height}}>
        {routes.map((points, index) => <Connection key={index} points={points} />)}
        {[...cards].map(([id, card]) => {
          const {number, title, filename} = textFor(id);
          return <div key={id} className="version-graph-card" title={title + ' — ' + filename}
            style={{left: card.x, top: card.y, width: CARD_WIDTH, height: CARD_HEIGHT}}>
            <span className="version-graph-node-number">Node {number}</span>
            <strong>{title}</strong>
            <span>{filename}</span>
          </div>;
        })}
      </div>
    </div>
  </div>;
}
