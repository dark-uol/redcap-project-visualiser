/// <reference types="node" />
/* The sample project as Python builds it, for tests that need a real catalogue, analysis or view and have no business building one.
   Under Node the worker protocol runs in-process (`pythonConnection`), so this is the real request path: XML in, Python, JSON out. */
import sampleRaw from '../public/sample/sample.xml?raw';
import { createWorkerProjectService } from '../src/lib/workerProjectService';
import type { AnalysisSummary, Catalogue, ProjectService } from '../src/lib/projectService';
import type { View, ViewRequest } from '../src/lib/types';

export const sampleXml: string = sampleRaw;

export interface LoadedProject {
  service: ProjectService;
  catalogue: Catalogue;
  /** The view for a request (anything the request leaves out is the default: field level, every type). */
  view(request?: Partial<ViewRequest>): Promise<View>;
  analysis(): Promise<AnalysisSummary>;
}

const ALL_TYPES = ['branching', 'calc', 'piping', 'embedding', 'actiontag', 'formlogic', 'logicsrc'] as const;

/** A complete view request: field level, every dependency type, nothing focused, expanded or explored. */
export const viewRequest = (over: Partial<ViewRequest> = {}): ViewRequest => ({
  level: 'field', eventSet: null, types: new Set(ALL_TYPES), forms: null, formsNone: false, crossOnly: false, instOnly: false,
  instances: false, expanded: null, expandedEvents: null, explore: null, pair: null, focus: '', focusDir: 'both', focusDepth: 50,
  showMissing: false, hideIsolated: false, hideIsolatedNodes: false, group: false, groupBy: 'none', ...over,
});

export async function loadProject(xml: string = sampleXml): Promise<LoadedProject> {
  const service = createWorkerProjectService();
  const catalogue = await service.load(xml);
  return { service, catalogue, view: (request = {}) => service.view(viewRequest(request)), analysis: () => service.analysis() };
}
