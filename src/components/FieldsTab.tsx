import { createMemo } from 'solid-js';
import { need, catalogue, analysis, fieldQ, setFieldQ, selection, formLabel } from '../store';
import { fieldSearchText, matchesQuery } from '../lib/tableFilters';
import { FieldsTabView, type FieldRow } from './FieldsTabView';

function selectField(variable: string): void {
  selection.setSelected(variable);
  selection.setTab('graph');
}

export default function FieldsTab() {
  // The analysis columns (Depends on, Used by, Dependent chain) come from the lazy analysis; until it arrives they are null.
  const degreesPending = (): boolean => analysis().pending.degrees;
  // Rows and their search text depend only on the catalogue and the analysis, so the row objects keep their identity (and their <tr>) while the filter changes.
  const entries = createMemo(() => {
    const { degree, chainLength, pending } = analysis();
    return need(catalogue()).parsed.fields.map((f) => {
      const deg = degree.get(f.variable) ?? { in: 0, out: 0 };
      const row: FieldRow = {
        variable: f.variable, formLabel: formLabel(f.form), type: f.type, label: f.label,
        dependsOn: pending.degrees ? null : deg.in, usedBy: pending.degrees ? null : deg.out, chainLength: pending.degrees ? null : chainLength.get(f.variable) ?? 0,
      };
      return { row, searchText: fieldSearchText(f) };
    });
  });
  const rows = createMemo((): FieldRow[] => {
    const query = fieldQ();
    return entries().filter((entry) => matchesQuery(entry.searchText, query)).map((entry) => entry.row);
  });
  return <FieldsTabView rows={rows()} pending={degreesPending()} query={fieldQ()} onQueryChange={setFieldQ} onSelectField={selectField} />;
}
