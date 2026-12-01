# REDCap oracle

Checks the Python evaluation engine (`python/redcap_display`) against **REDCap 16.0.56 itself**, running headless in Docker.
The REDCap code in `../redcap16.0.56_upgrade` is mounted read-only and never modified.

## What runs

| Piece | How |
|---|---|
| PHP 8.5 (in active support; REDCap lists 8.2 to 8.5) | `Dockerfile`, with `mysqli` and `faketime` |
| MariaDB 11.8 with REDCap's own schema | `docker-compose.yml` loads `install.sql` + `install_data.sql`; `sql/3-version.sql` does what `install.php` does afterwards (sets the version) |
| REDCap's own bootstrap | `boot.php` -> `Config/init_global.php` (stands in for the root `redcap_connect.php`, which is not in the upgrade zip) |
| The project under test | imported by REDCap's own ODM importer (`ODM::parseOdm`, through its test helper `ProjectImportHelper`) |
| Records | saved with `Records::saveData`, then **read back** to prove REDCap stored what was sent |
| Branching logic | `REDCap::evaluateLogic` (event prefixing, instance handling, smart variables, `getData`: all REDCap's), inside the field's own instance as a form would |
| Calculated fields, `@CALCTEXT`, `@CALCDATE` | `Calculate::calculateMultipleFields` (what saving a form runs) |
| `@IF(condition, @HIDDEN, @READONLY)` | `Form::replaceIfActionTag`, as for an existing record being edited (`hidden_edit = 1`) |
| Form display logic | `FormDisplayLogic::getEventFormsState`, per instance, with "keep forms that have data" off and on (the `keep` run, `probe.php ... keep`) |
| Missing data codes | `$GLOBALS['missingDataCodes']`, which REDCap's project initialisation sets and `boot.php`-based scripts must set themselves |
| `"today"` | the container clock is frozen to 2024-02-29 12:00 UTC with libfaketime; the Python side is given the same date |

## 1. The committed proof: synthetic vectors

`synth_project.py` defines a synthetic project (two arms, a repeating instrument, a repeating event, checkboxes, date formats), three
records and about 640 pieces of logic (operators, comparisons with blanks, every function, dates, events, instances, smart variables,
`@CALCTEXT`, `@CALCDATE`, `@IF`, missing data codes, comma decimals). Nothing real is in it, so the result is committed:

```bash
uv run --no-project --python 3.14 python php-oracle/synth_project.py build                 # fixtures/synthetic.xml + out/synth_spec.json
docker-compose -f php-oracle/docker-compose.yml down -v   # a fresh database: the project is imported every run
./php-oracle/run.sh probe.php /work/fixtures/synthetic.xml /out/synth_spec.json /out/synth_oracle_keep.json keep  # form display logic with "keep forms that have data" on
docker-compose -f php-oracle/docker-compose.yml down -v
./php-oracle/run.sh probe.php /work/fixtures/synthetic.xml  # REDCap evaluates every probe for every record, event and instance
uv run --no-project --python 3.14 python php-oracle/synth_project.py merge                 # python/tests/redcap_vectors.json
cd python && uv run --no-project --python 3.14 python -m tests.redcap_replay               # the engine against them (or: uv run --no-project --python 3.14 python -m unittest discover -s tests -t .)
```

`python/tests/test_redcap_vectors.py` replays the vectors in the normal test run (and on Pyodide, through `npm test`). The engine
must agree on every one it decides: a mismatch fails; logic REDCap itself errors on is skipped; a calculated field REDCap left without a value is compared too, each with a named reason (refused logic, a record with no data in the event: the engine must decline or give blank; one classic row kind is skipped, see below); `unknown` fails unless it is on the
named allow-list in the test (just `d8`, a deliberate decline); numbers compare to a relative 1e-9. Smart variables that depend on where REDCap runs (`[user-name]`, `[project-id]`, `[redcap-base-url]`, `[redcap-version]`, `[record-dag-name]`, `[record-dag-id]`, `[record-dag-label]`, `[is-form]`,
`[is-survey]`, `[event-id]`) are the caller's to supply, as values under their bracketed name (the replay does); unsupplied they are unknown. Logic REDCap refuses as invalid (`not(...)`, `[a]^2`, `-[a]`, `==`) is refused by the engine too (unknown).

Calculated fields with no recorded value (`value` null, 4,036 rows in `redcap_vectors.json`, 80 in the classic file): REDCap's `Calculate` makes no calculation for a record in an event
it holds no data in (`$viableRecordEvents`, Calculate.php 173-188, 262, 362-374; the record id counts as data, `probe.php` saves it in the first event), and drops a field whose logic its
parser refuses (285-296: an unknown event name in the logic, `[arm-name]` in a project without arms, `[is-instance]`; LogicParser.php 299-302 for the event name). The engine's `complete` mode follows
the first rule (`event_has_saved_data`) and declines the second (`references_unknown_event`). The probes calculate every calculated field of the project at once, as `saveCalcFields` does, so the blank
instance 1 of a repeating form (added by `Records::getData` only once a row of a repeating form has been read, Records.php 2500, 2568, 2947-2965) is there exactly as in REDCap: a classic record with
no saved instance of any repeating form gets no cell for them (`NO_BLANK_INSTANCE` in the replay), and the engine calculates nothing there (`has_repeated_instances`).

### The classic project and the action tags

`synth_project.py build classic` makes the same project as a *classic* one (no events, no arms; `fixtures/synthetic_classic.xml`, `out/synth_classic_spec.json`, records `c1`..`c4`), because
REDCap reads a classic project differently from a longitudinal one in places (`[event-name]` and friends are empty, there is one event `event_1_arm_1` behind the scenes, repeating forms
are not tied to an event). It goes through the same steps with the classic paths, and writes `python/tests/redcap_classic_vectors.json` and `redcap_classic_browser_vectors.json`
(`probe.php /work/fixtures/synthetic_classic.xml /out/synth_classic_spec.json /out/synth_classic_oracle[_keep].json [keep]`, `jsprobe.php ... /out/synth_classic_js.json`,
`TZ=UTC node js_oracle.mjs out/synth_classic_js.json out/synth_classic_spec.json out/synth_classic_js_oracle.json`, `synth_project.py merge classic`, `compare_js.py --write --classic`, which writes `out/redcap_classic_browser_vectors.json`; `regenerate.sh` then copies it into `python/tests/`).

Both projects put one record in a data access group (`"dag"` in the vector files: `r6`, `c4`; group "Group A", id 1, unique name `group_a`); the replays supply `[record-dag-name]`,
`[record-dag-label]` and `[record-dag-id]` from it.

`merge` also splits the **action-tag** probes (`kind: "tagraw"`) into `redcap_action_tag_vectors.json` and `redcap_classic_action_tag_vectors.json`
(`{redcap, today, project, records, probes, results}`). A probe's `logic` is a whole annotation (`@DEFAULT='x'`, `@SETVALUE`, `@PREFILL`, `@NOW`, `@TODAY`, piping in the quoted text, ...) put on a text field;
a result's `value` is what the drawn form puts in that field when it is blank and editable, `truth` says the form already had data (`@DEFAULT` then does nothing), `tags` and `quoted` are
what REDCap's parser found. `redcap_replay.replay_tags` compares it with the engine's derived value (derive and complete on). `@IF` rows are compared: the probe resolves the condition as the page does
(`Form::replaceIfActionTag`), and a clock tag inside `@IF` is filled exactly when the tags left (`tags`) hold it. `@DEFAULT='@TODAY'` is literal text in REDCap and is kept.

All of it in one go (every project, server and browser, all the vector files): `./php-oracle/regenerate.sh`, which loops over the projects named in `variants.py` (the first, `classic`, `norepeat`, `crossevent`; one naming rule for every file of a project, also used by `synth_project.py` and `compare_js.py`). The tests: `test_redcap_{,classic_}{vectors,browser_vectors,action_tag_vectors}.py`; the shared checks live in
`ServerChecks`, `BrowserChecks` and `ActionTagChecks` (in the non-classic modules), and the replay modules take the file name.

## 2. Smoke test: a real project's own logic

```bash
# cases: random values for what each field's logic reads (the Python ODM parser reads the project)
uv run --no-project --python 3.14 python php-oracle/export_cases.py real-projects/<export>.xml 3000
./php-oracle/run.sh oracle.php /real/<export>.xml          # REDCap evaluates them
ORACLE_LIMIT=300 uv run --no-project --python 3.14 python php-oracle/compare.py              # the engine evaluates the same records and is compared
docker-compose -f php-oracle/docker-compose.yml down
```

`../real-projects` is mounted read-only at `/real`. Everything written goes to `out/`, which is **gitignored**: with a real project
the cases and report contain its logic and must never be committed. `compare.py` only compares a field's own branching logic and
calculation (form display logic and action tags are other layers).

## 3. The browser: REDCap's page JavaScript

Branching logic and calculations on a data-entry page run in JavaScript (`formatLogicToJS` -> `base.js`), a second implementation that
differs from the server's in many places (`0` hides a field in the browser and shows it on the server; `+` concatenates text;
`'10' < '9'` compares text; `a = b = c` compares booleans instead of throwing; dates are compared in the page's display format; a
reference to an input the page does not hold throws). `redcap_display.browser` evaluates that way.

Run section 1 first (`build` and `merge`, including its `keep` run): `jsprobe.php` reads `out/synth_spec.json` and `compare_js.py` reads the merged
`python/tests/redcap_vectors.json` (it takes the server's answers from the rows without `keep_filled`, so the `keep` run itself is not repeated here, but `merge` must have
been run after it). `compare_js.py` uses paths relative to `php-oracle/`.

```bash
docker-compose -f php-oracle/docker-compose.yml down -v
./php-oracle/run.sh jsprobe.php /work/fixtures/synthetic.xml   # REDCap builds each page: its JS, its inputs, its piped smart variables
TZ=UTC node php-oracle/js_oracle.mjs                           # runs that JS with REDCap's own base.js: calculations first, then branching
(cd php-oracle && uv run --no-project --python 3.14 python compare_js.py --write)               # php-oracle/out/redcap_browser_vectors.json (and how far browser and server differ: --show); copy to python/tests/ only deliberately, as regenerate.sh does
cd python && uv run --no-project --python 3.14 python -m tests.browser_replay --show --unknown  # the module against them
```

`jsprobe.php` does what `DataEntry::buildFormData` and `DataEntry/index.php` do for a form: `getCalcFields`/`getBranchingFields` ->
`feedEquation`/`feedBranchingEquation` -> `exportJS`/`exportBranchingJS` (REDCap pipes smart variables and prefixes event names itself),
and the inputs of the page: the form's own fields, the hidden fields of other forms, `addHiddenFieldsRepeatingInstances`,
`addHiddenFieldsOtherEvents`, with values read as the page queries them. `js_oracle.mjs` then runs REDCap's `setupCalculations` /
`calculate` (each result stored into its field, which later logic reads) and `setupBranchingLogic` (a result `== false` hides the field)
over those inputs; an exception leaves the field as the page had it. DOM and jQuery are stubs that throw if used after `base.js` has loaded.

On the synthetic project the **browser and the server disagree on about 11% of branching probes and 6% of calculations** (319 of
2,860 and 126 of 2,094), so a pipeline must say which one it means.

`redcap_display.browser` (JavaScript semantics) and `redcap_display.browser_page` (the page's inputs and piped smart variables, built from a
record) are reachable as `Engine.evaluate_browser(context)`. `tests/test_redcap_browser_vectors.py` checks, per page of the vectors:
- the **inputs built from the record equal the inputs REDCap rendered** (6,018 of 6,018): the row rules of `DataEntry/index.php`, the hidden
  fields of other forms, `addHiddenFieldsRepeatingInstances`, `addHiddenFieldsOtherEvents` (instance 1 stored as NULL, form status rows,
  a checkbox `[f(code)]` taking no implicit instance, ...);
- the **smart variables derived equal what REDCap pipes** (520 of 520; what depends on where REDCap runs is the caller's `environment`);
- the whole page evaluated as the engine does it (calculations in page order, each result written back; then branching) gives **REDCap's
  answer on 4,864 of 4,954, matches its JavaScript errors on 88 more, declines 2 and differs on none**.

Covered: JavaScript's `==`, `<`, `+`, `&&`/`||`, `!`, chains of comparisons, `chkNull` (missing data codes, comma decimals) on exactly the fields
REDCap wraps (branching and calculations differ), the `''` -> `'NaN'` rewrites (also around parentheses), input names for events and instances,
`[x][first|last|previous|next-instance]`, `if`, `datediff` (page date formats, `today`/`now`), `calcdate` (`@CALCDATE`), `year`/`month`/`day`,
`dayoftheweek`, `round*`, `min/max/sum/mean/median/stdev`, text and missing-code functions, `@CALCTEXT`. Declined (`unknown`), not guessed: a
`dayoftheweek` whose date text it does not recognise, `datediff` of an expression, anything REDCap's JavaScript does that is not listed.

**`@DEFAULT` and `@SETVALUE`/`@PREFILL`** are covered server-side in section 1 (`probe.php` takes the value the drawn form puts in the field: `Piping::replaceVariablesInLabel`, and for `@DEFAULT` only when `Records::formHasData` is false). The engine's `derive` now follows both in `complete` mode (`@SETVALUE` overwrites what is stored; piping writes a checkbox option and a missing data code as their labels, and leaves a name that is no field as written). In piping, `[x][y]` where x is no event reads y from the project's first event (checked against REDCap).

**`@HIDDEN`, `@HIDDEN-FORM`, `@HIDDEN-SURVEY`** are covered (`tagprobe.php` runs `Form::hasHiddenOrHiddenFormActionTag` / `…SurveyActionTag`; `python/tests/redcap_tag_vectors.json`): REDCap compares whole, case-sensitive words, so `@hidden`, `@HIDDEN,`, `x@HIDDEN`, `@HIDDEN=1` hide nothing, which the engine used not to know. 

**Real projects, browser layer** (`real_spec.py` makes random records from `out/project.json`, `jsprobe.php` builds REDCap's pages for them, `js_oracle.mjs` runs the JavaScript, `real_browser_compare.py` compares; both compare scripts load `out/` through `real_common.py`; counts only, everything stays in `out/`). Two real projects, pages as REDCap rendered them for records as REDCap stored them (it drops values that fail validation, so the records are read back):
- the large project (5,777 fields, 21 events, 7 repeating events; 200 pages): **4,377 results match REDCap's JavaScript, none differ**, 1 declined (`[survey-queue-url]`, an environment variable), all 21,808 inputs identical;
- the small one (439 fields, repeating event and instrument; 89 pages): **515 match, none differ, all 2,742 inputs identical**.
The real projects found things the synthetic one could not: calculations of *other* forms are not fed to a page (only the fields they read and the calculated field are added as hidden inputs); a reference followed by `[current-instance]` on a page with no instance is no longer found by REDCap's other-event scan (piping leaves `[]`); REDCap's other-event scan reads a field's annotation whenever the field has branching or a calculation (not only `@CALC`); a reference to a name that is no field still gets a blank hidden input; and the TypeScript parser read a repeating instrument's form from the wrong attribute (`FormName`, ODM says `RepeatInstrument`), since fixed (the parser is now `python/redcap_display/odm.py`).

**Real projects, `@DEFAULT` / `@SETVALUE`** (`real_tags_compare.py`; the drawn form's value for every tagged field on every page, against the engine in `complete` + `derive` mode): the large project 142 `@SETVALUE` and 22 `@DEFAULT` values match, 17 `@DEFAULT`s correctly fill nothing, none differ; the small one 210 `@SETVALUE` and 48 `@DEFAULT` match, 39 fill nothing, none differ. Nothing stays `unknown` once the caller supplies the session-dependent smart variables (`[user-fullname]`, `[user-role-label]`, `[survey-queue-url]`: functions of who is logged in and of survey state, not of the project or record, so no library can derive them; for the check they were supplied as REDCap piped them). A page of an instance the data does not hold is skipped (REDCap can draw one; the engine only knows saved instances). What the real projects taught: `@DEFAULT`/`@SETVALUE` text must be quoted and non-empty (`@DEFAULT=@TODAY` fills nothing here; `@SETVALUE` without quoted text writes blank); `@DEFAULT` and `@SETVALUE` act per instance of a repeating form; `[event-label]` is the event's name without the ` (Arm N: name)` an ODM export appends.

**Not done:** (1) tags that only change how a field is drawn are not probed; `@DEFAULT`/`@SETVALUE` are applied while the form is *rendered*
(`DataEntry.php`, around lines 3978-4075 for `@DEFAULT`/`@SETVALUE`, with `DataEntrySurveyCommon.js` piping on load; `@HIDDEN` skips the field at
render), a separate layer from evaluating logic; reproducing it means running `DataEntry::renderForm`. The server-side `@IF(…, @HIDDEN, …)`
condition is covered (section 1). (2) The `Engine` result has no per-field *form status* or draw
state, only shown/hidden/error/unknown and calculation values.

## Scope: what "evaluates the same as REDCap" covers here

- **Evaluated and checked against REDCap** (synthetic vectors, and two real projects for the page layer and for `@DEFAULT`/`@SETVALUE`): branching logic, calculations, `@CALCTEXT`, `@CALCDATE`, `@IF`, `@HIDDEN`/`@HIDDEN-FORM`/`@HIDDEN-SURVEY`, `@DEFAULT`, `@SETVALUE`/`@PREFILL`, form display logic, field/event/instance references, smart variables (the ones that follow from the project, the record and the page), missing data codes, and REDCap's browser (page JavaScript) semantics as a second, separate mode.
- **Session and server smart variables.** Those whose value is "nothing" when the thing does not exist (no role, no survey, not a form or survey: `user-role-*`, `survey-queue-url`, `survey-link`, `survey-title`, `is-form`, `is-survey`, and `redcap-version`, which is the version the engine follows, 16.0.56; `user-dag-*` too). `record-dag-*` (`record-dag-name`, `-id`, `-label`) is not among them: whether the record is in a data access group is the caller's to say, so it is unknown unless supplied and `Engine.required_environment()` lists it are the engine's own defaults in `complete` mode and in `evaluate_browser` (`SESSION_DEFAULTS`, checked against REDCap's piping in `redcap_env_vectors.json`; `envprobe.php`). The rest identify the installation (`user-name`, `user-fullname`, `user-email`, `project-id`, `project-title`, `event-id`, urls): set them once, `Engine(parsed, environment={"user-name": ...})`, or per call; `Engine.required_environment()` lists the ones a project uses. `redcap_display.environment.environment_from_api(url, token)` reads them (project id and title, the user's name and email, version, and each event's id for `[event-id]`) from REDCap's API with the standard library; its field names were checked against REDCap's own API source (`API/event/export.php` -> `Project::getEventRecords` returns `unique_event_name` and, unless it is the mobile-app export, `event_id`; the project export `project_id`, `project_title`; the user export `username`, `firstname`, `lastname`, `email`), and the base url is the API url without `api/`; the event export used in `tests/test_environment.py` is REDCap's own `Project::getEventRecords` output (`redcap_api_events.json`) and the adapter's `event_ids`, project id and title, user full name and email, and version equal what REDCap pipes for the same project in the same run (`redcap_env_vectors.json`); the HTTP call itself has not been run against a live server, `[form-url:<instrument>]` is built from the base url, version, project id, record, event id and instance and equals REDCap's piped value (browser mode and server mode; the caller supplies `redcap-base-url`, `project-id` and `event-id`, and `required_environment()` lists those three for it; the version is the engine's own), and the API user is never guessed: with several users visible you name the token's user (`username=`), with one it is taken, and `redcap-url`/`app-title` are not piped by REDCap here (it leaves them as written). A listed one left out makes the logic using it `unknown`, never guessed. With only `[user-fullname]` supplied the large real project's 4,378 page results and 185 tag values match REDCap with none unknown.
- **`@NOW` / `@TODAY`** (and `-SERVER`, `-UTC`): the page fills a blank date or time field from the clock when a form is drawn. `clock_fill` does the same with the injected clock (`Context.today`, `Context.now`; `"now"` in the engine's JSON); `clock_oracle.mjs` ran REDCap's own `getCurrentDate`/`currentTime` and the page's branch logic for every tag and every date/time format (78 cases, `redcap_clock_vectors.json`), and all agree. A time field gets the time whichever tag it carries.
- **Not evaluation, so not probed:** what only changes how a field looks (`@READONLY`, `@PLACEHOLDER`, `@HIDECHOICE`, `@CHARLIMIT`, ...).
- **Unsaved instances:** REDCap can draw a page for a repeating instance whose values it did not keep. The caller names such an instance by passing it in `instances` (empty), and the engine then agrees with REDCap: checked on all 11 such pages of the large project and 2 of the small one (`real_tags_compare.py`; a blank `@NOW`/`@TODAY` field is then filled from the clock after the server's `@DEFAULT`).

## What a match means (and does not)

REDCap's **server-side** evaluators (`LogicTester`, `Calculate`, `Config/init_functions.php`) are the reference of sections 1 and 2.
The browser's JavaScript is the reference of section 3. For a pipeline over exported data the server path is the usual oracle.

Covered (every comparison is REDCap's own answer): expression results (PHP type juggling, `chkNull` on numeric fields, NaN, errors
reading as `false`, `= ''` rewrites), every function REDCap allows, `@CALCTEXT` and `@CALCDATE`, `@IF` picking `@HIDDEN`, form display logic (`FormDisplayLogic::getEventFormsState`, rules stored as REDCap stores them; plain events, repeating events and instruments per instance; "keep forms that have data" on and off, which `Context.fdl_keep_filled` mirrors: a form with any stored value stays available), event
prefixes, repeating instruments and events (`[var][2]`, `[last-instance]`, `[current-instance]`, the placeholder instance 1, a
repeating event having no plain row), the smart variables listed above, missing data codes (they switch off `chkNull` on numeric
choice fields and feed `ismissingcode` and friends) and comma decimals.

Not covered, and so **not claimed**:
- Form display logic's "hide disabled forms" setting (it only changes what is drawn, not which forms are available).
- `@IF` with a nested `if(` in its condition: REDCap's own `@IF` parser rewrites `if(` textually and gives arbitrary answers there.
- the action tags REDCap applies in the browser when it renders a form, beyond `@DEFAULT`, `@SETVALUE`/`@PREFILL`, `@NOW`/`@TODAY` and whether `@HIDDEN` hides a field
  (all covered above): `@HIDDEN` rendering itself and tags that only change drawing;
- `@DEFAULT` inside `@IF`, and derived values in repeating forms when `complete` is off (the engine leaves them `unknown`);
- the browser's JavaScript beyond what section 3 lists;
- the order in which REDCap saves calculations, and calculations on real projects inside repeating forms (the synthetic project covers them per instance);
- the "hidden fields read as blank" step (REDCap's server reads stored values; `Context.complete` does the same).

**Excluded real-project cases.** About 380 of 3,000 large-project cases are excluded because REDCap did not keep a value as sent. Of
those, nearly all are fields with branching logic (REDCap clears values of fields its branching hides when saving), the rest are
calculated fields REDCap recomputes. They are fields on plain events, not repeating ones, and they say nothing about the engine.

## Harness lessons (so a green run is not trusted blindly)

- A repeating instrument or event must be declared in the ODM inside `GlobalVariables` as `redcap:RepeatingInstrumentsAndEvents`
  (`redcap:RepeatInstrument=`, not `FormName`), and event names must be the ones REDCap generates from the label (`Baseline` ->
  `baseline_arm_1`), or the import silently drops the repeating setup or refuses the file.
- REDCap **silently drops** a value that fails the field's validation, and ignores values sent to file-upload fields. `oracle.php`
  reads every record back; a case whose data was not stored as sent is excluded and counted.
- `saveData` skips calculated fields by default. The oracle loads stored calc values (`skipCalcFields=false`, no auto-calc).
- Dates are stored and imported as `YYYY-MM-DD` whatever the field's display format. Integers have the validation code `int`.
- `false` is not the same as "REDCap refused": `null` from `evaluateLogic`, a thrown error, or growth of `redcap_error_log` are
  recorded separately and never count as a match. And `false` is also what REDCap returns when it cannot find what a reference
  names (an instance of a repeating event that has no plain row): the whole logic reads false.
- `json_encode` turns NaN into `0`: `probe.php` marks it `__NAN__`.
- `Calculate::calculateMultipleFields` answers for every event of the record at once; pick the event.

## What REDCap does, as found (and now in the engine)

- **Branching is true unless the result is `false`.** `LogicTester::apply` returns `result === 1` after `result === false ? 0 : 1`,
  so `0`, `''` and NaN count as true. PHP exceptions (division by zero, arithmetic on text) are caught and read `false`.
- **Numeric fields go through `chkNull`** (validation `number`/`integer`, `calc`, `slider`, `yesno`, `truefalse`, `file`, a choice
  field whose codes are all numbers, every checkbox option): blank or non-numeric becomes NaN. Two such fields compared directly
  use `chkNullCompare` (a NaN reads as `''`; `5 > blank` and `blank < 5` are false). `[field] = ''` asks whether it is blank.
  A `''` beside a field in `<`, `>` is the text `NaN`.
- **Comparison is PHP 8's:** two numeric strings compare as numbers, a number and a non-numeric string compare as text.
- **A calculation stores a number or nothing:** text, true/false, NaN and failures are blank; numbers print with 14 digits.
  `@CALCTEXT` keeps text (`NAN` for NaN); `@CALCDATE` is `calcdate(..., 'date')`.
- **Functions are PHP's:** `contains` and friends ignore case; `left`/`right`/`mid` need integer counts; `round` is `roundRC`
  (NaN for blank); `min`/`max`/`sum`/`mean`/`median`/`stdev` keep only numeric arguments; `datediff` reads ISO dates (`'dmy'` only
  re-reads literal `dd-mm-yyyy` dates), `'d'` on dates rounds to whole days; `length` counts bytes.
- **Data is read from `Records::getData`'s shape:** a plain row per event (a blank for what was not stored; `0` for an unchecked
  box of a form the event uses, blank for a box of a repeating form), a row per instance, **an instance 1 that always exists**
  (blank when nothing was saved), no plain row for a repeating event. An unqualified reference to a repeating field reads blank
  outside a repeating form; inside an instance every reference to a repeating field means that instance (even in another event);
  `[x][previous-instance]` is the number minus one, while the bare `[previous-instance]` is the neighbouring instance that
  was saved.
