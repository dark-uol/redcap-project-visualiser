/* What the detail panel shows about a form and a form-to-form link. The edges behind them are found by Python (`node`, `link` requests). Pure: no Solid, no DOM. */

import { formIsRepeating } from './graph';
import type { Edge, Form, ParsedODM } from './types';

/** The labels of the events a form repeats in, joined with commas ('' when none). */
export function repeatingEventLabels(parsed: ParsedODM, formId: string): string {
  const events = (parsed.repeatingInstruments || []).filter((instrument) => instrument.form === formId).map((instrument) => instrument.event);
  return [...new Set(events)].map((id) => ((parsed.events || []).find((event) => event.id === id) || { label: id }).label).join(', ');
}

/** ' · repeating', plus ' in <events>' when it repeats only in some, or '' for a form that does not repeat. */
export function repeatingNote(parsed: ParsedODM, form: Form): string {
  if (!formIsRepeating(parsed, form)) return '';
  const where = repeatingEventLabels(parsed, form.id);
  return ' · repeating' + (where ? ' in ' + where : '');
}

/** A form-level link: the fields that make it up. */
export interface FormLink {
  /** How many distinct source fields (in the `from` form) feed it. */
  sourceCount: number;
  /** The dependent fields in the `to` form, each with the edges that make it depend on the source form, in first-seen order. */
  dependents: { dependent: string; edges: Edge[] }[];
  /** How many edges make up the link. */
  dependencyCount: number;
}
