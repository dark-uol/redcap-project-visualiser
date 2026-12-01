/* What the main thread keeps of the dependency model: the dependency types, node lookups over the catalogue and the focus kinds.
   The model itself (edges, analysis, views) is built by Python (python/redcap_display) in the worker; see projectService.ts. */
import type { DepType, EventDef, Field, Form, FormNode, GhostNode, LogicNode, NodeInfo, ParsedODM, TypeMeta } from './types';

export const TYPES: Record<DepType, TypeMeta> = {
  // Colour is the only type cue. Picked with a Lab/CIEDE2000 search seeded from Okabe-Ito so the seven (and the
  // instance cross-arm red #dc2626) stay apart under normal vision and protan/deutan/tritan simulation; see test/palette.test.ts.
  branching: { label: 'Branching logic', color: '#0e6da2' },
  calc: { label: 'Calculation', color: '#ea7412' },
  piping: { label: 'Piping (labels/notes)', color: '#16957e' },
  embedding: { label: 'Field embedding ({field})', color: '#9e9663' },
  actiontag: { label: 'Action tags', color: '#c97aac' },
  formlogic: { label: 'Form display logic', color: '#2492ff' },
  logicsrc: { label: 'Other logic sources (alerts, queue…)', color: '#374151' },
};

/** The parts of a model (or of the catalogue) that name its nodes. */
export type NodeLookup = { byVar: ReadonlyMap<string, Field>; ghosts: ReadonlyMap<string, GhostNode>; formNodes: ReadonlyMap<string, FormNode>; logicNodes: ReadonlyMap<string, LogicNode> };

/** The node behind an id, if the model knows it. */
export function findNode(model: NodeLookup, v: string): NodeInfo | undefined {
  return model.byVar.get(v) || model.ghosts.get(v) || model.formNodes.get(v) || model.logicNodes.get(v);
}

/** The node behind an id that the caller knows is in the model. */
export function nodeInfo(model: NodeLookup, v: string): NodeInfo {
  return findNode(model, v) as NodeInfo;
}

export const isFormNode = (n: NodeInfo): n is FormNode => 'formNode' in n;
export const isLogicNode = (n: NodeInfo): n is LogicNode => 'logicNode' in n;
export const isGhost = (n: NodeInfo): n is GhostNode => 'ghost' in n;

/** Largest focus depth the UI allows; also used to measure how much a smaller depth hides. */
export const MAX_FOCUS_DEPTH = 50;

/** What a focus names: a field, a form, or an event. A field wins over a form, and a form over an event. */
export type FocusKind = 'field' | 'form' | 'event';
export function focusKind(model: { byVar: ReadonlyMap<string, Field>; formsById: ReadonlyMap<string, Form>; parsed: { events?: readonly Pick<EventDef, 'id'>[] } }, focus: string): FocusKind | null {
  if (!focus) return null;
  if (model.byVar.has(focus)) return 'field';
  if (model.formsById.has(focus)) return 'form';
  if ((model.parsed.events || []).some((event) => event.id === focus)) return 'event';
  return null;
}

/**
 * Is this form repeating in this event? Assumption (REDCap semantics not verified against an export):
 * if the form has any RepeatingInstrument entries, the (form, event) pair decides; else fall back to FormDef Repeating.
 */
export function isRepeatingInstance(parsed: ParsedODM, form: Form, eventId: string): boolean {
  const ris = (parsed.repeatingInstruments || []).filter((r) => r.form === form.id);
  return ris.length ? ris.some((r) => r.event === eventId) : form.repeating;
}

/** Form-level rule: repeating in at least one event ("any event" by design) = FormDef Repeating or any RepeatingInstrument names the form. */
export function formIsRepeating(parsed: ParsedODM, form: Form): boolean {
  return form.repeating || (parsed.repeatingInstruments || []).some((r) => r.form === form.id);
}
