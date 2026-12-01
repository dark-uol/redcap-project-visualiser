/* Dependency model, analysis (cycles, depth, hubs) and view building. */
import { extractEmbeds, extractRefs, extractSmart } from './parser';
import { groupFormIdOf, instanceFieldIdFor, instanceIdFor } from './selection';
import type {
  AnalysedModel, Analysis, DepType, Edge, EventDef, Field, FocusDir, Form, FormNode, GhostNode, LogicNode, Model, ModelBase,
  NeighborDir, NodeFilter, NodeInfo, ParsedODM, RefToken, TypeMeta, View, ViewEdge, ViewFilter, ViewGroup, ViewNode, ViewOptions,
} from './types';

export type { Model } from './types';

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

const LOGIC_TYPES = new Set<DepType>(['branching', 'calc', 'actiontag']); // used for cycle detection
/** Smart variables that depend on the current event / instance context rather than on another field. */
const CONTEXT_SMART = /^(event-name|event-label|event-number|arm-name|arm-number|current-instance|first-instance|last-instance|previous-instance|next-instance|previous-event-name|next-event-name|first-event-name|last-event-name)$/;
const UNKNOWN_FORM = '(unknown)';
const LOGIC_FORM = '(logic sources)';

/** Accumulator for an aggregated (form / event / instance) edge before its counts are finalised. */
interface EdgeAcc extends ViewEdge {
  deps: Set<string>;
  typeDeps: Partial<Record<DepType, Set<string>>>;
}

const newAcc = (from: string, to: string): EdgeAcc => ({
  from, to, types: [], count: 0, byType: {}, deps: new Set(), typeDeps: {},
});

/** Record one underlying dependency (`dep` = the dependent field) on an aggregated edge. */
function addDep(m: EdgeAcc, type: DepType, dep: string): void {
  m.deps.add(dep);
  (m.typeDeps[type] = m.typeDeps[type] || new Set()).add(dep);
  if (!m.types.includes(type)) m.types.push(type);
}

/** Finalise counts: count = distinct dependent fields, byType = per type. */
function finishAcc(m: EdgeAcc): void {
  m.count = m.deps.size;
  (Object.keys(m.typeDeps) as DepType[]).forEach((t) => { m.byType[t] = m.typeDeps[t]?.size ?? 0; });
}

/**
 * Attach the event prefix and smart variables of the reference at `toks[index]` to its edge. An event applies only to
 * the token it directly prefixes (`[evt][var]`), so only the token just before `index` is checked, and only if adjacent.
 */
function annotateRefEdge(edge: Edge | undefined, toks: RefToken[], index: number, eventIds: Set<string>, smart: string[]): void {
  if (!edge) return;
  const prev = toks[index - 1];
  const evs = prev && prev.adjNext && eventIds.has(prev.name) ? [prev.name] : [];
  if (evs.length) edge.events = [...new Set([...(edge.events || []), ...evs])];
  if (smart.length) edge.smart = [...new Set([...(edge.smart || []), ...smart])];
}

export function buildModelBase(parsed: ParsedODM): ModelBase {
  const byVar = new Map<string, Field>();
  parsed.fields.forEach((f) => byVar.set(f.variable, f));
  const ghosts = new Map<string, GhostNode>();
  const edges: Edge[] = [];
  const seen = new Set<string>();
  const edgeByKey = new Map<string, Edge>();
  const selfRefs: ModelBase['selfRefs'] = [];
  const eventIds = new Set((parsed.events || []).map((e) => e.id));
  const smartDeps: ModelBase['smartDeps'] = new Map();

  // <form>_complete status pseudo-fields are valid references but not ItemDefs
  parsed.forms.forEach((fm) => {
    const v = fm.id + '_complete';
    if (!byVar.has(v)) {
      byVar.set(v, {
        variable: v, oid: v, type: 'form_status', label: 'Form status of “' + fm.label + '”', section: '', note: '',
        branching: '', calc: '', annotation: '', required: false,
        choices: [{ code: '0', label: 'Incomplete' }, { code: '1', label: 'Unverified' }, { code: '2', label: 'Complete' }],
        form: fm.id, synthetic: true,
      });
    }
  });

  /**
   * Add a dependency `from` -> `to`. The end named by `checkSide` (default `from`, the referenced field for refs) is the
   * one that must be defined: if it is not, a ghost node is created for it and the edge is flagged `missing`.
   */
  function add(from: string, to: string, type: DepType, expr: string, cross: boolean, checkSide: 'from' | 'to' = 'from'): Edge | undefined {
    const undefinedEnd = checkSide === 'to' ? to : from;
    const missing = !byVar.has(undefinedEnd);
    if (missing && !ghosts.has(undefinedEnd)) {
      ghosts.set(undefinedEnd, { variable: undefinedEnd, type: 'missing', label: 'not defined in this project', form: UNKNOWN_FORM, ghost: true });
    }
    if (from === to) { selfRefs.push({ field: from, type, expr }); return undefined; }
    const key = from + '\u0000' + to + '\u0000' + type;
    if (seen.has(key)) return edgeByKey.get(key);
    seen.add(key);
    const edge: Edge = { from, to, type, expr, cross, missing };
    edgeByKey.set(key, edge);
    edges.push(edge);
    return edge;
  }

  parsed.fields.forEach((f) => {
    const visibleText = [f.label, f.note, f.section].filter(Boolean).join(' \n ');
    // {field} embeds: the host (this field) draws the embedded field's input, so the embedded field depends on the host.
    // Answer-choice labels are embed-scanned too (e.g. a radio option "Other: {specify}"), but not piped (see below).
    const embeddingText = [visibleText, ...f.choices.map((choice) => choice.label)].filter(Boolean).join(' \n ');
    extractEmbeds(embeddingText).forEach((token) => {
      add(f.variable, token.name, 'embedding', '{' + token.name + (token.mod ? ':' + token.mod : '') + '}', false, 'to');
    });
    const sources: [DepType, string][] = [
      ['branching', f.branching],
      ['calc', f.calc],
      ['piping', visibleText],
      ['actiontag', /@/.test(f.annotation || '') ? f.annotation : ''],
    ];
    sources.forEach(([type, text]) => {
      if (!text) return;
      const crossRef = /\]\s*\[/.test(text) && type !== 'piping';
      const smart = extractSmart(text);
      const contextSmart = smart.filter((name) => CONTEXT_SMART.test(name));
      if (contextSmart.length) {
        const list = smartDeps.get(f.variable) ?? [];
        list.push({ type, smart: contextSmart });
        smartDeps.set(f.variable, list);
      }
      const toks = extractRefs(text);
      toks.forEach((r, i) => {
        // [event][var]: an unknown name directly followed by another token is an event prefix
        if (r.adjNext && !byVar.has(r.name)) return;
        const e = add(r.name, f.variable, type, text.trim(), false);
        if (e && crossRef) e.cross = true;
        annotateRefEdge(e, toks, i, eventIds, smart);
      });
    });
  });

  const formNodes = new Map<string, FormNode>();
  (parsed.formLogic || []).forEach((rule) => {
    rule.forms.forEach((fid) => {
      const node = 'form:' + fid;
      const fm = parsed.forms.find((x) => x.id === fid);
      // one node per form, accumulating every display rule that applies to it
      let fn = formNodes.get(node);
      if (!fn) {
        fn = { variable: node, type: 'formnode', label: fm ? fm.label : fid, form: fid, formNode: true, logic: [], logicEvents: [] };
        formNodes.set(node, fn);
      }
      fn.logic.push(rule.logic);
      // REDCap unique event names this rule applies the form in (empty = all events)
      fn.logicEvents.push((rule.formEvents || []).filter((x) => x.form === fid).map((x) => x.event));
      const toks = extractRefs(rule.logic);
      const smart = extractSmart(rule.logic);
      toks.forEach((r, i) => {
        if (r.adjNext && !byVar.has(r.name)) return;
        const e = add(r.name, node, 'formlogic', rule.logic.trim(), false);
        annotateRefEdge(e, toks, i, eventIds, smart);
        if (e) { // the rule applies only to the listed events' instances of this form (none listed = every event)
          const evs = (rule.formEvents || []).filter((x) => x.form === fid).map((x) => x.event);
          if (!evs.length) e.tgtAllEvents = true;
          else if (!e.tgtAllEvents) e.tgtEvents = [...new Set([...(e.tgtEvents || []), ...evs])];
        }
      });
    });
  });

  // logic outside fields (alerts, survey queue, ...): one node each, fed by the existing fields it references
  const logicNodes = new Map<string, LogicNode>();
  (parsed.logicSources || []).forEach((src) => {
    const node = 'logic:' + src.id;
    const toks = extractRefs(src.logic);
    if (!toks.some((r) => byVar.has(r.name))) return;
    const smart = extractSmart(src.logic);
    logicNodes.set(node, { variable: node, type: 'logicnode', label: src.label, form: LOGIC_FORM, logicNode: true, kind: src.kind, logic: src.logic });
    toks.forEach((r, i) => {
      // event prefixes are unknown names, so they are skipped here as in the field loop
      if (r.adjNext && !byVar.has(r.name)) return;
      if (!byVar.has(r.name)) return; // logic sources feed only from known fields, never ghosts
      annotateRefEdge(add(r.name, node, 'logicsrc', src.logic.trim(), false), toks, i, eventIds, smart);
    });
  });

  const formsById = new Map<string, Form>(parsed.forms.map((x) => [x.id, x]));
  const base: ModelBase = { parsed, byVar, ghosts, formNodes, logicNodes, edges, selfRefs, formsById, smartDeps };
  return base;
}

/** The model together with its analysis, computed at once. The app computes the analysis lazily (`analyse`) instead. */
export function buildModel(parsed: ParsedODM): AnalysedModel {
  const base = buildModelBase(parsed);
  return { ...base, analysis: analyse(base) };
}

/** The parts of a model (or of the catalogue) that name its nodes. */
export type NodeLookup = Pick<ModelBase, 'byVar' | 'ghosts' | 'formNodes' | 'logicNodes'>;

/** The node behind an id, if the model knows it. */
export function findNode(model: NodeLookup, v: string): NodeInfo | undefined {
  return model.byVar.get(v) || model.ghosts.get(v) || model.formNodes.get(v) || model.logicNodes.get(v);
}

/** The node behind an id that the caller knows is in the model. */
export function nodeInfo(model: NodeLookup, v: string): NodeInfo {
  return findNode(model, v) as NodeInfo;
}

export function analyse(model: ModelBase): Analysis {
  const vars = [...model.byVar.keys()];
  const realVars = model.parsed.fields.map((f) => f.variable);
  const out = new Map<string, Edge[]>(), inn = new Map<string, Edge[]>();
  [...vars, ...model.ghosts.keys(), ...model.formNodes.keys(), ...model.logicNodes.keys()].forEach((v) => {
    out.set(v, []);
    inn.set(v, []);
  });
  model.edges.forEach((e) => { out.get(e.from)?.push(e); inn.get(e.to)?.push(e); });

  // Tarjan SCC on logic edges (recursive; REDCap projects are small)
  const adj = new Map<string, string[]>();
  out.forEach((es, v) => adj.set(v, es.filter((e) => LOGIC_TYPES.has(e.type)).map((e) => e.to)));
  let idx = 0;
  const index = new Map<string, number>(), low = new Map<string, number>(), on = new Set<string>();
  const stack: string[] = [], sccs: string[][] = [];
  function strong(v: string): void {
    index.set(v, idx); low.set(v, idx); idx++; stack.push(v); on.add(v);
    for (const w of adj.get(v) ?? []) {
      if (!index.has(w)) { strong(w); low.set(v, Math.min(low.get(v)!, low.get(w)!)); }
      else if (on.has(w)) low.set(v, Math.min(low.get(v)!, index.get(w)!));
    }
    if (low.get(v) === index.get(v)) {
      const comp: string[] = [];
      let w: string | undefined;
      do { w = stack.pop(); if (w === undefined) break; on.delete(w); comp.push(w); } while (w !== v);
      sccs.push(comp);
    }
  }
  adj.forEach((_, v) => { if (!index.has(v)) strong(v); });
  const cycles = sccs.filter((c) => c.length > 1).map((c) => c.reverse());
  const compOf = new Map<string, number>();
  sccs.forEach((c, i) => c.forEach((v) => compOf.set(v, i)));

  // longest dependency chain (over logic edges, condensed)
  const memo = new Map<number, number>();
  const nextComponent = new Map<number, number>();
  function depth(c: number): number {
    if (memo.has(c)) return memo.get(c) as number;
    memo.set(c, 0);
    let best = 0;
    sccs[c].forEach((v) => (adj.get(v) ?? []).forEach((w) => {
      const cw = compOf.get(w);
      if (cw !== undefined && cw !== c && 1 + depth(cw) > best) {
        best = 1 + depth(cw);
        nextComponent.set(c, cw);
      }
    }));
    memo.set(c, best);
    return best;
  }
  let maxChain = 0;
  let chainStart = -1;
  sccs.forEach((_, c) => { if (depth(c) > maxChain) { maxChain = depth(c); chainStart = c; } });
  // longest chain of logic dependants starting at each field (fields in a circular group share one value)
  const chainLength = new Map<string, number>();
  compOf.forEach((c, v) => chainLength.set(v, memo.get(c) ?? 0));
  // each step is one field, or the members of a circular group that the chain passes through
  const longestChain: string[][] = [];
  for (let c: number | undefined = chainStart; c !== undefined && c >= 0; c = nextComponent.get(c)) {
    longestChain.push(sccs[c].length > 1 ? [...sccs[c]].reverse() : sccs[c]);
  }

  const degree = new Map<string, { in: number; out: number }>();
  vars.forEach((v) => degree.set(v, {
    in: (inn.get(v) ?? []).filter((e) => e.type !== 'logicsrc').length,
    out: (out.get(v) ?? []).filter((e) => e.type !== 'logicsrc').length,
  }));
  const isolated = realVars.filter((v) => !inn.get(v)?.length && !out.get(v)?.length);
  const hubs = vars
    .map((v): [string, number] => [v, degree.get(v)?.out ?? 0])
    .filter((x) => x[1] > 0)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 10);
  const heavy = vars
    .map((v): [string, number] => [v, degree.get(v)?.in ?? 0])
    .filter((x) => x[1] > 0)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 10);
  const missing = model.edges.filter((e) => e.missing);
  const crossForm = model.edges.filter((e) =>
    !e.missing && e.type !== 'logicsrc' && nodeInfo(model, e.from).form !== nodeInfo(model, e.to).form);
  // forward references: a field depending on a field in a later position of the instrument order
  const order = new Map(vars.map((v, i) => [v, i] as [string, number]));
  const forward = model.edges.filter((e) => {
    if (e.missing || e.type !== 'branching' || model.byVar.get(e.from)?.synthetic) return false;
    const a = order.get(e.from), b = order.get(e.to);
    return a !== undefined && b !== undefined && a > b;
  });
  return { degree, isolated, hubs, heavy, cycles, maxChain, longestChain, chainLength, missing, crossForm, forward, out, inn };
}

/** Model edges that pass the type / missing / cross-event / instance-logic filters. */
function baseEdges(model: Model, o: NodeFilter): Edge[] {
  let edges = model.edges.filter((e) => o.types.has(e.type) && (o.showMissing || !e.missing) && (e.type !== 'logicsrc' || o.level === 'field'));
  if (o.crossOnly) edges = edges.filter((e) => e.events && e.events.length);
  if (o.instOnly) edges = edges.filter((e) => (e.smart || []).some((x) => /-instance$/.test(x)));
  return edges;
}

/** Build the view (nodes/edges/groups) that the exporters and renderers consume. */
export function buildView(model: Model, o: ViewOptions): View {
  let edges = baseEdges(model, o);
  const formOf = (v: string): string => nodeInfo(model, v).form;
  if (o.level === 'event') {
    // "show chain" keeps the event graph: only the links between the fields of the chain are drawn
    if (focusKind(model, o.focus) === 'event') return eventFocusView(model, edges, o, formOf);
    const starts = focusStarts(model, edges, o.focus);
    if (focusKind(model, o.focus) === null) return eventView(model, edges, o, formOf);
    const reach = focusReach(edges, starts, o.focusDir, o.focusDepth);
    const fullReach = focusReach(edges, starts, o.focusDir, MAX_FOCUS_DEPTH);
    const view = eventView(model, edges.filter((e) => reach.has(e.from) && reach.has(e.to)), o, formOf);
    return fullReach.size > reach.size ? { ...view, focusHidden: fullReach.size - reach.size } : view;
  }
  const instMode = !!o.instances && o.level === 'form' && (model.parsed.events || []).length > 0;
  const ex = !instMode && o.explore && o.explore.level === o.level && !o.explore.inst ? o.explore.set : null; // interactively expanded node set
  const exI = instMode && o.explore && o.explore.level === 'form' && o.explore.inst ? o.explore.set : null; // same, as instance node ids
  const pair = !ex && o.level === 'field' ? o.pair : null; // edges of one form -> form link (from form-level click)
  if (ex) edges = edges.filter((e) => ex.has(o.level === 'form' ? formOf(e.from) : e.from) && ex.has(o.level === 'form' ? formOf(e.to) : e.to));
  else if (pair) edges = edges.filter((e) => formOf(e.from) === pair.from && formOf(e.to) === pair.to);
  else if (!exI && o.forms && o.forms.size) {
    // a logic node has no form: it stays visible (with its edges) when a field it references is in a selected form
    const forms = o.forms;
    const vis = (v: string): boolean => (model.logicNodes.has(v) ? false : forms.has(formOf(v)));
    edges = edges.filter((e) => (model.logicNodes.has(e.to) ? vis(e.from) : model.logicNodes.has(e.from) ? vis(e.to) : vis(e.from) && vis(e.to)));
  }

  // focus: at field level the chain's fields are the nodes; at form level only the links between the chain's fields are kept
  let focusSet: Set<string> | null = null;
  let focusHidden = 0;
  const starts = ex ? [] : focusStarts(model, edges, o.focus);
  if (!ex && focusKind(model, o.focus) !== null) { // a form or event with no links has an empty chain: nothing is shown
    const fs = focusReach(edges, starts, o.focusDir, o.focusDepth);
    if (o.level === 'field') focusSet = fs;
    const fullReach = focusReach(edges, starts, o.focusDir, MAX_FOCUS_DEPTH);
    if (fullReach.size > fs.size) focusHidden = fullReach.size - fs.size;
    edges = edges.filter((e) => fs.has(e.from) && fs.has(e.to));
  }
  const withFocusHidden = (view: View): View => (focusHidden ? { ...view, focusHidden } : view);

  if (instMode) return withFocusHidden(instancesView(model, edges, o, formOf, exI));
  if (o.level === 'form') return withFocusHidden(formView(model, edges, o));

  const merged = new Map<string, EdgeAcc>();
  edges.forEach((e) => {
    const k = e.from + '\u0000' + e.to;
    if (!merged.has(k)) merged.set(k, { ...newAcc(e.from, e.to), count: 1 });
    const m = merged.get(k) as EdgeAcc;
    if (!m.types.includes(e.type)) m.types.push(e.type);
  });
  const vedges = [...merged.values()];
  const used = new Set<string>();
  vedges.forEach((e) => { used.add(e.from); used.add(e.to); });
  let names = model.parsed.fields.map((f) => f.variable).filter((v) => ex || pair || !o.forms || !o.forms.size || o.forms.has(formOf(v)));
  if (ex) names = names.filter((v) => ex.has(v));
  else if (focusSet) names = names.filter((v) => (focusSet as Set<string>).has(v));
  else if (o.hideIsolated || pair) names = names.filter((v) => used.has(v) || (!pair && smartTokensFor(model, v, o.types).length > 0));
  used.forEach((v) => {
    if ((o.showMissing && model.ghosts.has(v)) || model.formNodes.has(v) || model.logicNodes.has(v) || model.byVar.get(v)?.synthetic) {
      if (!names.includes(v)) names.push(v);
    }
  });
  const nodes: ViewNode[] = names.map((v) => {
    const f = nodeInfo(model, v);
    if (isFormNode(f)) return { id: v, label: 'Form: ' + f.label, sub: 'display logic', form: f.form, kind: 'form', focus: false };
    if (isLogicNode(f)) return { id: v, label: f.label, sub: f.kind, form: f.form, kind: 'logic', focus: false };
    const fld = f as Field | GhostNode;
    const smart = smartTokensFor(model, v, o.types);
    return {
      id: v,
      label: v,
      sub: withSmart(('label' in fld ? fld.label : '') || '', smart),
      form: fld.form,
      kind: isGhost(fld) ? 'missing' : fld.synthetic ? 'status' : fld.type === 'calc' ? 'calc' : 'field',
      focus: v === o.focus,
      ...(smart.length ? { smart } : {}),
    };
  });
  const groups: ViewGroup[] = [];
  if (o.group && (o.groupBy === 'event' || o.groupBy === 'arm') && (model.parsed.events || []).length) {
    // a field sits in the first (selected) event / arm whose schedule includes its form
    const evs = model.parsed.events.filter((e) => !o.eventSet || o.eventSet.has(e.id));
    const keyOf = (form: string): { id: string; label: string } | null => {
      const e = evs.find((x) => x.forms.includes(form));
      if (!e) return null;
      return o.groupBy === 'arm'
        ? { id: 'arm:' + e.arm, label: 'Arm ' + e.arm + (e.armName ? ': ' + e.armName : '') }
        : { id: 'event:' + e.id, label: e.label };
    };
    const m = new Map<string, ViewGroup>();
    nodes.forEach((n) => {
      const k = keyOf(n.form) || { id: 'event:(none)', label: '(not in an event)' };
      if (!m.has(k.id)) m.set(k.id, { id: k.id, label: k.label, nodes: [], noSelect: true });
      (m.get(k.id) as ViewGroup).nodes.push(n.id);
    });
    groups.push(...m.values());
  } else if (o.group) {
    const m = new Map<string, string[]>();
    nodes.forEach((n) => { if (!m.has(n.form)) m.set(n.form, []); (m.get(n.form) as string[]).push(n.id); });
    m.forEach((ids, form) => {
      const fm = model.formsById.get(form);
      groups.push({ id: form, label: fm ? fm.label : form, nodes: ids });
    });
  }
  return { level: 'field', nodes, edges: vedges, groups, ...(focusHidden ? { focusHidden } : {}) };
}

/** The context smart variables a field's logic uses, restricted to the enabled dependency types (first-seen order, no duplicates). */
function smartTokensFor(model: ModelBase, field: string, types: Set<DepType>): string[] {
  const out: string[] = [];
  (model.smartDeps.get(field) ?? []).forEach((dep) => {
    if (types.has(dep.type)) dep.smart.forEach((name) => { if (!out.includes(name)) out.push(name); });
  });
  return out;
}

/** Node detail text with the smart variables appended, e.g. `Label · [event-name]`. */
function withSmart(sub: string, smart: string[]): string {
  if (!smart.length) return sub;
  const tokens = '[' + smart.join(', ') + ']';
  return sub ? sub + ' · ' + tokens : tokens;
}

export const isFormNode = (n: NodeInfo): n is FormNode => 'formNode' in n;
export const isLogicNode = (n: NodeInfo): n is LogicNode => 'logicNode' in n;
export const isGhost = (n: NodeInfo): n is GhostNode => 'ghost' in n;

/**
 * Event-level view focused on one event. Fields cannot say which way an event's links run (a form is collected in many events),
 * so the chain is walked over event-to-event links: up = the events this one reads from, down = the events that read from it.
 */
function eventFocusView(model: Model, edges: Edge[], o: ViewFilter, formOf: (v: string) => string): View {
  const events = (model.parsed.events || []).filter((event) => !o.eventSet || o.eventSet.has(event.id));
  const links: { from: string; to: string }[] = [];
  const linksOf = (e: Edge): { from: string; to: string }[] => {
    if (!e.events || !e.events.length) return [];
    const hostIds = events.filter((event) => event.forms.includes(formOf(e.to))).map((event) => event.id);
    return e.events.flatMap((source) => hostIds.filter((host) => host !== source).map((host) => ({ from: source, to: host })));
  };
  edges.forEach((e) => links.push(...linksOf(e)));
  const reach = focusReach(links, o.focus, o.focusDir, o.focusDepth);
  const fullReach = focusReach(links, o.focus, o.focusDir, MAX_FOCUS_DEPTH);
  const expandedEvents = o.expandedEvents ?? new Set<string>();
  const keep = (e: Edge): boolean => {
    const own = linksOf(e);
    if (own.length) return own.some((link) => reach.has(link.from) && reach.has(link.to));
    // a plain reference is drawn only inside an expanded event that collects both forms
    return [...expandedEvents].some((eventId) => reach.has(eventId)
      && !!events.find((event) => event.id === eventId && event.forms.includes(formOf(e.from)) && event.forms.includes(formOf(e.to))));
  };
  const view = eventView(model, edges.filter(keep), o, formOf, (source, target) => reach.has(source) && reach.has(target));
  return fullReach.size > reach.size ? { ...view, focusHidden: fullReach.size - reach.size } : view;
}

/**
 * Event-level view: only explicit cross-event references ([event][var]) produce edges.
 * Edge = source event (the prefix) -> every event that collects the form of the field holding the logic.
 * References without a prefix stay inside one event and are not drawn (as same-form links are not at form level).
 */
function eventView(model: Model, edges: Edge[], o: ViewFilter, formOf: (v: string) => string, keepLink?: (source: string, target: string) => boolean): View {
  const events = model.parsed.events || [];
  const { hostsOf, idOf } = instanceCtx(model, o, formOf);
  const shown = (e: EventDef): boolean => !o.eventSet || o.eventSet.has(e.id);
  const hosts = (form: string): EventDef[] => hostsOf.get(form) || [];
  const expandedEvents = o.expandedEvents && o.expandedEvents.size ? o.expandedEvents : null;
  const expandedForms = o.expanded && o.expanded.size ? o.expanded : null;
  const merged = new Map<string, EdgeAcc>();
  const usedEvents = new Set<string>();
  const usedForms = new Map<string, Set<string>>(); // expanded event id -> form node ids an edge ends on
  const usedFields = new Map<string, Set<string>>(); // expanded form node id -> variables an edge ends on
  const addTo = (map: Map<string, Set<string>>, key: string, value: string): void => {
    if (!map.has(key)) map.set(key, new Set());
    (map.get(key) as Set<string>).add(value);
  };
  /** Where an edge touches `event`: the event node, or, when it is expanded, its form node or that form's field. */
  const endpoint = (event: EventDef, form: string, variable: string): { id: string; field: boolean } | null => {
    if (!expandedEvents || !expandedEvents.has(event.id)) return { id: event.id, field: false };
    // an event that does not collect the form reads blank in REDCap: nothing to draw inside the box
    if (!event.forms.includes(form)) return null;
    const formNodeId = idOf(form, event);
    addTo(usedForms, event.id, formNodeId);
    if (!expandedForms || !expandedForms.has(formNodeId)) return { id: formNodeId, field: false };
    addTo(usedFields, formNodeId, variable);
    return { id: instanceFieldIdFor(variable, formNodeId), field: true };
  };
  const draw = (e: Edge, source: EventDef, target: EventDef): void => {
    const from = endpoint(source, formOf(e.from), e.from), to = endpoint(target, formOf(e.to), e.to);
    if (!from || !to || from.id === to.id) return;
    const k = from.id + '\u0000' + to.id;
    if (!merged.has(k)) {
      const m = newAcc(from.id, to.id);
      m.fieldLevel = from.field && to.field;
      merged.set(k, m);
    }
    addDep(merged.get(k) as EdgeAcc, e.type, e.to);
  };
  const formsAllowed = (e: Edge): boolean => !o.forms || !o.forms.size || (o.forms.has(formOf(e.from)) && o.forms.has(formOf(e.to)));
  edges.forEach((e) => {
    if (!e.events || !e.events.length || !formsAllowed(e)) return;
    const targets = hosts(formOf(e.to));
    e.events.forEach((sourceId) => {
      const source = events.find((x) => x.id === sourceId && shown(x));
      if (!source) return;
      targets.forEach((target) => {
        // a collapsed event has no link to itself; an expanded one can link its own forms and fields (`[own_event][field]`)
        if (keepLink && !keepLink(source.id, target.id)) return;
        const withinEvent = target.id === source.id;
        if (withinEvent && !(expandedEvents && expandedEvents.has(source.id))) return;
        usedEvents.add(source.id);
        usedEvents.add(target.id);
        draw(e, source, target);
      });
    });
  });
  // plain references ([field], no event) read the same event, so they are only drawn inside an expanded event that collects both forms
  if (expandedEvents) {
    edges.forEach((e) => {
      if ((e.events && e.events.length) || !formsAllowed(e)) return;
      const sourceForm = formOf(e.from), targetForm = formOf(e.to);
      expandedEvents.forEach((eventId) => {
        const event = events.find((x) => x.id === eventId && shown(x));
        if (!event || !event.forms.includes(sourceForm) || !event.forms.includes(targetForm)) return;
        if (e.tgtEvents && !e.tgtAllEvents && !e.tgtEvents.includes(event.id)) return; // form display logic: only the rule's events
        usedEvents.add(event.id);
        draw(e, event, event);
      });
    });
  }
  const vedges = [...merged.values()];
  vedges.forEach(finishAcc);
  const eventNodes: ViewNode[] = events
    .filter((e) => shown(e) && (!o.hideIsolatedNodes || usedEvents.has(e.id)))
    .map((e) => ({
      id: e.id,
      label: e.label + (e.arm ? ' (arm ' + e.arm + ')' : ''),
      sub: e.forms.length + ' forms' + (e.repeating ? ' · repeating' : ''),
      form: e.id,
      kind: 'form',
    }));
  if (!expandedEvents || !eventNodes.some((n) => expandedEvents.has(n.id))) {
    return { level: 'event', nodes: eventNodes, edges: vedges, groups: [] };
  }

  const nodes: ViewNode[] = [], groups: ViewGroup[] = [], expandedNodes: ViewNode[] = [];
  eventNodes.forEach((eventNode) => {
    const event = events.find((x) => x.id === eventNode.id);
    if (!event || !expandedEvents.has(event.id)) { nodes.push(eventNode); return; }
    // with "hide nodes with no dependencies" off, an expanded event lists every form it collects, linked or not
    const forms = event.forms
      .filter((formId) => model.formsById.has(formId) && (!o.forms || !o.forms.size || o.forms.has(formId)))
      .filter((formId) => !o.hideIsolatedNodes || (usedForms.get(event.id) || new Set()).has(idOf(formId, event)));
    if (!forms.length) { nodes.push(eventNode); return; }
    const formIds: string[] = [], fieldClusters: ViewGroup[] = [];
    forms.forEach((formId) => {
      const form = model.formsById.get(formId) as Form, id = idOf(formId, event);
      const formNode: ViewNode = {
        id, label: form.label + (isRepeatingInstance(model.parsed, form, event.id) ? ' ↻' : ''),
        sub: form.fields.length + ' fields', form: formId, event: event.id, kind: 'form',
      };
      const linked = usedFields.get(id) || new Set<string>();
      // a form shown here may have no cross-event link at all; zooming into it then lists every field rather than nothing
      const variables = o.hideIsolated && linked.size
        ? [...form.fields.filter((v) => linked.has(v)), ...[...linked].filter((v) => !form.fields.includes(v))]
        : [...form.fields, ...[...linked].filter((v) => !form.fields.includes(v))];
      if (!expandedForms || !expandedForms.has(id) || !variables.length) { nodes.push(formNode); formIds.push(id); return; }
      const fieldIds = variables.map((v) => {
        const info = nodeInfo(model, v), fieldId = instanceFieldIdFor(v, id);
        nodes.push(isFormNode(info)
          ? { id: fieldId, label: 'Form: ' + info.label, sub: 'display logic', form: formId, event: event.id, field: v, kind: 'form' }
          : { id: fieldId, label: v, sub: ('label' in info ? info.label : '') || '', form: formId, event: event.id, field: v, kind: (info as Field).synthetic ? 'status' : (info as Field).type === 'calc' ? 'calc' : 'field', focus: v === o.focus });
        return fieldId;
      });
      expandedNodes.push(formNode);
      fieldClusters.push({ id, label: formNode.label, nodes: fieldIds, parent: event.id });
    });
    groups.push({ id: event.id, label: eventNode.label, nodes: formIds }, ...fieldClusters);
  });
  return { level: 'event', mixed: true, nodes, edges: vedges, groups, ...(expandedNodes.length ? { expandedNodes } : {}) };
}

/** An instance of a form: a node id plus the event it is collected in (null when not in a shown event). */
interface Inst {
  id: string;
  ev: EventDef | null;
}

interface InstPair {
  s: Inst;
  t: Inst;
  cross?: boolean;
  mismatch?: boolean;
}

/**
 * Instance context shared by the Instances view and its neighbours: which shown events host each form, and
 * `pairs(e)` = the (source instance, target instance) pairs one model edge draws. Edges follow the event
 * qualifier ([event][var]) when present, otherwise stay within the same event.
 */
function instanceCtx(model: Model, o: Pick<ViewFilter, 'eventSet'>, formOf: (v: string) => string) {
  const allEvents = model.parsed.events || [];
  const events = allEvents.filter((e) => !o.eventSet || o.eventSet.has(e.id));
  const hostsOf = new Map<string, EventDef[]>(); // form -> shown events collecting it
  events.forEach((ev) => ev.forms.forEach((f) => {
    if (!hostsOf.has(f)) hostsOf.set(f, []);
    const list = hostsOf.get(f) as EventDef[];
    if (!list.includes(ev)) list.push(ev);
  }));
  const idOf = (form: string, ev: EventDef): string => ((hostsOf.get(form) || []).length >= 2 ? instanceIdFor(form, ev.id) : form);
  const insts = (form: string): Inst[] => (hostsOf.get(form) || []).map((ev) => ({ id: idOf(form, ev), ev }));
  const pairs = (e: Edge): InstPair[] => {
    const fa = formOf(e.from), fb = formOf(e.to), res: InstPair[] = [];
    const qualified = !!(e.events && e.events.length);
    let tgts = insts(fb);
    const srcsAll = insts(fa);
    if (e.tgtEvents && !e.tgtAllEvents) { // form display logic: only the instances in the rule's events
      const tev = e.tgtEvents;
      const ft = tgts.filter((t) => t.ev !== null && tev.includes(t.ev.id));
      if (!ft.length) return res; // those events are hidden (or the form is in none of them): nothing to draw
      tgts = ft;
    }
    if (qualified) {
      // only the named event's instance of the source form; a hidden event or one not collecting the form draws nothing
      let srcs: Inst[] = [];
      (e.events as string[]).forEach((evId) => srcs.push(...srcsAll.filter((i) => i.ev?.id === evId)));
      srcs = srcs.filter((s, i) => srcs.findIndex((x) => x.id === s.id) === i);
      if (!srcs.length) {
        if (srcsAll.length) return res;
        srcs = [{ id: fa, ev: null }]; // source form is in no shown event: keep its plain node
      }
      const ts: Inst[] = tgts.length ? tgts : [{ id: fb, ev: null }];
      srcs.forEach((s) => ts.forEach((t) => res.push({ s, t, cross: true })));
    } else {
      const shared = srcsAll.filter((s) => tgts.some((t) => t.ev === s.ev));
      if (shared.length) shared.forEach((s) => res.push({ s, t: tgts.find((t) => t.ev === s.ev) as Inst }));
      else {
        const ss: Inst[] = srcsAll.length ? srcsAll : [{ id: fa, ev: null }];
        const ts: Inst[] = tgts.length ? tgts : [{ id: fb, ev: null }];
        ss.forEach((s) => ts.forEach((t) => res.push({ s, t, mismatch: true })));
      }
    }
    return res;
  };
  return { events, hostsOf, idOf, pairs };
}

/**
 * Form-level "Instances" view: a form collected in several shown events becomes one node per (form, event).
 * `ex` (explore set of instance ids) restricts the nodes; o.expanded instances open into their linked fields.
 */
function instancesView(model: Model, edges: Edge[], o: ViewOptions, formOf: (v: string) => string, ex: Set<string> | null): View {
  const { hostsOf, idOf, pairs } = instanceCtx(model, o, formOf);
  const xp = o.expanded && o.expanded.size ? o.expanded : null;
  const fid = (v: string, inst: string): string => instanceFieldIdFor(v, inst);
  const relRe = /^(previous|next)-/;
  const merged = new Map<string, EdgeAcc>(), imerged = new Map<string, EdgeAcc>();
  const usedF = new Map<string, Set<string>>(); // expanded instance id -> variables
  const link = (map: Map<string, EdgeAcc>, e: Edge, a: string, b: string, src: Inst, tgt: Inst, p: InstPair, fieldLevel: boolean) => {
    const k = a + '\u0000' + b;
    if (!map.has(k)) map.set(k, newAcc(a, b));
    const m = map.get(k) as EdgeAcc;
    if (fieldLevel) m.fieldLevel = true;
    addDep(m, e.type, e.to);
    if (p.cross) m.cross = true;
    if (p.mismatch) m.mismatch = true;
    if ((e.smart || []).some((x) => relRe.test(x))) m.relative = true;
    if (src.ev && tgt.ev && src.ev.arm !== tgt.ev.arm) m.crossArm = true;
  };
  const markUsed = (inst: string, v: string) => {
    if (!usedF.has(inst)) usedF.set(inst, new Set());
    (usedF.get(inst) as Set<string>).add(v);
  };
  edges.forEach((e) => {
    const fa = formOf(e.from), fb = formOf(e.to);
    if (!ex && o.forms && o.forms.size && !(o.forms.has(fa) && o.forms.has(fb))) return;
    pairs(e).forEach((p) => {
      const s = p.s, t = p.t;
      if (ex && !(ex.has(s.id) && ex.has(t.id))) return;
      if (s.id === t.id) { // inside one instance: only drawn between fields of an expanded instance
        if (!(xp && xp.has(s.id))) return;
      }
      const sx = !!xp && xp.has(s.id), tx = !!xp && xp.has(t.id);
      const a = sx ? fid(e.from, s.id) : s.id, b = tx ? fid(e.to, t.id) : t.id;
      if (a === b) return;
      if (sx) markUsed(s.id, e.from);
      if (tx) markUsed(t.id, e.to);
      link(merged, e, a, b, s, t, p, sx && tx);
      if (s.id !== t.id) link(imerged, e, s.id, t.id, s, t, p, false);
    });
  });
  const vedges = [...merged.values()];
  vedges.forEach(finishAcc);
  const iedges = [...imerged.values()];
  iedges.forEach(finishAcc);
  const used = new Set<string>();
  iedges.forEach((e) => { used.add(e.from); used.add(e.to); });
  usedF.forEach((_, id) => used.add(id));

  const nodes: ViewNode[] = [];
  const evOfNode = new Map<string, EventDef | null>();
  model.parsed.forms.forEach((f) => {
    if (!ex && o.forms && o.forms.size && !o.forms.has(f.id)) return;
    const hs = hostsOf.get(f.id) || [];
    const list: (EventDef | null)[] = hs.length ? hs : [null];
    list.forEach((ev) => {
      const id = ev ? idOf(f.id, ev) : f.id;
      if (ex ? !ex.has(id) : (o.hideIsolatedNodes && !used.has(id))) return;
      const sub = ev
        ? ev.label + (ev.repeating ? ' ↻' : '') + (o.groupBy === 'arm' && ev.arm ? ' (arm ' + ev.arm + ')' : '')
        : f.fields.length + ' fields';
      const repeating = ev ? isRepeatingInstance(model.parsed, f, ev.id) : f.repeating;
      nodes.push({ id, label: f.label + (repeating ? ' ↻' : ''), sub, form: f.id, event: ev ? ev.id : null, kind: 'form' });
      evOfNode.set(id, ev);
    });
  });
  if (used.has(UNKNOWN_FORM) || (ex && ex.has(UNKNOWN_FORM))) {
    const names = [...new Set(edges.filter((e) => formOf(e.from) === UNKNOWN_FORM).map((e) => e.from))];
    const extra = names.slice(0, 6).map((n) => '[' + n + ']');
    if (names.length > 6) extra.push('+' + (names.length - 6) + ' more');
    nodes.push({ id: UNKNOWN_FORM, label: 'Undefined fields', sub: '', extra, form: UNKNOWN_FORM, event: null, kind: 'missing' });
  }
  const gm = new Map<string, ViewGroup>();
  nodes.forEach((n) => {
    const ev = evOfNode.get(n.id);
    let k: { id: string; label: string };
    if (!ev) k = { id: 'event:(none)', label: '(not in an event)' };
    else if (o.groupBy === 'arm') k = { id: 'arm:' + ev.arm, label: 'Arm ' + ev.arm + (ev.armName ? ': ' + ev.armName : '') };
    else k = { id: 'event:' + ev.id, label: ev.label };
    if (!gm.has(k.id)) gm.set(k.id, { id: k.id, label: k.label, nodes: [], noSelect: true });
    (gm.get(k.id) as ViewGroup).nodes.push(n.id);
    n.band = k.id;
  });
  const groups: ViewGroup[] = o.groupBy === 'none' ? [] : [...gm.values()];
  let outNodes = nodes;
  const expandedNodes: ViewNode[] = [];
  if (xp) {
    outNodes = [];
    const clusters: ViewGroup[] = [];
    nodes.forEach((n) => {
      const used0 = usedF.get(n.id) || new Set<string>();
      const fm = model.formsById.get(n.form);
      const order = fm ? fm.fields : [];
      // with "hide fields with no dependencies" off, an expanded instance lists every field, linked or not
      const vs = o.hideIsolated
        ? [...order.filter((v) => used0.has(v)), ...[...used0].filter((v) => !order.includes(v))]
        : [...order, ...[...used0].filter((v) => !order.includes(v))];
      if (!xp.has(n.id) || !vs.length) { outNodes.push(n); return; }
      const ids: string[] = [];
      vs.forEach((v) => {
        const f = nodeInfo(model, v), id = fid(v, n.id);
        ids.push(id);
        outNodes.push(isFormNode(f)
          ? { id, label: 'Form: ' + f.label, sub: 'display logic', form: n.form, event: n.event, field: v, kind: 'form' }
          : { id, label: v, sub: ('label' in f ? f.label : '') || '', form: n.form, event: n.event, field: v, kind: (f as Field).synthetic ? 'status' : (f as Field).type === 'calc' ? 'calc' : 'field', focus: v === o.focus });
      });
      expandedNodes.push(n);
      const band = groups.find((g) => g.id === n.band);
      if (band) band.nodes = band.nodes.filter((x) => x !== n.id);
      clusters.push({ id: n.id, label: n.label + (n.event ? ' @ ' + n.sub : ''), nodes: ids, parent: band ? band.id : undefined });
    });
    groups.push(...clusters);
  }
  nodes.forEach((n) => { delete n.band; });
  const view: View = { level: 'form', instances: true, nodes: outNodes, edges: vedges, groups, instEdges: iedges };
  if (expandedNodes.length) { view.mixed = true; view.expandedNodes = expandedNodes; }
  return view;
}

function formView(model: Model, edges: Edge[], o: ViewFilter): View {
  const merged = new Map<string, EdgeAcc>();
  edges.forEach((e) => {
    const a = nodeInfo(model, e.from).form, b = nodeInfo(model, e.to).form;
    if (a === b) return;
    const k = a + '\u0000' + b;
    if (!merged.has(k)) merged.set(k, newAcc(a, b));
    addDep(merged.get(k) as EdgeAcc, e.type, e.to);
  });
  const vedges = [...merged.values()];
  // thickness/labels = number of distinct dependent fields on the target side
  vedges.forEach(finishAcc);
  const used = new Set<string>();
  vedges.forEach((e) => { used.add(e.from); used.add(e.to); });
  const nodes: ViewNode[] = [];
  const ex = o.explore && o.explore.level === 'form' ? o.explore.set : null;
  model.parsed.forms.forEach((f) => {
    if (ex) { if (!ex.has(f.id)) return; }
    else {
      if (o.forms && o.forms.size && !o.forms.has(f.id)) return;
      if (o.hideIsolatedNodes && !used.has(f.id)) return;
    }
    nodes.push({ id: f.id, label: f.label + (formIsRepeating(model.parsed, f) ? ' ↻' : ''), sub: f.fields.length + ' fields', form: f.id, kind: 'form' });
  });
  if (used.has(UNKNOWN_FORM) || (ex && ex.has(UNKNOWN_FORM))) {
    const names = [...new Set(edges.filter((e) => nodeInfo(model, e.from).form === UNKNOWN_FORM).map((e) => e.from))];
    const extra = names.slice(0, 6).map((n) => '[' + n + ']');
    if (names.length > 6) extra.push('+' + (names.length - 6) + ' more');
    nodes.push({ id: UNKNOWN_FORM, label: 'Undefined fields', sub: '', extra, form: UNKNOWN_FORM, kind: 'missing' });
  }
  const xp = o.expanded && o.expanded.size ? o.expanded : null;
  if (xp && nodes.some((n) => xp.has(n.id))) return mixedView(model, edges, o, nodes, xp);
  return { level: 'form', nodes, edges: vedges, groups: [] };
}

/** Form-level view where some forms are expanded in place into their linked fields (semantic zoom). */
function mixedView(model: Model, edges: Edge[], o: ViewFilter, formNodes: ViewNode[], xp: Set<string>): View {
  const vis = new Set(formNodes.map((n) => n.id));
  const formOf = (v: string): string => nodeInfo(model, v).form;
  const ep = (v: string): string => (xp.has(formOf(v)) ? v : formOf(v));
  const merged = new Map<string, EdgeAcc>();
  edges.forEach((e) => {
    const fa = formOf(e.from), fb = formOf(e.to);
    if (!vis.has(fa) || !vis.has(fb)) return;
    const a = ep(e.from), b = ep(e.to);
    if (a === b) return;
    const k = a + '\u0000' + b;
    if (!merged.has(k)) {
      const m = newAcc(a, b);
      m.fieldLevel = xp.has(fa) && xp.has(fb);
      merged.set(k, m);
    }
    addDep(merged.get(k) as EdgeAcc, e.type, e.to);
  });
  const vedges = [...merged.values()];
  vedges.forEach(finishAcc);
  const used = new Set<string>();
  vedges.forEach((e) => { used.add(e.from); used.add(e.to); });
  const nodes: ViewNode[] = [], groups: ViewGroup[] = [];
  formNodes.forEach((n) => {
    if (!xp.has(n.id)) { nodes.push(n); return; }
    const fm = model.formsById.get(n.id);
    const order = fm ? fm.fields : [];
    const extra = [...used].filter((v) => findNode(model, v) && !order.includes(v) && formOf(v) === n.id);
    // with "hide fields with no dependencies" off, an expanded form lists every field, linked or not
    const ids = [...(o.hideIsolated ? order.filter((v) => used.has(v)) : order), ...extra];
    if (!ids.length) { nodes.push(n); return; }
    ids.forEach((v) => {
      const f = nodeInfo(model, v);
      nodes.push(isFormNode(f)
        ? { id: v, label: 'Form: ' + f.label, sub: 'display logic', form: n.id, kind: 'form' }
        : { id: v, label: v, sub: ('label' in f ? f.label : '') || '', form: n.id, kind: (f as Field).synthetic ? 'status' : (f as Field).type === 'calc' ? 'calc' : 'field', focus: v === o.focus });
    });
    groups.push({ id: n.id, label: n.label, nodes: ids });
  });
  return { level: 'form', mixed: true, nodes, edges: vedges, groups };
}

/** Largest focus depth the UI allows; also used to measure how much a smaller depth hides. */
export const MAX_FOCUS_DEPTH = 50;

/** What a focus names: a field, a form, or an event. A field wins over a form, and a form over an event. */
export type FocusKind = 'field' | 'form' | 'event';
export function focusKind(model: Pick<ModelBase, 'byVar' | 'formsById' | 'parsed'>, focus: string): FocusKind | null {
  if (!focus) return null;
  if (model.byVar.has(focus)) return 'field';
  if (model.formsById.has(focus)) return 'form';
  if ((model.parsed.events || []).some((event) => event.id === focus)) return 'event';
  return null;
}

/** The fields a focus starts from: the field itself, or, for a form or event, those of its fields (and its display-logic node) that take part in an edge. */
export function focusStarts(model: Model, edges: Edge[], focus: string): string[] {
  const kind = focusKind(model, focus);
  if (kind === null) return [];
  if (kind === 'field') return [focus];
  const formIds = kind === 'form' ? [focus] : (model.parsed.events || []).find((event) => event.id === focus)?.forms ?? [];
  const linked = new Set<string>();
  edges.forEach((e) => { linked.add(e.from); linked.add(e.to); });
  // a form's display logic hangs off its own 'form:<id>' node, which is not among its fields
  const fields = formIds.flatMap((formId) => [...(model.formsById.get(formId)?.fields ?? []), 'form:' + formId]);
  return [...new Set(fields)].filter((variable) => linked.has(variable));
}

/** Fields reachable from `start` along `edges` within `depth` hops, upstream and/or downstream, including `start`. */
export function focusReach(edges: readonly { from: string; to: string }[], start: string | readonly string[], direction: FocusDir, depth: number): Set<string> {
  const starts = typeof start === 'string' ? [start] : [...start];
  const reached = new Set<string>(starts);
  const walk = function walk(way: 'up' | 'down'): void {
    let frontier = starts;
    for (let hop = 0; hop < depth && frontier.length; hop++) {
      const next: string[] = [];
      edges.forEach((e) => {
        const near = way === 'up' ? e.to : e.from, far = way === 'up' ? e.from : e.to;
        if (frontier.includes(near) && !reached.has(far)) { reached.add(far); next.push(far); }
      });
      frontier = next;
    }
  };
  if (direction !== 'down') walk('up');
  if (direction !== 'up') walk('down');
  return reached;
}


/** Ids reachable in one step from `id` ('up' = what it depends on, 'down' = what depends on it) at the view's level. */
export function neighbors(model: Model, o: NodeFilter, id: string, dir: NeighborDir): string[] {
  const formOf = (v: string): string => nodeInfo(model, v).form;
  const key = o.level === 'form' ? formOf : (v: string) => v;
  const out = new Set<string>();
  if (o.instances && o.level === 'form' && (dir === 'up' || dir === 'down')) { // Instances: adjacent instance nodes
    const ctx = instanceCtx(model, o, formOf);
    baseEdges(model, o).forEach((e) => ctx.pairs(e).forEach((p) => {
      if (p.s.id === p.t.id) return;
      if (dir === 'up' && p.t.id === id) out.add(p.s.id);
      if (dir === 'down' && p.s.id === id) out.add(p.t.id);
    }));
    return [...out];
  }
  if (dir === 'fup' || dir === 'fdown') { // field level: every cross-form link into / out of this node's form (both endpoints)
    const F = groupFormIdOf(id) ?? formOf(id);
    model.edges.forEach((e) => {
      if (!o.types.has(e.type) || (!o.showMissing && e.missing) || e.type === 'logicsrc') return;
      const fa = formOf(e.from), fb = formOf(e.to);
      if (fa === fb) return;
      if ((dir === 'fup' && fb === F) || (dir === 'fdown' && fa === F)) { out.add(e.from); out.add(e.to); }
    });
    out.delete(id);
    return [...out];
  }
  model.edges.forEach((e) => {
    if (!o.types.has(e.type) || (!o.showMissing && e.missing) || (e.type === 'logicsrc' && o.level !== 'field')) return;
    const a = key(e.from), b = key(e.to);
    if (a === b) return;
    if (dir === 'up' && b === id) out.add(a);
    if (dir === 'down' && a === id) out.add(b);
  });
  return [...out];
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
