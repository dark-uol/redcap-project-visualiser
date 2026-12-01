/* Requests to the project service: the view for the current filter, the lazy analysis, the detail panel's node and link questions (and the
   explore buttons', asked for on read), the Dependencies table, the What if tab's evaluation and field structure.
   Each answer is dropped when the project it was asked about is no longer the loaded one, and an answer to a question that has since changed
   (an older table query, values that were edited again) never replaces the newer one. */
import { createEffect, createMemo, createSignal, untrack } from 'solid-js';
import type { Derived } from './derived';
import type { DetailReply, State } from './state';
import { pendingAnalysis } from '../lib/projectService';
import type { Catalogue, EvaluateContext, FieldStructure, FormLink, NodeDetail, ProjectService } from '../lib/projectService';
import { StaleReplyError } from '../lib/pythonProtocol';
import { parseSelection } from '../lib/selection';
import { evaluationResults } from '../lib/whatIf';
import type { VisibilityInfo } from '../lib/whatIf';

/** How long typing in the Dependencies filter pauses before the table is asked again. */
export const EDGE_QUERY_DELAY_MS = 200;
/** The table shows at most this many rows (see DepsTabView), so no more are asked for. */
const EDGE_ROW_LIMIT = 1000;
/** Field structures kept before the oldest are dropped. */
const MAX_STRUCTURE_REPLIES = 500;

/** Results per event for one set of values, mode and project; a fresh cache whenever any of them changes. */
interface EvaluationCache { results: Map<string, Map<string, VisibilityInfo>>; requested: Set<string> }

/** Replies kept for the detail panel before the oldest are dropped. */
const MAX_DETAIL_REPLIES = 200;

const nodeKey = (id: string, filterKey: string): string => `node|${id}|${filterKey}`;
const linkKey = (from: string, to: string, filterKey: string): string => `link|${from}|${to}|${filterKey}`;

/** The id the service is asked about for a selection: a form box asks about its form, an instance-expanded field about the field. */
export function detailTargetOf(selectedId: string): string {
  const selection = parseSelection(selectedId);
  return selection.kind === 'group' ? selection.formId : selection.kind === 'instanceField' ? selection.variable : selection.id;
}

export function createProjectRequests(state: State, derived: Derived, service: ProjectService) {
  const { catalogue, setResolvedView, setAnalysis, detailReplies, setDetailReplies, edgesReply, setEdgesReply, structureReplies, setStructureReplies, depQ } = state;
  const { tab, selected, selectedEdge } = state.selection;
  const { viewRequest, filter, nodeFilterKey } = derived;
  const { whatIf } = state;
  /** The rejection handler for a view or table query: a reply superseded by a newer question (`StaleReplyError`) is simply ignored, as is a failure. */
  function keepWhatIsShown(error: unknown): void { if (error instanceof StaleReplyError) return; /* superseded: not an error */ }
  const stillLoaded = (loaded: Catalogue): boolean => catalogue() === loaded;

  // ---- the view: asked again whenever the request changes; an older answer arriving late is dropped ----
  let viewToken = 0;
  createEffect(
    () => ({ loaded: catalogue(), request: viewRequest() }),
    ({ loaded, request }) => {
      if (!loaded || !request) return;
      const token = ++viewToken;
      service.view(request).then(
        (view) => { if (token === viewToken && stillLoaded(loaded)) setResolvedView({ view, request }); },
        keepWhatIsShown, // a superseded or failed view leaves the previous one; the graph keeps what it drew
      );
    },
  );

  // ---- the analysis: not computed at load; asked for once per project, by the first tab that shows it ----
  let analysisAskedFor: Catalogue | null = null;
  createEffect(
    () => ({ loaded: catalogue(), tabName: tab() }),
    ({ loaded, tabName }) => {
      if (!loaded || (tabName !== 'analysis' && tabName !== 'fields') || analysisAskedFor === loaded) return;
      analysisAskedFor = loaded;
      service.analysis().then(
        (summary) => { if (stillLoaded(loaded)) setAnalysis(summary); },
        () => { analysisAskedFor = null; }, // asked again the next time a tab needs it
      );
    },
  );

  // ---- the detail panel: the selected node's (or form link's) edges and neighbours ----
  const requestedReplies = new Set<string>(); // keys already asked for, so each answer is requested once per project
  const storeReply = (key: string, reply: DetailReply): void => {
    setDetailReplies((previous) => {
      const full = previous.size >= MAX_DETAIL_REPLIES;
      if (full) { requestedReplies.clear(); requestedReplies.add(key); } // the dropped ones may be asked for again
      const next = new Map(full ? [] : previous);
      next.set(key, reply);
      return next;
    });
  };
  createEffect(
    () => ({ loaded: catalogue(), selectedId: selected(), edge: selectedEdge(), filterKey: nodeFilterKey(), nodeFilter: filter() }),
    ({ loaded, selectedId, edge, filterKey, nodeFilter }) => {
      if (!loaded || !nodeFilter) return;
      if (edge) {
        const key = linkKey(edge.from, edge.to, filterKey);
        if (requestedReplies.has(key)) return;
        requestedReplies.add(key);
        service.link(edge.from, edge.to, nodeFilter).then((value: FormLink) => { if (stillLoaded(loaded)) storeReply(key, { kind: 'link', value }); }, () => { requestedReplies.delete(key); });
      } else if (selectedId) {
        const id = detailTargetOf(selectedId);
        const key = nodeKey(id, filterKey);
        if (requestedReplies.has(key)) return;
        requestedReplies.add(key);
        service.node(id, nodeFilter).then((value: NodeDetail) => { if (stillLoaded(loaded)) storeReply(key, { kind: 'node', value }); }, () => { requestedReplies.delete(key); });
      }
    },
  );

  /**
   * The service's answer about one id under the current filter, once it has arrived. Reading an id nobody has asked about yet asks, so
   * what only a button reads (the explore buttons' neighbours, for an instance or form id the selection is not) is fetched too; the answer
   * arrives later and the read looks again. Undefined until then.
   */
  const nodeReply = (id: string): NodeDetail | undefined => {
    const filterKey = nodeFilterKey();
    const key = nodeKey(id, filterKey);
    const reply = detailReplies().get(key);
    if (reply?.kind === 'node') return reply.value;
    const loaded = catalogue(), nodeFilter = filter();
    if (loaded && nodeFilter && !requestedReplies.has(key)) {
      requestedReplies.add(key);
      queueMicrotask(function askForNode() {
        service.node(id, nodeFilter).then((value: NodeDetail) => { if (stillLoaded(loaded)) storeReply(key, { kind: 'node', value }); }, () => { requestedReplies.delete(key); });
      });
    }
    return undefined;
  };
  /** The service's answer about a form-to-form link under the current filter, once it has arrived. */
  const linkReply = (from: string, to: string): FormLink | undefined => {
    const reply = detailReplies().get(linkKey(from, to, nodeFilterKey()));
    return reply?.kind === 'link' ? reply.value : undefined;
  };

  // ---- the Dependencies table: asked only while its tab is open; the query is debounced, the filter and the project are not ----
  const [settledQuery, settleQueryTo] = createSignal('');
  let settledText = ''; // mirrors settledQuery, so the first run of the effect (an empty box, nothing to change) writes no signal while the store is being created
  const setSettledQuery = (query: string): void => { if (query !== settledText) { settledText = query; settleQueryTo(query); } };
  createEffect(
    () => depQ(),
    (query) => {
      if (query.trim() === '') { setSettledQuery(query); return; } // clearing the box answers at once
      const timer = setTimeout(function settleQuery() { setSettledQuery(query); }, EDGE_QUERY_DELAY_MS);
      return () => clearTimeout(timer);
    },
  );
  const edgeFilterKey = createMemo<string>(() => {
    const current = filter();
    return current ? JSON.stringify([[...current.types].sort(), current.showMissing]) : '';
  });
  let edgesToken = 0;
  createEffect(
    () => ({ loaded: catalogue(), tabName: tab(), query: settledQuery(), key: edgeFilterKey(), nodeFilter: untrack(filter) }),
    ({ loaded, tabName, query, nodeFilter }) => {
      if (!loaded || tabName !== 'deps' || !nodeFilter) return;
      const token = ++edgesToken;
      service.edges(query, nodeFilter, EDGE_ROW_LIMIT).then(
        (page) => { if (token === edgesToken && stillLoaded(loaded)) setEdgesReply(page); }, // a reply to an older query is dropped
        keepWhatIsShown, // a superseded or failed query leaves the table as it was
      );
    },
  );

  // ---- field structure for the What if tab: asked once per field and `derive`, kept for the project ----
  const requestedStructures = new Set<string>();
  /** What the field affects, what controls it and its calculation chain; undefined until the service has answered (asked for on first read). */
  const structureOf = (variable: string): FieldStructure | undefined => {
    const derive = whatIf.derive();
    const key = variable + '|' + derive;
    const reply = structureReplies().get(key);
    const loaded = catalogue();
    if (reply || !loaded || requestedStructures.has(key)) return reply;
    requestedStructures.add(key);
    queueMicrotask(function askForStructure() {
      service.fieldStructure(variable, derive).then(
        (value) => {
          if (!stillLoaded(loaded)) return;
          setStructureReplies((previous) => {
            const full = previous.size >= MAX_STRUCTURE_REPLIES;
            if (full) { requestedStructures.clear(); requestedStructures.add(key); } // the dropped ones may be asked for again
            const next = new Map(full ? [] : previous);
            return next.set(key, value);
          });
        },
        () => { requestedStructures.delete(key); },
      );
    });
    return undefined;
  };

  // ---- What if evaluation: one request per event for the current values; a reply for values that have changed since is dropped ----
  const evaluationCache = createMemo<EvaluationCache>(() => {
    catalogue(); whatIf.values(); whatIf.mode(); whatIf.derive();
    return { results: new Map(), requested: new Set() };
  });
  const [arrivals, setArrivals] = createSignal(0);
  /** The latest answer per event, from any earlier values: shown while the next one is on its way, so a keystroke does not blank the badges. */
  let latestArrived = new Map<string, Map<string, VisibilityInfo>>();
  const askToEvaluate = (cache: EvaluationCache, loaded: Catalogue, event: string | null, context: EvaluateContext): void => {
    const key = event ?? '';
    if (cache.requested.has(key)) return;
    cache.requested.add(key);
    // Called while a view reads visibility, where writing a signal (the Python runtime's status) is not allowed: start from a microtask.
    queueMicrotask(function startEvaluation() {
      service.evaluate(context).then(
        (reply) => {
          const results = evaluationResults(reply);
          cache.results.set(key, results); // a cache that has been replaced is never read again, so this costs nothing
          if (!stillLoaded(loaded) || evaluationCache() !== cache) return;
          latestArrived.set(key, results);
          setArrivals((count) => count + 1);
        },
        () => { cache.requested.delete(key); }, // the Python runtime reports through its status; a later read asks again
      );
    });
  };
  /**
   * Visibility as seen in `event` (null = no event). Null when nothing is set, so normal use costs nothing, unless `evenWithoutValues`: the
   * What if tab evaluates from nothing to list what a field needs (working backwards). Null until the service has answered; while a newer
   * answer is on its way the previous one stays.
   */
  const visibilityIn = (event: string | null, evenWithoutValues = false): Map<string, VisibilityInfo> | null => {
    const loaded = catalogue();
    if (!loaded || (whatIf.valueCount() === 0 && !evenWithoutValues)) return null;
    const cache = evaluationCache();
    arrivals(); // look again when a reply arrives
    const key = event ?? '';
    const arrived = cache.results.get(key);
    if (arrived) return arrived;
    askToEvaluate(cache, loaded, event, { values: whatIf.values(), mode: whatIf.mode(), event, derive: whatIf.derive() });
    return latestArrived.get(key) ?? null;
  };
  const visibility = createMemo<Map<string, VisibilityInfo> | null>(() => visibilityIn(whatIf.event()));

  /** Forget everything asked of the previous project. */
  const resetAnswers = (): void => {
    viewToken++;
    edgesToken++;
    analysisAskedFor = null;
    setResolvedView(null);
    setAnalysis(pendingAnalysis());
    setDetailReplies(new Map());
    requestedReplies.clear();
    setEdgesReply(null);
    setStructureReplies(new Map());
    requestedStructures.clear();
    latestArrived = new Map();
  };

  return { nodeReply, linkReply, edgesReply, structureOf, visibilityIn, visibility, resetAnswers };
}
