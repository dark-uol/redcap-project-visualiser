# Review follow-ups: Python engine rewrite

Branch `fix/python-engine-review`. The Python engine (`python/redcap_display`) was rewritten to follow REDCap 16.0.56's own semantics, then
reviewed twice and fixed in several rounds. Every behaviour change was checked against answers recorded from REDCap itself (the vector
files in `python/tests/redcap_*vectors.json`, made by `php-oracle/`). Probe ids below (such as `c239`) are the `id`s in those files.

Every item from the reviews is closed. All checks pass: the Python suite on 3.14 (Pyodide's Python, the only version tested), `npm test` including the same suite on Pyodide,
typecheck, build, and every replay with no mismatches.

## What changed

**Server evaluation (`logic.py`, PHP semantics)**
- Whole numbers stay PHP integers until they overflow 64 bits, so `(10)^(15)` stores `1000000000000000`, long IDs print in full and
  `0 * -1` gives `0`. The replay used to compare numbers loosely and hid 73 rows that disagreed; it now compares text exactly.
- Number literals follow PHP's rules (octal, the `*1+1*` calc rewrite); text functions count bytes with ASCII-only case.
- Recursion is guarded everywhere, so a very long expression gives that one field "unknown" instead of crashing the evaluation.

**Page evaluation (`browser.py`, `browser_page.py`, JavaScript semantics)**
- Literals follow JavaScript (legacy octal, strict mode); text functions count UTF-16 units.
- `calcdate` and `dayoftheweek` read dates as V8 does (rollover, year 0, `24:00`, two-digit years, negative years), checked by running
  REDCap's own `base.js` functions in Node.
- A string containing `--` or `++` is no longer a syntax error.
- `@DEFAULT` on the page uses the same "form has data" rule as the server.
- `[new-instance]` is piped: the highest saved instance plus one on a repeating form or event, `''` elsewhere.

**Model, action tags and smart variables (`visibility.py`)**
- `@IF` is resolved first, with the page's form and instance, and only then are `@SETVALUE`/`@PREFILL`/`@DEFAULT` read, as REDCap's
  data-entry form does. `@DEFAULT` inside `@IF` is now derived.
- `@IF` conditions and form display logic know their form, so `[instrument-name]`, `[first-instance]` and the like read correctly there.
- Tag piping handles `[field:label][N]`, `[field:value][N]`, and `[x][new-instance]` (which REDCap pipes as `[x]` followed by a literal `[]`).
- Action tags: case-sensitive, quoted non-empty values only, precedence `@SETVALUE` > `@PREFILL` > `@DEFAULT`, `<br>`, piping with `[field][N]`.
- Event-number, neighbouring event names and labels, and instrument name/label are worked out in exploring mode as well as complete mode.
- Repeating forms: a form with no saved instance has a blank instance 1 (results keyed `var#1`); instance smart variables follow REDCap.

**Engine facade (`engine.py`)**
- Projects without events are one event, `event_1_arm_1`, as in REDCap. Values given under `""` or under `event_1_arm_1` mean the same
  thing; conflicting values under both raise `ValueError`.
- `evaluate_browser` rejects a malformed `today` or `now` (even when no logic reads `today`).
- `required_environment()` lists only what a caller must supply, such as `[record-dag-*]` and the parts of `[form-url:…]`.

**Rules first fitted to the vectors, now taken from REDCap's source**
- The blank instance 1 placeholder (`Records::getData`, `$hasRepeatedInstances`).
- "Form has data" (`Records::formHasData`): a plain text field with no annotation doesn't count, through a NULL in REDCap's SQL.
- Stripping `][current-instance]` on the page (`DataEntry::getBranchingFields`): only in longitudinal projects with repeating forms.

**Closed in the last round** (each settled by new REDCap probes or REDCap's source)
- `@IF` decides clock tags too: `@IF([a]=1, @TODAY, '')` fills only when the condition holds (the recorder's resolved `tags`).
- Calculations: REDCap calculates only in events where the record has data, refuses logic naming an unknown event
  (`LogicParser.php` 299–302), and stores numeric text as written; the engine does the same. `+5` in `@CALCTEXT` stores `""`.
- Numeric text of 309+ digits is PHP's INF on the server and Infinity on the page. `TRUE`/`True`/`FALSE` are booleans on the server and
  undefined names (an error) on the page. `round(-0.0001,2)` stores `-0` on the server and `0` on the page. Ordering of a cut multibyte
  character, `[form-url:…]` for every instance, and a bare `[new-instance]` all match REDCap.
- A blank instance 1 exists only when the record has a saved repeating row (`Records.php` 2500, 2568, 2947–2965); in a longitudinal
  project it is there in every event, wherever the instances were saved. In a longitudinal project where nothing repeats,
  `[x][current-instance]` reads blank on the server and is a literal `''` on the page.
- REDCap stores an empty annotation as NULL (now recorded as `facts` in the vector files and tested), which is why plain text fields
  don't count as form data.
- Engine facade: per-call environment values are plain, like `Engine(environment=…)`; metadata without `validation`, `choices` or
  `missingDataCodes` is refused; `piped_smart` leaves out every event value for an event the project doesn't have.
- Robustness: no recursive walk is left outside the guard, and the recursion-limit guard is thread-safe.
- The What if tab's Logic column colours each part with Python's own judgement when the Python engine produced the results.
- `RepeatInstrument` (REDCap 16 exports) and `FormName` (older exports) parse to the same metadata (`test/repeatInstrument.test.ts`).

**Tests and tooling**
- Replays skip no row silently: every row REDCap left without a value has a named reason with a cap that may not grow.
- Count guards sit at 95% of the recorded counts, the page's "unknown" count is capped, and smart variables the caller supplies are no
  longer counted as matches.
- `compare_js.py --write` writes into `php-oracle/out/`; only `regenerate.sh` copies vectors into `python/tests/`.
- Two small extra REDCap projects are recorded: `norepeat` (longitudinal, nothing repeats) and `crossevent` (one repeating form in
  two events), each with its own vector files and replay tests.
- The Pyodide test runs every Python test module (it had missed three, 50 tests), with no hard-coded count.
- The tag replay compares `@IF` rows now that the probe resolves `@IF`.
- `php-oracle/regenerate.sh` clears its old outputs, rerecords all six vector files and replays them at the end.
- CLAUDE.md and the oracle README describe all of the above.

## Worth knowing
- The blank instance 1 rule treats "the record has a saved row of any repeating form" as REDCap's "a repeating row was read". That is
  exact for the recorded projects, but REDCap reads only the fields a calculation needs.
- In a longitudinal project where nothing repeats, `[event][x][current-instance]` also reads blank. The recorded answers show it; the
  source line for the event-prefixed case wasn't found. A classic project with no repeating forms has no recording and keeps the old rule.
- A 1,500-term expression on the page now evaluates (it used to be unknown only because it crashed).

- `round(x, -400)` of a negative `x` gives `0`, not `-0`. Only one recorded row (`c239`) shows this.
- A derived field whose annotation holds `@IF`, read from an event other than the one viewed, is unknown: its condition would need that
  event's page.
- `dayoftheweek` of years 0001–0031 is unknown on the page. V8's legacy date parser reads those irregularly and isn't modelled.
- The page leaves an input "unknown" wherever a value tag might fill it.

## Deliberate declines (unknown, by design)

- `calcdate([dymd], 1000000000, 'd')` on the server (`d8`): REDCap answers through its date parser overflowing.
- 13 `@CALCTEXT` results where REDCap cuts a multibyte character (invalid UTF-8). The replay accepts exactly this combination.
- Page literals with a BigInt `n` suffix, and legacy octal literals with a fraction or exponent (`01.5`).
- `'now'` when the caller doesn't supply `now`.
- Logic nested past the recursion limit (4000 frames, about 250 levels).
- Environment smart variables the caller doesn't supply: `[record-dag-*]`, `[form-url:…]` (needs `redcap-base-url`, `project-id`,
  `event-id`), `[user-name]` and the like.
