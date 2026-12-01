/* What-if types and the small helpers the What if tab keeps. The evaluation itself is Python's (python/redcap_display, in the worker): the reply
   crosses as plain data (`EvaluationReply`) and `evaluationResults` records what it carries about its result map. Pure: no Solid, no DOM. */

import type { Field, FormNode, ParsedODM } from './types';

export type Visibility = 'shown' | 'hidden' | 'unknown';
/** A plain value, or (for a checkbox field) the list of checked option codes. */
export type WhatIfValue = string | string[];

/** The key of the values bucket that applies in every event. */
export const ANY_EVENT = '';

export interface WhatIfContext {
  /** Values by event id. The key '' (ANY_EVENT) holds values that apply in every event; an event's own value wins over ''. */
  values: Readonly<Record<string, Readonly<Record<string, WhatIfValue>>>>;
  mode: 'survey' | 'form';
  /** Unique event name the record is viewed in, or null when not chosen. */
  event: string | null;
  /** The date `"today"` means in logic, as `YYYY-MM-DD`. Left out, the system clock's local date: set it when results must be reproducible. */
  today?: string;
  /**
   * Work out the value of a calculated field, or of a field with a top-level `@DEFAULT`, when none is set, instead of leaving it unknown.
   * For exploring a project. Off, a value is only what was set: exported data already holds the stored calculations and defaults, and
   * deriving them for cells that are missing would invent data.
   */
  derive?: boolean;
}

/** A value the evaluation needs but does not have: the variable, and the event it lives in (null when no event is chosen). */
export interface MissingInput { variable: string; event: string | null }

export interface VisibilityInfo {
  state: Visibility;
  /** Short human-readable reasons, e.g. 'branching logic false', '@HIDDEN-SURVEY', 'form hidden by form display logic'. */
  reasons: string[];
  /** Values needed to decide, deduplicated by variable and event, in order of first appearance. */
  missing: MissingInput[];
}

/** One variable upstream of a field: how many steps away it is (1 = named in the field's own logic or its form's display logic). */
export interface Controller { variable: string; depth: number }

/** What the event helpers read: the fields, the form nodes and the events. The catalogue has all three, so they need no edges. */

/** The reasons that make a hidden field read as blank in other logic (a hidden form, branching logic that is false). Action-tag hiding is not one: it keeps the value. */
const BLANKING_REASONS: ReadonlySet<string> = new Set(['branching logic false', 'form hidden by form display logic', 'form not used in this event']);

/** True when the field is hidden in a way that makes it read as blank, so a value set for it is not used by any other logic. */
export function valueIsIgnored(info: VisibilityInfo | undefined): boolean {
  return info !== undefined && info.state === 'hidden' && info.reasons.some((reason) => BLANKING_REASONS.has(reason));
}

/** Index of the `)` matching the `(` at `open`, skipping quoted strings; -1 when unbalanced. */
function matchingParenthesis(text: string, open: number): number {
  let depth = 0;
  let quote = '';
  for (let index = open; index < text.length; index++) {
    const character = text[index];
    if (quote) {
      if (character === '\\') index++;
      else if (character === quote) quote = '';
      continue;
    }
    if (character === '"' || character === "'") quote = character;
    else if (character === '(') depth++;
    else if (character === ')' && --depth === 0) return index;
  }
  return -1;
}

/**
 * Smart variables (`[user-role-label]`, `[record-dag-name]`, …) are set like fields, in the ANY_EVENT bucket (or an event's), under
 * their bracketed name. Brackets and hyphens keep the key apart from every REDCap variable name.
 */
export const smartKey = (name: string): string => '[' + name + ']';
export const isSmartKey = (variable: string): boolean => variable.startsWith('[');

const DEFAULT_TAG = /@DEFAULT(?![A-Za-z0-9_-])\s*=\s*(?:'([^']*)'|"([^"]*)"|(\S+))/gi;

/**
 * The text of a top-level `@DEFAULT=…` in an action-tag annotation, or undefined. A default inside an `@IF(…)` is not found: it
 * depends on a condition, and is not derived yet.
 */
export function topLevelDefault(annotation: string): string | undefined {
  const conditional: [number, number][] = [];
  const ifPattern = /@IF\s*\(/gi;
  let found: RegExpExecArray | null;
  while ((found = ifPattern.exec(annotation))) {
    const close = matchingParenthesis(annotation, found.index + found[0].length - 1);
    if (close >= 0) {
      conditional.push([found.index, close]);
      ifPattern.lastIndex = close + 1;
    }
  }
  for (const match of annotation.matchAll(DEFAULT_TAG)) {
    if (conditional.some(([from, to]) => match.index >= from && match.index <= to)) continue;
    return match[1] ?? match[2] ?? match[3];
  }
  return undefined;
}

/** The values each result map worked out for calculated and defaulted fields (empty unless `derive` was on), recorded from the reply that made it. */
const derivedValuesOf = new WeakMap<Map<string, VisibilityInfo>, ReadonlyMap<string, string>>();

/** The value a result worked out for a calculated or defaulted field in the event it was evaluated for, or undefined when it did not (set by hand, hidden, undecided, not derived). */
export function derivedValue(results: Map<string, VisibilityInfo> | null | undefined, variable: string): string | undefined {
  return results ? derivedValuesOf.get(results)?.get(variable) : undefined;
}

/** What the event helpers read: the fields, the form nodes and the events. The catalogue has all three. */
export interface EventModel {
  parsed: ParsedODM;
  byVar: ReadonlyMap<string, Field>;
  formNodes: ReadonlyMap<string, FormNode>;
}

/** One top-level `and`/`or` operand of a condition: the text and the joiner before it. */
export interface LogicPart { joiner: string; text: string }

/** One top-level operand of a condition and how it came out: true, false, or undefined when it cannot be decided yet. */
export interface ExplainedPart extends LogicPart { result: boolean | undefined }

/** An operand as the Python engine judged it (`result` null when undecided). */
export interface RememberedPart extends LogicPart { result: boolean | null }

/** The operands the Python engine judged for each condition, by condition text, per result map. */
const explainedPartsOf = new WeakMap<Map<string, VisibilityInfo>, ReadonlyMap<string, readonly RememberedPart[]>>();

/** Record how the evaluation judged each condition's operands, so the Logic column agrees with the State column. */
export function rememberExplainedParts(results: Map<string, VisibilityInfo>, parts: Record<string, readonly RememberedPart[]>): void {
  explainedPartsOf.set(results, new Map(Object.entries(parts)));
}

/** The reply to an evaluation, as plain data (it crosses the worker boundary as JSON): the results by variable and form node, the fields treated as blank, the values worked out, and how each condition's operands came out. */
export interface EvaluationReply {
  results: Record<string, VisibilityInfo>;
  blank: string[];
  derived: Record<string, string>;
  parts: Record<string, readonly RememberedPart[]>;
}

/** The result map of a reply, with what the reply carries about it recorded for `derivedValue` and `explainedParts`. */
export function evaluationResults(reply: EvaluationReply): Map<string, VisibilityInfo> {
  const results = new Map(Object.entries(reply.results));
  derivedValuesOf.set(results, new Map(Object.entries(reply.derived)));
  rememberExplainedParts(results, reply.parts);
  return results;
}

/** A condition's operands as the evaluation judged them; the whole text as one undecided operand when the reply holds nothing for it. */
export function explainedParts(results: Map<string, VisibilityInfo>, text: string): ExplainedPart[] {
  const remembered = explainedPartsOf.get(results)?.get(text);
  if (!remembered) return [{ joiner: '', text, result: undefined }];
  return remembered.map((part) => ({ joiner: part.joiner, text: part.text, result: part.result ?? undefined }));
}

/** False when an event is chosen and the form is not designated in it (unknown event ids are not held against the form). */
function formUsedInEvent(model: Pick<EventModel, 'parsed'>, formId: string, event: string | null): boolean {
  if (event === null) return true;
  const definition = (model.parsed.events || []).find((candidate) => candidate.id === event);
  return !definition || definition.forms.includes(formId);
}

/**
 * The events in which to judge a field or form node (`form:<id>`): the selected event when its form is used there (or no event
 * is selected), otherwise every event its form is used in, in project order. A dependent that lives only in other events
 * (`[baseline][x]` read at a later visit) says nothing useful in the selected event, where its form does not exist.
 */
export function eventsToEvaluate(model: EventModel, nodeId: string, selectedEvent: string | null): (string | null)[] {
  const formId = model.byVar.get(nodeId)?.form ?? model.formNodes.get(nodeId)?.form;
  if (selectedEvent === null || formId === undefined || formUsedInEvent(model, formId, selectedEvent)) return [selectedEvent];
  const events = (model.parsed.events || []).filter((event) => event.forms.includes(formId)).map((event) => event.id);
  return events.length ? events : [selectedEvent];
}

/** The events whose forms include the field's form, in project order (empty for a non-longitudinal project). */
export function eventsForField(model: EventModel, variable: string): string[] {
  const formId = model.byVar.get(variable)?.form;
  return (model.parsed.events || []).filter((event) => formId !== undefined && event.forms.includes(formId)).map((event) => event.id);
}

/** The event a field is edited in: `current` when its form is used there, else the first event its form is used in (null when none, e.g. not longitudinal). */
export function eventForField(model: EventModel, variable: string, current: string | null): string | null {
  const events = eventsForField(model, variable);
  return current !== null && events.includes(current) ? current : events[0] ?? null;
}
