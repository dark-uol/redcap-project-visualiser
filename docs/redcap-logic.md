# How REDCap logic is evaluated (and where it surprises)

The Python engine (`python/redcap_display/`) reproduces REDCap 16.0.56. Its answers are checked against answers recorded from REDCap itself (`python/tests/redcap_*vectors.json`, made by `php-oracle/`). **Don't change evaluator behaviour without a recorded REDCap answer for it.**

## Two evaluators, two sets of rules

REDCap evaluates the same logic in two places, and they disagree.

| | Server (`logic.py`, `visibility.py`) | Data-entry page (`browser.py`, `browser_page.py`) |
|---|---|---|
| Language semantics | PHP | JavaScript |
| Text functions | bytes, ASCII-only case | UTF-16 units |
| Value `0` in branching | field is shown | field is **hidden** |
| `+` on text | numeric add | concatenates |
| Comparing `'10'` and `'9'` | numeric | text, so `'10' < '9'` |
| Missing input | blank | throws, so unknown |
| `TRUE` / `false` literals | both work | only lowercase; `TRUE` throws |

Use `Engine.evaluate` for the server and `Engine.evaluate_browser` for the page.

## Two ways to run it: exploring and `complete`

- **Exploring** (the What if tab): you set a few values and the rest are *unknown*. The engine reports what is decided and what still depends on missing inputs.
- **`complete`** (`Context(complete=True)`, `"complete"` in the JSON): the caller passes the **whole record as REDCap stores it**, so anything not in it is genuinely blank, not unknown. The engine then reads data the way REDCap's `Records::getData` does (see the repeating-instances section). Use it for pipelines over exported data.

Several rules below only apply in `complete` mode.

## Gotchas

- **Branching is true unless it is exactly `false`.** Errors read as `false`.
- **Numeric fields go through `chkNull`.** A blank numeric input reads as null, not `0` or `''`.
- **Integers stay integers** until they overflow 64 bits, so `(10)^(15)` stores `1000000000000000`. Text results that look numeric keep their written form (`concat('1.50','')` stores `1.50`).
- **Calculations store a number or blank.** A boolean result stores blank. A sign (`+5`) in a calc, `@CALCTEXT` or `@CALCDATE` is a syntax error there.
- **Dates:** `datediff` works on ISO dates. A literal date takes its dmy/mdy format from the date field it is compared with. The page reads dates as V8 does (rollover, year 0, `24:00`, two-digit years), which differs from the server.
- **Clock is injected.** `today` and `now` must be supplied (`YYYY-MM-DD`, `YYYY-MM-DD HH:MM:SS`). Without `today` the system date is used, so results depend on when you run. Without `now`, `'now'` is unknown. Pipelines must always pass them.
- **Environment smart variables are caller-supplied** (`record-dag-*`, `redcap-base-url`, `project-id`, `user-name`...). They are unknown when absent; `Engine.required_environment()` lists what is needed.
- **Hyphenated smart variables** (`[event-name]`) are not field references and are skipped by the reference extractor.
- **Hard limits:** the parsers cap recursion at 4000 (Pyodide dies near 6000), so very deep logic is *unknown*, and any Python error inside one expression makes just that expression unknown.

## Action tags

- Case-sensitive. They take **quoted, non-empty** values only.
- Priority: `@SETVALUE` beats `@PREFILL` beats `@DEFAULT`.
- `@IF(...)` is resolved first, to the branch its condition picks, and the value tags are read from what remains. If the condition matters and is unknown, the value is unknown.
- `@DEFAULT` only fills a form (or instance) that has no saved data, in `complete` mode (in exploring mode it simply fills a field with no value). `@SETVALUE`/`@PREFILL` overwrite stored values.
- `@NOW`/`@TODAY` (also `-SERVER`, `-UTC`) take no value. REDCap's **data-entry page** fills a blank date/time field with the current time when the form opens; the server never does. The engine imitates the page using the clock you pass in, and the output format follows the field's validation (`date_dmy`, `datetime_seconds_ymd`, `time`...). Because only the page does this, the server-side recorded answers don't cover these tags; they are checked separately against REDCap's own page helpers (`redcap_clock_vectors.json`). Inside `@IF`, the clock fills only if the condition picks the branch containing the tag.
- `@CALCTEXT` whose value cuts a multi-byte character is declined on the server (`invalid-utf8`).

## Derived values ("Calculate")

Calculated fields (`calc`), `@CALCTEXT`/`@CALCDATE` and `@DEFAULT` give a field a value from other fields. Whether the engine does that for you is the `derive` switch (`Context(derive=…)`):

- **On** in the What if tab ("Calculate" checkbox). You're exploring hypotheticals and typically haven't entered a calculated value, so the engine works it out, which in turn can decide whether other fields are shown.
- **Off** by default for pipelines. Exported data already holds the values REDCap stored. If a calculated cell is blank there, REDCap stored blank (or never calculated it); filling it in would invent data that isn't in the export.

With it on, the lookup order for a field with no value set is:

1. not collected in the event: blank
2. hidden by branching or form logic: blank
3. a value that was set, even `''`: wins
4. calculated, then default
5. otherwise unknown (`missing` names the leaf inputs)

A calculation that depends on itself is unknown. Unprefixed references mean the event the field is read in, not the viewed event.

## Repeating instances and longitudinal projects

- Which forms repeat: a repeating event repeats all its forms; else a `RepeatingInstrument` (form, event) pair; else the form's own flag.
- Results for repeating fields are keyed `variable#instance`.
- With `complete` (whole record as REDCap stores it): inside an instance, every reference to a repeating field means that instance; an unqualified reference from outside reads blank; `[x][previous-instance]` is the number minus 1; bare `[previous-instance]` is blank if that instance wasn't saved (gaps are not skipped).
- A repeating form with no saved instance has a blank instance 1 **only** if some repeating form of the record has a saved instance. A classic record with none gets no calculation there.
- Where nothing repeats, `[x][current-instance]` is a literal `''`.
- `complete` calculates only in events the record holds data in; the record id counts as data, so pass it.
- A **classic project** (no events) is treated as having one event, `event_1_arm_1`. An equation naming an event the project doesn't have is left unknown.
- `[new-instance]` in tag text is highest saved instance + 1 (2 when none) on a repeating form, else nothing.

## Not covered by the recorded answers

`@HIDDEN` rendering and tags that only change drawing, and the TypeScript engine, which still uses JavaScript semantics and disagrees with Python (it is due to be dropped).
