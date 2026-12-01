/* Signals and setters for the application state, plus the anchor-capture hook and the file sequence number. */
import { createSignal } from 'solid-js';
import { allTypesOn, clampDepth, DEFAULT_DIRECTION, DEFAULT_INSTANCES, DEFAULT_LINE_WIDTHS, DEFAULT_RENDERER } from './common';
import type { AnchorCapture, Tab } from './common';
import { ANY_EVENT } from '../lib/whatIf';
import type { WhatIfValue } from '../lib/whatIf';
import type {
  DepType, Direction, Explore, FocusDir, FormPair, GroupBy, LabelMode, Level, PythonStatus, Renderer, View, ViewRequest, WhatIfEngine,
} from '../lib/types';
import { pendingAnalysis } from '../lib/projectService';
import type { AnalysisSummary, Catalogue, EdgesPage, FieldStructure, FormLink, NodeDetail } from '../lib/projectService';

/** A view as the service answered it, with the request it was built for. */
export interface ResolvedView { view: View; request: ViewRequest }
/** What the detail panel asked the service about: a node (field, form, event, ...) or a form-to-form link. */
export type DetailReply = { kind: 'node'; value: NodeDetail } | { kind: 'link'; value: FormLink };

/** One row of the What if values table: a field (or smart variable key) and the event its value is for (null: every event, or no events). */
export interface WhatIfRow { variable: string; event: string | null }
/** What-if values by event id (ANY_EVENT for every event), then by variable. */
type WhatIfValues = Record<string, Record<string, WhatIfValue>>;

/** `engine`: which evaluator the What if tab starts with (the TypeScript one, unless the backend has no TypeScript model to give it). */
export function createState(initial: { engine?: WhatIfEngine } = {}) {
  let modelSeq = 0; // bumps on each file load; history entries from an older file are ignored
  const nextModelSequence = (): number => ++modelSeq;
  const currentModelSequence = (): number => modelSeq;
  // The project as the UI holds it: the catalogue (nodes, forms, events, parsed metadata, counts). Edges and analysis stay behind
  // the project service.
  const [catalogue, setCatalogue] = createSignal<Catalogue | null>(null);
  /** How many loads are in flight (a second drop cancels the first, so normally 0 or 1). */
  const [loading, setLoading] = createSignal(false);
  /** What a load in flight is doing now ("Starting Python…"), for the loading note; empty when nothing is loading. */
  const [loadStage, setLoadStage] = createSignal('');
  /** The latest view the service answered, with the request it answers; stale while a newer request is in flight. */
  const [resolvedView, setResolvedView] = createSignal<ResolvedView | null>(null);
  /** The lazy analysis: every part pending until the service answers. */
  const [analysis, setAnalysis] = createSignal<AnalysisSummary>(pendingAnalysis());
  /** Replies to node()/link() requests for the detail panel, by request key. */
  const [detailReplies, setDetailReplies] = createSignal<ReadonlyMap<string, DetailReply>>(new Map());
  /** The Dependencies table's latest answer (first rows and total match count), for the query and filter it was asked with. */
  const [edgesReply, setEdgesReply] = createSignal<EdgesPage | null>(null);
  /** Replies to fieldStructure() requests for the What if tab, by field and `derive`. */
  const [structureReplies, setStructureReplies] = createSignal<ReadonlyMap<string, FieldStructure>>(new Map());
  const [fileBase, setFileBase] = createSignal('redcap');
  const [dragOver, setDragOver] = createSignal(false);
  const [loadError, setLoadError] = createSignal('');

  const [level, setLevel] = createSignal<Level>('form'); // open in form-level view
  const [renderer, setRenderer] = createSignal<Renderer>(DEFAULT_RENDERER);
  const [dir, setDir] = createSignal<Direction>(DEFAULT_DIRECTION);
  const [labelMode, setLabelMode] = createSignal<LabelMode>('var');
  const [groupBy, setGroupBy] = createSignal<GroupBy>('form'); // field level clusters: none | form | event | arm
  const [edgeLabels, setEdgeLabels] = createSignal(false);
  const [lineWidths, setLineWidths] = createSignal(DEFAULT_LINE_WIDTHS);
  const [hideIso, setHideIso] = createSignal(true); // fields (field level; fields listed inside expanded forms)
  const [hideIsoNodes, setHideIsoNodes] = createSignal(true); // forms (form level) / events (event level)
  const [showMissing, setShowMissing] = createSignal(true);
  const [typesOn, setTypesOn] = createSignal<Record<DepType, boolean>>(allTypesOn());
  const [formsOn, setFormsOn] = createSignal<Record<string, boolean>>({}); // id -> bool (absent = on)
  const [focus, setFocus] = createSignal('');
  const [focusDir, setFocusDir] = createSignal<FocusDir>('both');
  const [focusDepth, setFocusDepthRaw] = createSignal(3);
  const setFocusDepth = (v: unknown) => setFocusDepthRaw(clampDepth(v));
  const [eventsOn, setEventsOn] = createSignal<Record<string, boolean>>({}); // event id -> bool (absent = on)
  const [instanceOnly, setInstanceOnly] = createSignal(false); // only logic using [current/first/last/previous/next-instance]
  const [instances, setInstances] = createSignal(DEFAULT_INSTANCES); // form level, longitudinal: one node per form per event
  const [crossOnly, setCrossOnly] = createSignal(false); // only references that name another event ([event][var])
  const [formQ, setFormQ] = createSignal('');
  const [pair, setPair] = createSignal<FormPair | null>(null); // only the field links of one form->form edge
  const [selectedEdge, setSelectedEdge] = createSignal<FormPair | null>(null); // form-level edge clicked in the graph
  const [expanded, setExpanded] = createSignal<Set<string>>(new Set()); // form ids (or `form@event` ids) expanded into fields, at form and event level
  const [expandedEvents, setExpandedEvents] = createSignal<Set<string>>(new Set()); // event ids expanded in place at event level
  const [explore, setExplore] = createSignal<Explore | null>(null); // interactive expansion

  // Filter signals, grouped so the sidebar and the filtered view read them from one place
  // Filters re-lay the graph out, so the setters the sidebar uses snapshot it first (captureAnchor('') animates the change).
  // `rawFilters` skips that; loading a file uses it, since the old graph is not what the new one should animate from.
  const animated = <T,>(setter: (value: T) => unknown) => (value: T): void => { captureAnchor(''); setter(value); };
  const rawFilters = { setTypesOn, setFormsOn, setEventsOn, setCrossOnly, setInstanceOnly, setFormQ };
  const filters = {
    typesOn, setTypesOn: animated(setTypesOn), formsOn, setFormsOn: animated(setFormsOn), eventsOn, setEventsOn: animated(setEventsOn),
    crossOnly, setCrossOnly: animated(setCrossOnly), instanceOnly, setInstanceOnly: animated(setInstanceOnly),
    hideIso, setHideIso: animated(setHideIso), hideIsoNodes, setHideIsoNodes: animated(setHideIsoNodes),
    showMissing, setShowMissing: animated(setShowMissing), formQ, setFormQ,
  };

  // Focus and presentation signals, grouped the same way as filters
  const focusing = { focus, setFocus, focusDir, setFocusDir, focusDepth, setFocusDepth, pair, setPair };
  const presentation = { dir, setDir, labelMode, setLabelMode, groupBy, setGroupBy, edgeLabels, setEdgeLabels, lineWidths, setLineWidths, renderer, setRenderer };

  // What-if values: picked field values, and the context they are evaluated in
  const [whatIfValues, setWhatIfValues] = createSignal<WhatIfValues>({});
  const [whatIfMode, setWhatIfMode] = createSignal<'survey' | 'form'>('form');
  const [whatIfEvent, setWhatIfEvent] = createSignal<string | null>(null);
  const [whatIfEngine, setWhatIfEngine] = createSignal<WhatIfEngine>(initial.engine ?? 'typescript');
  // work out calculated fields and @DEFAULT values from their inputs when none is set (on by default: a project is explored by its inputs)
  const [whatIfDerive, setWhatIfDerive] = createSignal(true);
  const [pythonStatus, setPythonStatus] = createSignal<PythonStatus>({ kind: 'idle' });
  const [whatIfField, setWhatIfField] = createSignal<string | null>(null); // variable being edited in the What if tab
  // `values` with one value written into the bucket of an event (ANY_EVENT when null), dropping buckets that become empty.
  // Pure, so several changes can be chained into one write: Solid 2 batches writes, and a signal read straight after a write still returns the old value.
  const withValue = (values: WhatIfValues, event: string | null, variable: string, value: WhatIfValue | null | undefined): WhatIfValues => {
    const key = event ?? ANY_EVENT;
    const next = { ...values };
    const bucket = { ...next[key] };
    if (value === null || value === undefined || value === '' || (Array.isArray(value) && !value.length)) delete bucket[variable];
    else bucket[variable] = value;
    if (Object.keys(bucket).length) next[key] = bucket;
    else delete next[key];
    return next;
  };
  const setWhatIfValueIn = function setWhatIfValueIn(event: string | null, variable: string, value: WhatIfValue | null): void {
    setWhatIfValues(withValue(whatIfValues(), event, variable, value));
  };
  // Rows of the What if values table, in the order added; a row may have no value yet. Values set elsewhere (the Needs inputs) are listed after these.
  const [whatIfRows, setWhatIfRows] = createSignal<readonly WhatIfRow[]>([]);
  const sameRow = (row: WhatIfRow, variable: string, event: string | null): boolean => row.variable === variable && row.event === event;
  const addWhatIfRow = function addWhatIfRow(variable: string, event: string | null): void {
    if (!whatIfRows().some((row) => sameRow(row, variable, event))) setWhatIfRows([...whatIfRows(), { variable, event }]);
  };
  const removeWhatIfRow = function removeWhatIfRow(variable: string, event: string | null): void {
    setWhatIfRows(whatIfRows().filter((row) => !sameRow(row, variable, event)));
    setWhatIfValueIn(event, variable, null);
  };
  // Moves a row, and its value, to another event (the value already there, if any, is replaced)
  const moveWhatIfRow = function moveWhatIfRow(variable: string, from: string | null, to: string | null): void {
    if (from === to) return;
    const value = whatIfValues()[from ?? ANY_EVENT]?.[variable];
    const listed = whatIfRows().some((row) => sameRow(row, variable, from));
    const kept = whatIfRows().filter((row) => !sameRow(row, variable, to));
    setWhatIfRows(listed ? kept.map((row) => (sameRow(row, variable, from) ? { variable, event: to } : row)) : [...kept, { variable, event: to }]);
    // one write: the value leaves `from` and (when there is one) lands in `to`
    setWhatIfValues(withValue(withValue(whatIfValues(), from, variable, null), to, variable, value));
  };
  const clearWhatIfValues = function clearWhatIfValues(): void { setWhatIfValues({}); setWhatIfRows([]); };
  const whatIfValueCount = function whatIfValueCount(): number {
    return Object.values(whatIfValues()).reduce((total, bucket) => total + Object.keys(bucket).length, 0);
  };
  // What if tab sections the user collapsed, by title; kept here so they stay collapsed across fields and tab switches
  const [whatIfCollapsed, setWhatIfCollapsed] = createSignal<Readonly<Record<string, boolean>>>({});
  const toggleWhatIfSection = function toggleWhatIfSection(title: string): void {
    setWhatIfCollapsed({ ...whatIfCollapsed(), [title]: !whatIfCollapsed()[title] });
  };
  const whatIf = {
    collapsed: whatIfCollapsed, toggleSection: toggleWhatIfSection,
    values: whatIfValues, valueCount: whatIfValueCount, setValueIn: setWhatIfValueIn, clearValues: clearWhatIfValues,
    rows: whatIfRows, addRow: addWhatIfRow, removeRow: removeWhatIfRow, moveRow: moveWhatIfRow,
    mode: whatIfMode, setMode: setWhatIfMode, event: whatIfEvent, setEvent: setWhatIfEvent,
    engine: whatIfEngine, setEngine: setWhatIfEngine, pythonStatus, setPythonStatus, derive: whatIfDerive, setDerive: setWhatIfDerive,
    field: whatIfField, setField: setWhatIfField,
  };

  const [tab, setTab] = createSignal<Tab>('graph');
  // setSelectedKeepingEdge sets the selection without clearing selectedEdge; setSelected also clears selectedEdge.
  const [selected, setSelectedKeepingEdge] = createSignal<string | null>(null);
  const setSelected = (v: string | null): void => { if (v) setSelectedEdge(null); setSelectedKeepingEdge(v); };

  // selection signals, grouped the same way as filters
  const selection = { selected, setSelected, setSelectedKeepingEdge, selectedEdge, setSelectedEdge, tab, setTab, level, setLevel };
  const [depQ, setDepQ] = createSignal('');
  const [fieldQ, setFieldQ] = createSignal('');
  const [svgEl, setSvgEl] = createSignal<SVGSVGElement | null>(null);
  const [svgView, setSvgView] = createSignal<View | null>(null); // the view svgEl was rendered from (view() may already be newer)
  const [busy, setBusy] = createSignal(false);
  const [renderMsg, setRenderMsg] = createSignal('');
  const [forcedFor, setForcedFor] = createSignal('');
  const [mxCell, setMxCell] = createSignal(0); // matrix cell size, 0 = automatic

  // keeps zoom + the position of the node you acted on across expand/collapse re-renders
  let anchorCapture: AnchorCapture | null = null;
  const captureAnchor = (nodeId: string, options?: { zoom?: boolean; back?: boolean }): void => { anchorCapture?.(nodeId, options); };
  const setAnchorCapture = (fn: AnchorCapture | null): void => { anchorCapture = fn; };

  return {
    catalogue, setCatalogue, loading, setLoading, loadStage, setLoadStage, resolvedView, setResolvedView, analysis, setAnalysis,
    detailReplies, setDetailReplies, edgesReply, setEdgesReply, structureReplies, setStructureReplies, fileBase, setFileBase, dragOver, setDragOver, loadError, setLoadError,
    focusing, presentation, selection, whatIf,
    instances, setInstances: animated(setInstances), rawSetInstances: setInstances, filters, rawFilters,
    expanded, setExpanded, expandedEvents, setExpandedEvents, explore, setExplore,
    depQ, setDepQ, fieldQ, setFieldQ, svgEl, setSvgEl, svgView, setSvgView, busy, setBusy, renderMsg, setRenderMsg,
    forcedFor, setForcedFor, mxCell, setMxCell, captureAnchor, setAnchorCapture, nextModelSequence, currentModelSequence,
  };
}

export type State = ReturnType<typeof createState>;
