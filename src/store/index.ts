/* Application state: signals, derived memos, the graph-render effect and actions.
   Created once under a single root (client-only app, so module scope is fine). Components import from this module. */
import { createRoot } from 'solid-js';
import { createState } from './state';
import { createDerived } from './derived';
import { createExplorationActions } from './exploration';
import { setupRendering } from './rendering';
import { createNavigation } from './navigation';
import { createLoading } from './loading';
import { createDownloads } from './downloads';
import { createProjectRequests } from './requests';
import { createWorkerProjectService } from '../lib/workerProjectService';

export { MAX_AUTO_EDGES, TYPE_KEYS, clampDepth, need } from './common';
export type { Tab, Navigation } from './common';

// Order matters: exploration effects, then the render effect, then the history effect (as before the split).
const app = createRoot(() => {
  // Python (in the Pyodide worker) answers everything: parsing, the model, queries and evaluation. Under Node (tests) the worker's protocol runs in-process.
  const state = createState();
  const derived = createDerived(state);
  // Pyodide is self-hosted under BASE_URL in the browser; Node (no Worker) loads it from the package.
  const pythonIndexURL = typeof Worker === 'undefined' ? undefined : import.meta.env.BASE_URL + 'pyodide/';
  const serviceOptions = { ...(pythonIndexURL === undefined ? {} : { pythonIndexURL }), onPythonStatus: state.whatIf.setPythonStatus };
  const service = createWorkerProjectService(serviceOptions);
  const requests = createProjectRequests(state, derived, service);
  const exploration = createExplorationActions(state, derived, requests);
  setupRendering(state, derived);
  const navigation = createNavigation(state);
  const loading = createLoading(state, navigation, requests, service);
  const downloads = createDownloads(state, derived, service);
  return { ...state, ...derived, ...requests, ...exploration, ...navigation, ...loading, ...downloads };
});

export const {
  catalogue, loading, loadStage, analysis, nodeReply, linkReply, edgesReply, structureOf, fileBase, dragOver, setDragOver, loadError, focusing, presentation, selection, whatIf, visibility, visibilityIn,
  instances, setInstances, filters,
  expanded, expandedEvents, explore, setExplore, depQ, setDepQ, fieldQ, setFieldQ,
  svgEl, svgView, busy, renderMsg, forcedFor, setForcedFor, mxCell, setMxCell, captureAnchor, setAnchorCapture,
  opts, view, currentView, effectiveRenderer, dotSrc, mermaidSrc, tooBig, instanceMode, exploreVisible, currentExploration, formLabel,
  expandRef, collapseRef, toggleExpandForm, toggleExpandEvent, loadText, loadSample, readFile, downloadMermaid, downloadDot, downloadCsv, downloadSvg, jumpToField, pickNode,
} = app;
