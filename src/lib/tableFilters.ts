/* The search and filter rules behind the Fields table (the Dependencies table is searched by Python, where the edges are). Pure: no Solid, no DOM, no store. */

import type { Field } from './types';

/** The lowercase text a field's query is matched against: variable, form id, type and label. */
export const fieldSearchText = (field: Field): string => [field.variable, field.form, field.type, field.label].join(' ').toLowerCase();

/** Whether a search text matches a query. The query is trimmed and lowercased here; an empty query matches everything. */
export function matchesQuery(searchText: string, query: string): boolean {
  const normalised = query.toLowerCase().trim();
  return !normalised || searchText.includes(normalised);
}
