# Plan: Python-first (XML loading, graph model and evaluation in Python)

Status: **implemented** (steps 1 to 5). The rest of this document is the plan as it was written, kept for the reasoning; "Current state" below describes
the code before the work, not after. What is true now is in CLAUDE.md.

Step 5 status: the TypeScript model and evaluator are gone: `parser.ts` and `logic.ts` are deleted; `graph.ts` keeps `TYPES`, the node lookups,
`focusKind`/`MAX_FOCUS_DEPTH` (typed over the catalogue), `isFormNode`/`isGhost`/`isLogicNode` and the repeating helpers; `whatIf.ts` keeps the types,
`ANY_EVENT`, `smartKey`, `topLevelDefault`, the event helpers and the readers of an evaluation reply; `exporters.ts` lost `toCsv` (Python writes it);
`detail.ts` and `tableFilters.ts` keep only their UI helpers; the in-process service, the Engine selector and the TypeScript routing are removed, and the store
always uses `createWorkerProjectService` (under Node the worker protocol runs in-process, so there is no `VITEST` switch). The specification the TypeScript side
left is frozen in `python/tests/golden/` (`odm`, `graph`, `queries`: the sample and synthetic projects, replayed by `python/tests/test_golden.py`, and `scenarios`:
every parse, model, view, neighbour, node, link, edge-search, what-if-structure and extraction call the former unit tests made, recorded from the TypeScript
implementation before it was deleted). The differential tests (`graphParity`, `odmParity`, `queriesParity`, `workerBackend`) and the TypeScript-only tests
(`logic`, `derive`, `clock`, `whatIf`, `embedding`, `focus*`, `eventExpansion`, ...) are gone with it; evaluation stays checked against REDCap's own vectors.
The real-project smoke test moved to Python (`php-oracle/export_cases.py`). Tests that need a catalogue, analysis or view of the sample load it through Python
(`test/sampleProject.ts`); `test/odmFixtures.ts` writes a hand-built project as ODM XML. Not done: the protocol still has the generic `load`/`evaluate` request
kinds (metadata JSON), now unused by the app; the CLI and Python exporters remain step 6.

## Goal

Python (`python/redcap_display/`) owns everything that is not drawing: XML parsing, the dependency model and its analysis,
queries and views, and evaluation (already done). It runs unchanged under CPython (pipelines, later a CLI) and in the
browser inside a Web Worker via Pyodide. TypeScript keeps the Solid UI, the renderers (Graphviz, Mermaid, ELK, swimlane),
the DOT/Mermaid exporters that feed them, and nothing else about the model.

Non-goals: moving rendering to Python; changing evaluator behaviour (needs a REDCap vector first, see CLAUDE.md); keeping
the TS engine (`logic.ts`, the TS evaluator in `whatIf.ts`) once Python replaces it; a CLI as part of this project.

## Current state

- Python has: tokenizer/parser/evaluator (`logic.py`), server and browser-page evaluation, derived values, instances, a
  **slice** of the model (`visibility.py` `build_model`: fields, form nodes, events, repeating info, missing codes) and a
  JSON facade (`engine.py`). It takes parsed metadata as JSON, not XML. It has **no edge extraction at all**.
- TS has: `parser.ts` (XML → `ParsedODM`; `extractRefs/Embeds/Smart`, their own regex extractors, also used by
  `whatIf.ts`), `graph.ts` (`buildModel` edges/ghosts/self-refs, `analyse` cycles/depth/hubs, `buildView`, `focusReach`,
  `neighbors`, about 940 lines), `whatIf.ts` (`dependentsOf`, `controllersOf`, `calculationChainOf`, `explainLogic`),
  `exporters.ts`, `matrix.ts`, layouts and renderers.
- Python runs on the main thread (`src/lib/pythonEngine.ts`); the store asks from a microtask and shows nothing until the
  result arrives. The wrapper records results in `WeakMap`s keyed by the result `Map` (`rememberBlankFields`,
  `rememberDerivedValues`, `rememberExplainedParts`).
- About sixteen components and several store files read `model()` synchronously.

## Cold start

First visit is about 5.5 MB compressed (wasm 2.8, stdlib zip 2.5, loader 0.2); estimated 0.5–1.5 s runtime start on
desktop. Mitigations (all in place): start loading at page load, `modulepreload`/`preload` hints for the wasm, the loader and the
stdlib zip injected into the built `index.html` (`transformIndexHtml` in `vite.config.ts`, following `BASE_PATH`), long-lived cache headers
(set by `vite preview`; documented under "Hosting" in the README, since GitHub Pages' headers cannot be changed), and a Worker so nothing blocks the UI.

Measured (built `dist/` via `vite preview`, Chromium in the Browser pane, localhost so no network latency or bandwidth cost; each cold run on a
never-visited port; sample project; the click was made as soon as the page was ready, about 0.15 s after navigation):
- Raw sizes transferred, cold: wasm 9.60 MB, stdlib zip 2.55 MB, `pyodide.asm.mjs` 0.26 MB (gzipped by preview), app JS 58 KB, Python-engine chunk 117 KB, worker 117 KB.
  `vite preview` does not compress the wasm; on a compressing host expect about 5.5 MB (brotli wasm 2.77 + zip 2.49 + loader 0.21). At 10 Mbit/s that is about 4.5 s
  of download before Python can start; the localhost numbers below do not include it.
- Cold cache, click "Load sample" at 0.15 s: first graph on screen at 1.17 s from navigation (two runs: 1.17 s, 1.17 s), so about 1.0 s from click to graph
  (runtime start, parse and model in Python, layout, render). All three Pyodide files and the app were fetched in parallel from t = 10 ms.
- Warm reload (HTTP cache, revalidated): click at 0.13 s, graph at 0.83 s (0.70 s from click). With the runtime already started, click to graph is about 0.13 s.
- Main thread: no `longtask` entries (over 50 ms) in any run, and a `requestAnimationFrame` gap probe saw no gap over 50 ms in the warm run; the cold run showed one
  304 ms gap beginning at the click frame, with no matching long task (likely compositing or the pane, not script; not isolated further). Pyodide start runs in the worker.

Step 1 status: Pyodide now runs in a module Web Worker (`src/lib/pythonWorker.ts`, protocol in `pythonProtocol.ts`, runtime
in `pythonRuntime.ts`, connector `pythonEngine.ts`), started from `main.tsx` at page load so the runtime loads while the
user picks a file. Cold-start numbers are in "Cold start" above. The worker fetches the wasm itself as soon as the page loads; the preload hints (a Vite
`transformIndexHtml` hook that reads the resolved `base`) start the same downloads a little earlier. `evaluate` is now async. Stale
replies: the client supports `latestOnly` per request kind, but `evaluate` does not use it yet, because the store's cache
holds one request per event and dropping an older one would leave it unanswered; revisit with the `evaluate` resource in 2b.

Step 4 status: `createWorkerProjectService()` (`src/lib/workerProjectService.ts`) is the app's default backend: every `ProjectService`
method is a request to `Engine.handle` in the worker (`loadXml`, `ask` in `pythonProtocol.ts`; `catalogue`, `analysis`, `view`, `node`, `link`,
`edges`, `fieldStructure`, `csv`, and `evaluate`, which also returns the judged parts of every condition the What if tab shows). No TypeScript
parser, model builder, view builder or analysis runs on the main thread while it is used; the What if tab starts on the Python engine. Choosing
the TypeScript engine in the Engine selector builds a TypeScript model in process, lazily, once per loaded project (it goes with the selector in
step 5). The in-process service stays for `test/workerBackend.test.ts`, which compares the two over the sample and a synthetic project for every
method. The store's own tests (`VITEST`) keep using the in-process service, because jsdom has no worker. Load reports `Starting Python…`,
`Reading the project…`, `Building the dependency model…`, `Preparing the evaluation…` in the loading note.
Measured in the dev server (unminified, localhost, browser cache warm, not a true cold cache), Chromium in the Browser pane: from page load,
clicking "Load sample" at once, the first graph is on screen after about 1.1 s (Pyodide starting in the worker, parse and model in Python, layout
and render); with the runtime already started, about 0.16 s from click to graph. The cold-cache measurements of the production build are under "Cold start".
Accepted differences between the backends, all pinned in the test header: Python's edge rows in `node`/`link` carry the table's stable `id`;
TypeScript throws for the whole-form neighbours of a bare form id or an instance id (the in-process service answers nothing, Python answers);
conditions Python's evaluation does not judge itself (a field of a form the event does not use) are judged by the TypeScript evaluator in-process
and by Python in the worker.

## Architecture

The model lives in the worker. The main thread holds a catalogue and asks explicit, filter-keyed questions.

```
main thread (Solid)                          Worker (Pyodide)
  xml text ─────────── load ───────────────► parse → model → analysis       (model STAYS here)
  catalogue + analysis summary ◄────────────  nodes, events, forms, summaries
  view(filter) ─────────────────────────────► build_view → nodes/edges/groups
  node(id, filter) ─────────────────────────► one node's edges, neighbour lists
  link(from, to, filter) ───────────────────► form-to-form edge detail
  evaluate(context, event) ─────────────────► whole-project visibility map, blank, derived, parts
  fieldStructure(id, derive) ───────────────► affects, controllers, chain, events, logic texts (cached per model)
  edges(query, filter) ─────────────────────► first 1000 matching rows + total, stable edge ids
```

### What crosses the boundary, honestly

The model, `parsed` and every edge's logic text stay in the worker. The `View` still crosses, and at field level it can be
most of the graph: `MAX_AUTO_EDGES` (700) only stops *rendering*, `buildView` always builds the whole filtered view, and
the Matrix tab reads that view at up to 6000 nodes. `ViewEdge` already carries no `expr`, so there is nothing to strip.
The saving over a naive design is therefore the model and the logic text, not the view.

1. **At load: the catalogue.**
   - **Every node**, not only fields: field, ghost, form-logic node, logic-source node, each with kind, form, label and type
     (synchronous `findNode`/`nodeInfo`, `focusKind`, FieldsTab and the detail panel need these).
   - A few per-field flags (has branching/calc). **Not** `degree` or `chainLength`: those come lazily (below).
   - Forms (id, label, repeating, field list) and repeating instruments.
   - **Full `EventDef`s** (`arm`, `dayOffset`, `offsetMin/Max`, `forms`), because swimlane and ELK lay out from them.
   - **The full parsed project** minus edges: the main thread shows branching, calc, annotation, section, note, choices,
     media and required (`FieldDetailView`), needs choices/type/calc for every input in the What if tab (`ValueInput`),
     shows `info.logic` for form-logic and logic-source nodes, uses smart names from `smartDeps` in the chooser, and the
     Toolbar shows `projectName` and `redcapVersion`. The catalogue is therefore the whole `ParsedODM` plus those node
     logic texts and smart names. What stays in the worker is the edge list and the analysis internals.
2. **Lazily: analysis and degrees.** Cycles, depth, hubs, longest chain, isolated, per-field `degree` and `chainLength`, and
   **edge triples (from, to, type)** for `missing`, `crossForm` and `selfRefs`. Not computed at load. The first thing that
   needs them (Analysis tab, Fields tab degree/chain columns) requests `analysis()`; the worker computes once per model and
   caches. **The UI shows that work is going on:** a visible busy state on the Analysis tab and on the Fields tab's
   Depends on / Used by / Dependent chain cells (all three come from `degree`/`chainLength`; the `entries` memo rebuilds once
   when the analysis arrives) (placeholder cells plus a small "calculating…" indicator, columns not sortable until ready), and the
   request is cancelled or ignored if a new project is loaded. `AnalysisTabView` takes the whole `Model` today, so its props
   are reshaped to this summary plus a `pending` flag. Analysis stays global (not recomputed per filter). Cheap counts the
   Analysis cards need (fields, dependencies) come with the catalogue so the tab can draw its frame immediately.
3. **Per view change: the `View`**, keyed by the filter.
4. **Explicit requests**, not a generic `detail(id)`. All take the filter where the current code does:
   - `node(id, filter)`: the node's **unfiltered** incoming and outgoing edges with logic text (all types, missing and
     `logicsrc` included: `Detail.tsx` reads them unfiltered today), computed from the model, **not from the lazy
     analysis**; the filter-keyed `linkedFieldsOf`; the unfiltered `crossFormEdges` and `eventEdges`. The adjacency maps
     `inn`/`out` therefore leave `Analysis` and live in the worker model. *Done:* `DependencyModel.out`/`inn` are built in
     `build_model`; `DependencyModel.analysis` is a property that runs `analyse` on first use (never at load, never for
     view/node/edges/fieldStructure) and caches it.
   - `link(from, to, filter)`: `formLink` for a selected form-to-form edge (a pair query, not a node query).
   - `node` also returns **neighbour id lists for all four directions** (`up`, `down`, `fup`, `fdown`, plus instance mode),
     keyed on the filter without `explore`/`focus`/`pair`, so there is
     no separate `neighbors` request: `exploreButton` needs the ids to compute "fresh", and `expandRef` reads the cache
     synchronously (no async-click guard). It must accept instance ids (`form@event`), which are not in the catalogue.
   - `evaluate(context, event)`: the whole-project visibility map plus blank fields, derived values and explained parts for
     **every logic text the tab shows** (including `computeVisibilityLogic`'s). Visibility is read for fields other than
     the explored one and in other events (values-table badges, `WhatIfBadge` on the graph tab, rows across
     `eventsToEvaluate`), so it is not per explored field.
   - `fieldStructure(id, derive)`: affects, controllers, calculation chain, events, visibility-logic texts
     (`dependentsOf`, `controllersOf`, `calculationChainOf`, `eventsToEvaluate`). Cached per model, so a keystroke in a value
     input re-runs only `evaluate`. Which extractor decides "what a field reads" (the regex extractors, or `logic.py`'s
     tokenizer) must be stated and tested: they can disagree.
   - `edges(query, filter, limit)`: the Dependencies table, with **stable numeric edge ids** (`DepsTab` caches rows by
     `Edge` object identity today). The search matches over both ends, their forms, type and the logic text
     (`edgeSearchText`), so the filtering must run where the edges are. The table shows at most `MAX_DISPLAYED_ROWS` (1000),
     so the reply is the first 1000 matching rows plus the total match count; no whole-project edge list reaches the main
     thread. Typing in the filter is debounced and stale replies are dropped.
   - `csv(...)`: the only export that needs the whole model (`toCsv` calls `nodeInfo(model)`), so it moves in step 3,
     not with the later CLI exporters.
5. **Exporters stay in TS.** `graphSrc` is `toDot`/`toMermaid` of the view and `tooBig` compares against it, so moving
   them would add a worker round trip to every presentation change. Port to Python only if a CLI wants them.

The evaluation reply is one plain record `{results, blank, derived, parts}`. The existing `remember*` `WeakMap` calls run
on the main thread after `JSON.parse`, so they keep working behind a worker; what ties evaluation to the TS model is
`explainLogic`'s TS fallback, which goes in step 5.

### Request handling

Requests carry an id; replies echo it; the connector drops replies older than the latest request of that kind. The worker
serialises its work. Errors cross as `{error, message}` and surface in the existing status line. Load reports progress.

**Async consequences to design for, not discover:**
- `expandRef` computes `neighbors()` at click time and stores the result in `Explore.exp.added` (`exploration.ts`), and
  `exploreButton` calls it per render. Both become synchronous reads of the cached `node()` reply, so the click path stays
  synchronous; a cache miss (not yet loaded) disables the button.
- The What if tab's synchronous memos become an `evaluate` resource plus a cached `fieldStructure` resource.
- History serialises ids keyed by `currentModelSequence` (`navigation.ts`); bump the sequence only when a load succeeds.
- `view` becomes an async resource keyed by the filter; `rendering.ts` already waits for async layout, and `svgView`
  continues to record which view the current SVG came from.
- **Load lifecycle:** an in-flight state, a second drop cancels the first, `App.tsx` is gated on the catalogue instead of
  `model()`, and the resets in `loading.ts` run only on success.

The pure-view/connector rule in CLAUDE.md is unchanged: views take plain props, connectors own the store.

## Python side

New modules, standard library only, 3.14 via `uv` (per CLAUDE.md):
- `odm.py`: ODM XML → the **full `ParsedODM`** (not just the slice `pythonMetadata` sends today): label, section, note,
  required, media, oid, arms, `dayOffset`/`offsetMin`/`offsetMax`, `logicSources`, `projectName`, forms' field lists, plus
  everything the engine already takes. `parser.ts` leans on DOM behaviour that `xml.etree` lacks, each of which needs a
  corpus case: `textContent` vs text/tail, `getElementsByTagNameNS('*')`, ancestor walks and `contains` without parent
  pointers (`parser.ts:155,220-225`), text and CDATA nodes (`:196`), the FormDisplayLogic fallback heuristic
  (`:131-170`), `mediaVal` tolerance (`:23-34`), entity decoding (`:45-60`).
- `references.py`: `extract_refs/embeds/smart`. **A fresh port of the regex behaviour, not a reuse of the `logic.py`
  tokenizer**: piping, `{embeds}` and action tags do not match it.
- `graph.py`: edges, ghosts, self-refs, `smart_deps`, `analyse`, built on the existing `Model`. **Iterative algorithms**
  (no recursive Tarjan: recursion is capped at 4000 under Pyodide).
- `queries.py`: `dependents_of`, `controllers_of`, `calculation_chain_of`, `focus_reach`, `neighbors`, `build_view`, and the
  request handlers above.
- `engine.py`: extend the facade; `evaluate*` stays.

## Order of work

1. **Worker + existing evaluation.** Move today's Python evaluation into a Worker (no model change): request ids,
   stale-reply drop, preload, Vite worker bundling next to the `/pyodide/` middleware. Measure cold start (cold/warm
   cache) and main-thread blocking before and after.
2. **Async `ProjectService` in TS, implemented by today's TS code in-process.** This is the biggest step, not something
   that passes "under the existing tests": about 50 `model()` reads in 21 files move (12 each in `Detail.tsx` and
   `WhatIfTab.tsx`), and the tests that call `loadText` then read `model()`/`view()` synchronously after `flush()`
   (`store.test.ts`, `storeAsync.test.ts`, `largeGraphGuard.test.ts`, `test/engines/harness.ts`) are rewritten.
   - **2a:** load lifecycle, catalogue, async view, lazy analysis with its busy state, reshaped `AnalysisTabView`, **and the
     detail panel off `analysis.inn/out`** (`node`, `link`), since lazy analysis would otherwise break it; the test rewrite.
   - **2b:** `edges`, `evaluate`, `fieldStructure`, the synchronous explore path (neighbour lists).
   This replaces any long-lived dual-path flag: swapping in the worker later is a backend change.
3. **Parser, graph, queries and `csv` in Python**, benchmarked under Pyodide as they land (analysis on a large synthetic
   project against V8). Oracles:
   - **Parser, external:** `php-oracle/oracle.php` loads the ODM through REDCap's own import; dumping REDCap's metadata
     after that import checks the parser against REDCap itself (not the graph). `synth_project.py` and
     `gen_conditions_odm.py` already generate ODM.
   - **Parser and graph, differential:** TS-vs-Python in Vitest (Pyodide already runs in `npm test`) over synthetic ODM
     covering each extractor branch (event-prefixed refs, piping in labels and choices, embeds, `@IF`, form display logic,
     ghosts, self-refs, plus the DOM-behaviour cases listed under `odm.py`) and a filter matrix for `buildView`
     (levels, focus, explore, expanded, instances, pair). The sample alone is too thin.
   - **Extractor-consistency test:** run the regex extractor (`references.py`) and the `logic.py` tokenizer over every logic
     string in `python/tests/redcap_vectors.json` (about 2,059 distinct) and over a small set of hand-written cases:
     `[b]` inside a quoted string, a `//` comment, an unclosed bracket, a 120-plus-character name, instance suffixes,
     `[a(1)]`, `[a:value]`, event prefixes (including digit-led), multi-line logic. Assert regex ⊇ tokenizer on every
     string, and that every difference falls in a named class (see Decisions); an unlisted class fails the test. The
     corpus is synthetic evaluation probes, so also run it locally against a real project's logic (kept local, never
     committed) before relying on "no class where the tokenizer finds more".
   - Python must also return explained parts for every logic text the What if tab shows.
4. **Point `ProjectService` at the worker backend.** Compare in-browser against the TS backend before switching.
5. **Delete the TS model and evaluator.** Not wholesale: `graph.ts` and `whatIf.ts` also hold shared helpers that stay.
   - Keep from `graph.ts`: `TYPES` (seven importers), `focusKind`/`MAX_FOCUS_DEPTH` (**retyped to take the catalogue**: it
     reads `byVar`, `formsById`, `parsed.events`), `isFormNode`/`isGhost`/`isLogicNode`. `focusReach` goes with `buildView`
     (its only other caller is `test/focusReach.test.ts`, which moves to Python). Keep from `whatIf.ts`: `ANY_EVENT`, `smartKey`, `topLevelDefault`, and the types.
   - Remove: XML parsing in `parser.ts`, the model-building parts of `graph.ts`, `logic.ts`, the TS evaluator,
     `explainLogic`'s TS fallback, the Engine selector.
   - `pythonMetadata` and `parseODM` are also used by the real-project smoke test (`oracleExport.test.ts`,
     `php-oracle/README.md`); move that test to the Python parser first.
   - About 20 test files build models through `parseODM`/`buildModel` (layout tests, `AnalysisTabView.test`). Name the
     replacement fixtures (`test/fixtures.ts` builders over the catalogue/View shapes) before deleting.
   - Freeze the goldens now, not before. Update CLAUDE.md.
6. **Later, separately:** CLI and Python Mermaid/DOT exporters.

Steps 1 and 3 are independent and can proceed in parallel; step 2 needs only the interface from step 1.

## Risks

- **No external oracle for the graph.** Evaluation is checked against REDCap, and the parser can be (step 3); the graph
  is not, so TS is its golden source until step 5. TS quirks (`adjNext` event-prefix skipping, `crossRef` flagging, ghost creation by `checkSide`)
  are preserved exactly or changed deliberately with a test.
- **Async blast radius** is step 2, split into 2a/2b. It is done in TS first so the worker swap is small, but it rewrites
  tests, it does not pass under them.
- **Pyodide performance.** Cycle, chain and depth analysis may be 10–50x slower than V8. Analysis is already lazy with a
  visible busy state; step 3 benchmarks it so the wait on a large project is known.
- **Cold start and parse time.** The first graph waits for Pyodide plus parse. Step 1 and 3 measurements, including a large
  real project kept local, size the loading state and any preloading. There is no TS fallback (see Decisions).
- **Chatty requests.** Hover and selection issue worker round trips; cache `node()` results per (node, filter) in the
  connector.
- **Large field-level `View`.** Crosses in full. If profiling shows structured clone dominating, intern ids to ints or use
  columnar arrays then, not before.
- **Pyodide coupling.** Memory in the worker for very large projects, and the Pyodide/Python version pin in CLAUDE.md.

## Decisions

- **TS is the entry point of the HTML app.** The shell, UI and renderers stay TypeScript; Python is the single
  implementation of parsing, the model, queries and evaluation (no TS parser kept as a first-paint fallback). While the
  worker loads, the shell shows a loading state.
- **Analysis and Fields degree/chain are lazy**, with visible progress (see the boundary section).
- **No whole-project edge list reaches the main thread.** Consumers of all edges: the Dependencies table (search runs in
  the worker, 1000-row cap, first rows plus total), the Analysis tab (edge triples for `missing`/`crossForm`, `selfRefs`,
  counts), per-node edges for the detail panel (`node()`), and the CSV export (runs in the worker). The Matrix tab reads
  the View.
- **The regex extractor decides the dependency graph** (including Affects and Shown when); the tokenizer decides
  evaluation. They may differ only in the classes below, pinned by a test in step 3 that runs both over every logic string
  in `python/tests/redcap_vectors.json` and fails on any class not listed. Measured on 2,059 distinct strings from that
  file (synthetic evaluation probes, not real projects): the regex finds every reference the tokenizer does, and the
  tokenizer never finds one the regex misses. Where they differ the tokenizer sees less, in these classes:
  logic REDCap rejects (`^`, `==`, unary minus, `not(...)`; chained comparisons, whole or in part), logic that does not
  parse, text that is not an expression (`@DEFAULT`/`@SETVALUE` text, `calcdate`/`calctext` arguments), references inside
  quoted strings, inside `//` comments or in logic with an unclosed bracket, and names over 120 characters (the one case
  where the regex sees less). If a class proves misleading in the What if tab, switch just that source type to the
  tokenizer, with the regex as fallback when parsing fails.

- **A coarser analysis result is acceptable** if the full analysis is too slow under Pyodide on a very large project:
  counts and degrees first, with cycles, longest chain and hubs computed on demand (when their section is opened), each with
  its own busy state. Step 3's benchmark sets the size at which this applies; the response shape (`pending` per part) is
  designed in step 2a so it needs no change later.

**Status (lazy analysis and superseded requests).** `build_model` no longer analyses; `Project.analysis()` is the only trigger.
`view` and `edges` asked through `ask(..., latestOnly)` carry a `supersedeKey` (`view` / `edges`, since both are kind `ask`): the client
rejects an older reply with `StaleReplyError` (ignored by `requests.ts`, not an error), and the worker handler answers `{stale: true}`
without running a queued request when a newer one with the same `latestKey` has arrived. `evaluate` is deliberately not `latestOnly`.

## Open questions

None.
