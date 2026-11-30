"""Replays python/tests/redcap_vectors.json (made by REDCap 16.0.56 itself, see php-oracle/) through the Python engine."""

import functools
import json
import math
import os
import re
from typing import Any, Dict, List

from redcap_display import Engine
from redcap_display.visibility import CLASSIC_EVENT_NAME

DIRECTORY = os.path.dirname(os.path.abspath(__file__))
VECTORS = os.path.join(DIRECTORY, "redcap_vectors.json")
#: the same project made classic (no events); same shapes, so the same replay and tests serve both
CLASSIC_VECTORS = "redcap_classic_vectors.json"
ACTION_TAG_VECTORS = "redcap_action_tag_vectors.json"
CLASSIC_ACTION_TAG_VECTORS = "redcap_classic_action_tag_vectors.json"


#: an @TODAY / @NOW tag outside quotes: bare, or as @DEFAULT's value (``@DEFAULT=@TODAY``); ``@DEFAULT='@TODAY'`` is literal text and does not match
UNQUOTED_CLOCK_TAG = re.compile(r"(?:^|[\s,=(])@(?:TODAY|NOW)(?:-SERVER|-UTC)?(?![\w'\"-])", re.IGNORECASE)


#: Why REDCap's ``Calculate::calculateMultipleFields`` left a calculated field with no value (a row with ``value`` null), as the engine reports it for the same
#: field (``evaluate_full(...)["declined"]``; the reasons are the engine's own, see ``VisibilityOutcome.declined``). The replay only reads them: it does not work
#: them out again from the vector's records and probes.
REFUSED_LOGIC = "refused-logic"
NO_DATA_IN_EVENT = "no-saved-data-in-event"
NO_BLANK_INSTANCE = "no-blank-instance"
UNEXPLAINED = "unexplained"
KNOWN_REASONS = (REFUSED_LOGIC, NO_DATA_IN_EVENT, NO_BLANK_INSTANCE)


def no_value_reason(declined: Dict[str, str], field: str, instance_key: str) -> str:
    """The engine's reason for declining the field (its instance's cell, else the field as a whole), or ``UNEXPLAINED`` when it gave none we know."""
    reason = declined.get(instance_key, declined.get(field))
    return reason if reason in KNOWN_REASONS else UNEXPLAINED


def no_value_verdict(reason: str, value: Any) -> str:
    """REDCap has no answer; the engine must have none either (``None``: declined, or blank)."""
    if reason == UNEXPLAINED:
        return "unexplained"
    if value is None:
        return "no value: both decline"
    if value == "":
        return "no value: blank"
    return "MISMATCH"


@functools.lru_cache(maxsize=None)
def load(name: str = "redcap_vectors.json") -> Any:
    """A vector file of this directory, read once per run (several test modules read the same file; nobody changes what is read)."""
    with open(os.path.join(DIRECTORY, name), encoding="utf-8") as handle:
        return json.load(handle)


def compact_ids(rows: List[Dict[str, Any]], verdicts: Any = ("MISMATCH",), limit: int = 60) -> str:
    """The disagreeing probe ids, each once with how many rows, e.g. ``a1 x3, b2`` (for failure messages)."""
    counts: Dict[str, int] = {}
    for row in rows:
        if row["verdict"] in verdicts:
            counts[row["probe"]] = counts.get(row["probe"], 0) + 1
    shown = ["%s x%d" % (probe, number) if number > 1 else probe for probe, number in sorted(counts.items())]
    return "%d rows, %d probes: %s%s" % (sum(counts.values()), len(counts), ", ".join(shown[:limit]), " ..." if len(shown) > limit else "")


def context_for(vectors: Dict[str, Any], record: Dict[str, Any], event: str, keep_filled: bool = False) -> Dict[str, Any]:
    """The record as REDCap stores it: only what was saved (nothing is filled in), read the way REDCap's server reads it."""
    project = vectors["project"]
    form_of = {item["variable"]: item["form"] for item in project["fields"]}
    form_of.update({item["id"] + "_complete": item["id"] for item in project["forms"]})
    values: Dict[str, Dict[str, Any]] = {}
    for name, data in record["events"].items():
        stored = {key: value for key, value in data.items() if value not in ("", [])}
        if stored:
            values[name] = stored
    # the record id is stored in the first event (php-oracle/probe.php saves it there for every record, even one with no other data); a calculation is
    # made only in events that hold data, and this is why a record with nothing else still has its first event
    first_event = project["events"][0]["id"] if project["events"] else CLASSIC_EVENT_NAME
    values.setdefault(first_event, {})[project["fields"][0]["variable"]] = record["name"]
    # what the caller supplies about where REDCap runs (smart variables the engine cannot know)
    # the data access group (the vectors' "dag": its label and the records in it): [record-dag-name] is REDCap's unique name for it
    dag = vectors.get("dag") or {}
    in_group = record["name"] in dag.get("records", [])
    values[""] = {"[project-id]": "1", "[redcap-base-url]": "http://localhost/work/", "[user-name]": "unit-test-user", "[redcap-version]": "16.0.56", "[is-form]": "0", "[is-survey]": "0",
                  "[record-dag-name]": "group_a" if in_group else "", "[record-dag-label]": dag["name"] if in_group else "", "[record-dag-id]": "1" if in_group else ""}
    for number, name in enumerate([item["id"] for item in project["events"]] or [CLASSIC_EVENT_NAME], 1):   # a classic project has the one event REDCap calls event_1_arm_1
        values.setdefault(name, {})["[event-id]"] = str(number)
    instances: Dict[str, Dict[str, Dict[str, Any]]] = {}
    definitions = {item["id"]: item for item in project["events"]}
    for name, forms in record["repeat"].items():
        for form, numbered in forms.items():
            targets = definitions[name]["forms"] if form == "" else [form]
            for target in targets:
                instances.setdefault(name, {})[target] = {
                    number: {key: value for key, value in data.items() if form_of.get(key) == target and value not in ("", [])}
                    for number, data in numbered.items()
                }
    return {"event": event, "values": values, "instances": instances, "today": vectors["today"], "derive": True, "complete": True, "record": record["name"], "fdl_keep_filled": keep_filled}


def same_value(python_value, redcap_value) -> bool:
    if python_value is None:
        return False
    if redcap_value is None or redcap_value is False:
        return python_value == ""
    text = "1" if redcap_value is True else str(redcap_value)
    if python_value == text:
        return True
    # text must agree exactly; only a non-integer float from REDCap (PHP prints 14 significant digits) is compared numerically
    try:
        expected = float(text)
        if not math.isfinite(expected) or expected == int(expected):
            return False
        return math.isclose(float(python_value), expected, rel_tol=1e-9, abs_tol=1e-12)
    except ValueError:
        return False


class _RecordLookup:
    """What the logic reads from one event of a record, for asking the logic module itself why it declines (plain references only)."""

    def __init__(self, values: Dict[str, Any], today: str) -> None:
        self.values = values
        self.today = today

    def field(self, reference):
        return self.values.get(reference.name, "") if not reference.event else None

    def smart(self, name):
        return None


def declined_as_invalid_utf8(logic: str, values: Dict[str, Any], today: str) -> bool:
    """True when the engine declines ``logic`` because its text is a multibyte character cut in two: REDCap stores invalid UTF-8, which text here
    cannot hold, so the module says ``unsupported: invalid-utf8`` rather than guess (``evaluate_value`` names the reason; the results do not)."""
    from redcap_display.logic import evaluate_value

    value, unsupported = evaluate_value(logic, _RecordLookup(values, today))
    return value is None and "invalid-utf8" in unsupported


def replay(vectors: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One entry per compared result: {probe, logic, record, event, instance, redcap, python, verdict}."""
    engine = Engine({**vectors["project"], "formLogic": []})   # a field's own logic, apart from form display logic
    engine_with_form_logic = Engine(vectors["project"])
    probes = {probe["id"]: probe for probe in vectors["probes"]}
    records = {record["name"]: record for record in vectors["records"]}
    cache: Dict[Any, Dict[str, Any]] = {}
    cache_fdl: Dict[Any, Dict[str, Any]] = {}
    rows = []
    for result in vectors["results"]:
        probe = probes[result["probe"]]
        keep = bool(result.get("keep_filled"))
        key = (result["record"], result["event"], keep)
        if key not in cache:
            cache[key] = engine.evaluate_full(context_for(vectors, records[result["record"]], result["event"]))
        outcome = cache[key]
        if probe["kind"] == "fdl":
            if key not in cache_fdl:
                cache_fdl[key] = engine_with_form_logic.evaluate_full(context_for(vectors, records[result["record"]], result["event"], keep))
            outcome = cache_fdl[key]
        field = probe["field"] if result["instance"] is None else "%s#%d" % (probe["field"], result["instance"])
        row = {"probe": result["probe"], "logic": probe["logic"], "kind": probe["kind"], "record": result["record"], "event": result["event"], "instance": result["instance"]}
        absent = {"state": "absent"}   # the engine gave no result for this field at all: a disagreement, reported, not a crash
        if result["type"] is None and probe["kind"] == "branching" or result["threw"] or result.get("errors"):
            row.update(redcap="error", python=None, verdict="redcap error")
        elif probe["kind"] == "fdl":
            state = outcome["results"].get(field, absent)["state"]
            row.update(redcap=bool(result["truth"]), python=state)
            row["verdict"] = "match" if state == ("shown" if result["truth"] else "hidden") else ("unknown" if state == "unknown" else "MISMATCH")
        elif probe["kind"] == "if":
            # @IF(condition, @HIDDEN, @READONLY): REDCap resolves it to one of the two tags
            state = outcome["results"].get(field, absent)["state"]
            row.update(redcap="@HIDDEN" if result["truth"] else "@READONLY", python=state)
            row["verdict"] = "match" if state == ("hidden" if result["truth"] else "shown") else ("unknown" if state == "unknown" else "MISMATCH")
        elif probe["kind"] == "branching":
            if result["value"] is None and result["type"] == "null":
                # REDCap refuses the logic as invalid: the engine must not decide it either
                state = outcome["results"].get(field, absent)["state"]
                row.update(redcap="invalid", python=state, verdict="both reject" if state == "unknown" else "MISMATCH")
            else:
                state = outcome["results"].get(field, absent)["state"]
                python_truth = {"shown": True, "hidden": False}.get(state)
                row.update(redcap=bool(result["truth"]), python=state)
                row["verdict"] = "match" if python_truth is not None and python_truth == bool(result["truth"]) else ("unknown" if python_truth is None and state == "unknown" else "MISMATCH")
        elif probe["kind"] in ("default", "setvalue"):
            # the value a drawn form puts in the field; for @DEFAULT, a form that has data is left alone (truth: it has data)
            value = outcome["derived"].get(field)
            expected = result["value"] or ""
            row.update(redcap=expected, python=value)
            if value is None and expected == "" and probe["kind"] == "default" and (result["truth"] or probe["logic"] == ""):   # a form with data; or no text to put in
                row["verdict"] = "match"
            else:
                row["verdict"] = "match" if value == expected else ("unknown" if value is None else "MISMATCH")
        else:   # calc, calctext, calcdate: REDCap stores what the field is calculated to
            value = outcome["derived"].get(field)
            if result["value"] is None:   # REDCap's calculation gave this field no value at all: say why, and compare what can be compared
                reason = no_value_reason(outcome["declined"], probe["field"], field)
                row.update(redcap=None, python=value, reason=reason, verdict=no_value_verdict(reason, value))
            elif (value is None and "value_hex" in result
                  and declined_as_invalid_utf8(probe["logic"], records[result["record"]]["events"].get(result["event"], {}), vectors["today"])):
                # REDCap's value is invalid UTF-8 (the row carries its bytes as ``value_hex``); the engine deliberately declines exactly that
                row.update(redcap=result["value_hex"], python=None, verdict="declined: invalid UTF-8")
            else:
                expected = "NAN" if result["value"] == "__NAN__" else result["value"]
                row.update(redcap=expected, python=value)
                row["verdict"] = "match" if same_value(value, expected) else ("unknown" if value is None else "MISMATCH")
        rows.append(row)
    return rows


def replay_tags(vectors: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Action tags (``redcap_action_tag_vectors.json``): each probe's whole annotation sits on a text field; REDCap says what a drawn form puts
    in the blank field (``value``; ``truth``: the form already had data, so ``@DEFAULT`` does nothing). Compared with the engine's derived
    value (derive and complete). A row is MISMATCH (a different value), unknown (the engine declines) or match.

    Rows whose annotation holds an unquoted clock tag (bare ``@TODAY`` / ``@NOW`` with or without ``-SERVER`` / ``-UTC``, or ``@DEFAULT=@TODAY``) are
    left out too: REDCap's server render leaves such a field blank (the page's JavaScript fills it), while the engine models the page's clock fill,
    which ``redcap_clock_vectors.json`` checks against REDCap's own client helpers.

    A clock tag inside ``@IF`` (``@IF([a] = 5, @TODAY, '')``) is compared too, when the row carries ``tags`` (the tags left once REDCap resolved the ``@IF``): the
    engine, given a clock, must fill the field exactly when ``tags`` hold the clock tag (``clock_kept``), and otherwise give REDCap's value.

    ``@IF`` rows are compared: the probe resolves ``@IF`` with the page's form and instance before reading the tags, as ``DataEntry::renderForm``
    does. ``@DEFAULT='@TODAY'`` and the like are literal text in REDCap, and stay."""
    project = {**vectors["project"], "formLogic": []}
    project["fields"] = list(project["fields"]) + [
        {"variable": probe["field"], "type": "text", "form": probe["form"], "branching": "", "annotation": probe["logic"], "calc": "", "validation": "", "choices": []}
        for probe in vectors["probes"]
    ]
    engine = Engine(project)
    with_project = {**vectors, "project": project}
    probes = {probe["id"]: probe for probe in vectors["probes"]}
    records = {record["name"]: record for record in vectors["records"]}
    cache: Dict[Any, Dict[str, Any]] = {}
    rows = []
    for result in vectors["results"]:
        probe = probes[result["probe"]]
        clock_in_conditional = bool(UNQUOTED_CLOCK_TAG.search(probe["logic"])) and "@IF" in probe["logic"].upper() and "tags" in result
        if UNQUOTED_CLOCK_TAG.search(probe["logic"]) and not clock_in_conditional:
            continue   # the page fills it from the clock, the server's render does not: covered by redcap_clock_vectors.json
        key = (result["record"], result["event"])
        if key not in cache:
            context = context_for(with_project, records[result["record"]], result["event"])
            context["now"] = vectors["today"] + " 12:00:00"
            cache[key] = engine.evaluate_full(context)
        field = probe["field"] if result["instance"] is None else "%s#%d" % (probe["field"], result["instance"])
        got = cache[key]["derived"].get(field)
        expected = result["value"] or ""
        clock_kept = None
        if clock_in_conditional:
            # the clock tag survives REDCap's @IF only in the branch its condition picks (``tags``: what is left after ``Form::replaceIfActionTag``); the server
            # leaves such a field blank, the page fills it, so the engine's clock fill must happen exactly when REDCap's tags hold one
            tag = next((item for item in result["tags"] if re.fullmatch(r"@(?:TODAY|NOW)", item, re.IGNORECASE)), None)
            clock_kept = tag is not None
            if tag is not None:
                expected = vectors["today"] if tag.upper() == "@TODAY" else vectors["today"] + " 12:00:00"
        verdict = "match" if got == expected or (got is None and expected == "") else ("unknown" if got is None else "MISMATCH")
        rows.append({"probe": result["probe"], "logic": probe["logic"], "kind": probe["kind"], "record": result["record"], "event": result["event"], "instance": result["instance"],
                     "redcap": expected, "python": got, "had_data": bool(result["truth"]), "clock_kept": clock_kept, "verdict": verdict})
    return rows


if __name__ == "__main__":
    import collections

    rows = replay(load())
    print(collections.Counter(row["verdict"] for row in rows))
    for row in rows:
        if row["verdict"] in ("MISMATCH", "unknown"):
            print(row["verdict"], row["probe"], row["record"], row["event"], row["instance"], "|", row["logic"], "| redcap:", row["redcap"], "python:", row["python"])
