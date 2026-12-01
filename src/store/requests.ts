/* Requests to the project service: the view for the current filter, the lazy analysis, and the detail panel's node and link questions.
   Each answer is dropped when the project it was asked about is no longer the loaded one. */
import { createEffect } from 'solid-js';
import type { Derived } from './derived';
import type { DetailReply, State } from './state';
import { pendingAnalysis } from '../lib/projectService';
import type { Catalogue, FormLink, NodeDetail, ProjectService } from '../lib/projectService';
import { parseSelection } from '../lib/selection';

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
  const { catalogue, setResolvedView, setAnalysis, detailReplies, setDetailReplies } = state;
  const { tab, selected, selectedEdge } = state.selection;
  const { viewRequest, filter, nodeFilterKey } = derived;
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
        () => undefined, // a failed view leaves the previous one; the graph keeps what it drew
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
        service.link(edge.from, edge.to, nodeFilter).then((value: FormLink) => { if (stillLoaded(loaded)) storeReply(key, { kind: 'link', value }); }, () => undefined);
      } else if (selectedId) {
        const id = detailTargetOf(selectedId);
        const key = nodeKey(id, filterKey);
        if (requestedReplies.has(key)) return;
        requestedReplies.add(key);
        service.node(id, nodeFilter).then((value: NodeDetail) => { if (stillLoaded(loaded)) storeReply(key, { kind: 'node', value }); }, () => undefined);
      }
    },
  );

  /** The service's answer about one id under the current filter, once it has arrived. */
  const nodeReply = (id: string): NodeDetail | undefined => {
    const reply = detailReplies().get(nodeKey(id, nodeFilterKey()));
    return reply?.kind === 'node' ? reply.value : undefined;
  };
  /** The service's answer about a form-to-form link under the current filter, once it has arrived. */
  const linkReply = (from: string, to: string): FormLink | undefined => {
    const reply = detailReplies().get(linkKey(from, to, nodeFilterKey()));
    return reply?.kind === 'link' ? reply.value : undefined;
  };

  /** Forget everything asked of the previous project. */
  const resetAnswers = (): void => {
    viewToken++;
    analysisAskedFor = null;
    setResolvedView(null);
    setAnalysis(pendingAnalysis());
    setDetailReplies(new Map());
    requestedReplies.clear();
  };

  return { nodeReply, linkReply, resetAnswers };
}
