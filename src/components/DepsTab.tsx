import { createMemo } from 'solid-js';
import type { EdgeRow } from '../lib/projectService';
import { catalogue, edgesReply, depQ, setDepQ, formLabel } from '../store';
import { DepsTabView, type DependencyRow } from './DepsTabView';

export default function DepsTab() {
  // A row is built once per edge id and project, so the displayed rows keep their identity (and their <tr>) while the filter changes.
  const rowCache = createMemo(() => { catalogue(); return new Map<number, DependencyRow>(); });
  const rowFor = (edge: EdgeRow): DependencyRow => {
    const cache = rowCache();
    let row = cache.get(edge.id);
    if (!row) {
      row = {
        from: edge.from,
        fromFormLabel: formLabel(edge.fromForm),
        to: edge.to,
        toFormLabel: formLabel(edge.toForm),
        type: edge.type,
        cross: edge.cross,
        expression: edge.expr,
      };
      cache.set(edge.id, row);
    }
    return row;
  };
  const rows = createMemo((): DependencyRow[] => (edgesReply()?.rows ?? []).map(rowFor));
  return <DepsTabView rows={rows()} totalCount={edgesReply()?.total ?? 0} query={depQ()} onQueryChange={setDepQ} />;
}
