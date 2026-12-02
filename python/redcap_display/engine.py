"""A small JSON-in, JSON-out facade over the visibility engine.

The browser reaches Python through Pyodide, where every call across the bridge costs a conversion. So the interface is
coarse: build the engine once from the parsed project metadata, then make one call per evaluation. Nothing crosses the
bridge per lookup.
"""

from __future__ import annotations

import itertools
import json
import re
from typing import Any
from collections.abc import Callable, Mapping

from .browser_page import BrowserProject, build_page, evaluate_page, piped_environment, piped_smart
from .logic import INSTANCE_NAMES, parse_injected_now, parse_injected_today
from .queries import Project
from .visibility import CLASSIC_EVENT_NAME, Context, VisibilityInfo, VisibilityOutcome, EVENT_NEIGHBOUR_NAMES, SESSION_DEFAULTS, _js_strip, build_model, evaluate_visibility_full
from .wire import EvaluateRequestJson, ParsedOdmJson


_HYPHENATED_SMART = re.compile(r"\[([a-z][a-z0-9]*(?:-[a-z0-9]+)+)(?::[^\]]*)?\]")   # ``[user-name]``, ``[form-url:demo]``


def _info_to_json(info: VisibilityInfo) -> dict[str, Any]:
    return {
        "state": info.state,
        "reasons": list(info.reasons),
        # an instance is only named when there is one, so a project without repeating forms gets the output it always did
        "missing": [
            {"variable": item.variable, "event": item.event, **({} if item.instance is None else {"instance": item.instance})}
            for item in info.missing
        ],
    }


def _under_classic_event(by_event: Mapping[str, Any]) -> dict[str, Any]:
    """``by_event`` with what is kept under ``""`` (no event) moved under ``event_1_arm_1``, the event of a project that has none; what is already
    under that name wins."""
    moved: dict[str, Any] = {key: value for key, value in by_event.items() if key != ""}
    if "" in by_event:
        moved[CLASSIC_EVENT_NAME] = {**by_event[""], **moved.get(CLASSIC_EVENT_NAME, {})}
    return moved


def _both_classic_keys(by_event: Mapping[str, Any], what: str) -> dict[str, Any]:
    """``by_event`` for a project without events, where ``""`` (no event) and ``event_1_arm_1`` name the same one event: both keys hold the union of
    the two, so a reader that looks under either finds everything. Entries present under both with different content are a contradiction, and raise
    ``ValueError`` (a caller giving both keys means one of them to win, and the engine does not guess which). Smart-variable entries (``[name]``) are
    not data and are taken as they are."""
    plain, named = by_event.get("", {}), by_event.get(CLASSIC_EVENT_NAME, {})
    for key in plain.keys() & named.keys():
        if not key.startswith("[") and _comparable(plain[key]) != _comparable(named[key]):
            raise ValueError(f"{what} of a project without events are given under both \"\" and \"{CLASSIC_EVENT_NAME}\" and disagree at {key!r}")
    merged = {**plain, **named}
    return {**by_event, "": merged, CLASSIC_EVENT_NAME: dict(merged)}


def _comparable(value: Any) -> Any:
    """``value`` with the integer keys of instance numbers made text, so ``{1: …}`` and ``{"1": …}`` compare equal."""
    if isinstance(value, Mapping):
        return {str(key): _comparable(item) for key, item in value.items()}
    return value


def _refuse_metadata_without_validation_or_codes(project: ParsedOdmJson) -> None:
    """``ValueError`` naming what is absent: a project with no ``missingDataCodes`` key, or a field with no ``validation`` or no ``choices`` key.
    Only an absent key is refused; an empty value is what a project without any has."""
    problems = []
    if "missingDataCodes" not in project:
        problems.append("the project has no missingDataCodes")
    for key in ("validation", "choices"):
        lacking = [str(item.get("variable", "?")) for item in project.get("fields", []) if key not in item]
        if lacking:
            shown = ", ".join(lacking[:10]) + (f" and {len(lacking) - 10} more" if len(lacking) > 10 else "")
            problems.append(f"{len(lacking)} field(s) have no {key} key ({shown})")
    if problems:
        raise ValueError("the project metadata is out of date, so it would be read with the wrong semantics: " + "; ".join(problems)
                         + ". Build it as pythonMetadata() in src/lib/pythonEngine.ts does.")


class Engine:
    """Visibility for one project. ``parsed`` is the ``ParsedODM`` that ``src/lib/parser.ts`` produces, as a dict or JSON text."""

    def __init__(self, parsed: str | ParsedOdmJson, environment: Mapping[str, str] | None = None) -> None:
        """``environment`` is set once for the installation: the smart variables that identify it (``{"user-name": "alice", "project-id": "12",
        "redcap-version": "16.0.56", ...}``, plain values, as ``environment`` in ``evaluate_browser``). Anything also given in a call wins.

        ``parsed`` must carry what ``pythonMetadata`` in ``src/lib/pythonEngine.ts`` sends: a project ``missingDataCodes`` and a ``validation`` and
        ``choices`` on every field (an empty value is fine). Without them the logic would be read with the wrong semantics, so ``ValueError``."""
        project = json.loads(parsed) if isinstance(parsed, str) else parsed
        _refuse_metadata_without_validation_or_codes(project)
        self._model = build_model(project)
        self._parsed = project
        self._project: Project | None = None   # the dependency model and its queries, built on the first call that needs it
        self._environment = dict(environment or {})
        self._browser_project: Any | None = None   # the page's view of the model, built on the first ``evaluate_browser``

    @classmethod
    def from_xml(cls, text: str, environment: Mapping[str, str] | None = None, progress: Callable[[str], None] | None = None) -> Engine:
        """Load a REDCap CDISC ODM metadata file: parse it (``odm.parse_odm``) and build the dependency model, kept in memory. ``progress`` is told
        which stage has begun: ``"parsing"``, ``"building"``, ``"preparing"`` (the evaluation model)."""
        project = Project.from_xml(text, progress)
        if progress is not None:
            progress("preparing")
        engine = cls(project.parsed, environment)
        engine._project = project
        return engine

    @property
    def project(self) -> Project:
        """The dependency model of the loaded project and the questions asked of it (views, neighbours, node detail, table rows, CSV)."""
        if self._project is None:
            self._project = Project(self._parsed)
        return self._project

    def handle(self, request: str | Mapping[str, Any]) -> Any:
        """One request about the model, as plain JSON-serialisable data. ``request["kind"]`` is one of:

        * ``catalogue`` / ``summary`` / ``analysis``: the project and its nodes, load counts, and the analysis (worked out once).
        * ``view`` (``filter``): the nodes, edges and groups of the graph for that filter.
        * ``node`` (``id``, ``filter``): one node's unfiltered edges, linked fields, cross-form and event edges, and neighbour ids in all four directions.
        * ``neighbors`` (``id``, ``direction``, ``filter``), ``link`` (``from``, ``to``, ``filter``): one direction's ids; one form-to-form link.
        * ``edges`` (``query``, ``filter``, ``limit``): the first ``limit`` rows of the dependencies table with their stable ids, and the total.
        * ``csv`` (optional ``types``): the dependency list as CSV text.
        * ``fieldStructure`` (``id``, ``derive``, optional ``event``): what a field affects, its controllers, calculation chain and events.
        * ``evaluate`` (``context``, as for ``evaluate_full``): the whole-project visibility, blank fields, derived values and the judged parts of
          every condition the What if tab shows (``logic_texts``), as ``evaluate_full`` with ``explain_all``.
        """
        data = json.loads(request) if isinstance(request, str) else request
        if data.get("kind") == "evaluate":
            return self.evaluate_full(data["context"], explain_all=True)
        return self.project.handle(data)

    def handle_json(self, request: str | Mapping[str, Any]) -> str:
        """``handle`` as JSON text, the one call the browser makes across the bridge."""
        return json.dumps(self.handle(request))

    def _forms_of_event(self, event: str, info: Any) -> list:
        """The forms of an event; a project without events (``events: []``) has every form, under event ``""``."""
        if info is not None:
            return list(info.forms)
        return [] if self._model.events else self._model.classic_event().forms

    def _instances_for_evaluate(self, instances: Mapping[str, Any]) -> dict[str, Any]:
        """``{event: {form: {instance: {variable: value}}}}`` as ``evaluate`` reads it: one entry per form. Form ``""`` (every form of a
        repeating event) is spread over the event's forms, and an entry under a form's own name wins."""
        normalised: dict[str, Any] = {}
        for event, forms in instances.items():
            definition = self._model.event(event)
            spread = dict(forms)
            if "" in forms and definition is not None:
                shared = spread.pop("")
                for form in definition.forms:
                    spread.setdefault(form, shared)
            normalised[event] = spread
        return normalised

    def _instances_for_browser(self, instances: Mapping[str, Any]) -> dict[str, Any]:
        """The same shape as ``evaluate_browser`` reads it: a repeating event's instances under form ``""`` (the instances of its forms share their
        numbers, so per-form entries are merged into one)."""
        normalised: dict[str, Any] = {}
        for event, forms in instances.items():
            definition = self._model.event(event)
            if definition is None or not definition.repeating or set(forms) <= {""}:
                normalised[event] = dict(forms)
                continue
            merged: dict[str, dict[str, Any]] = {}
            for _form, numbered in forms.items():
                for number, values in numbered.items():
                    merged.setdefault(str(number), {}).update(values)
            if "" in forms:
                for number, values in forms[""].items():
                    merged.setdefault(str(number), {}).update(values)
            normalised[event] = {"": merged}
        return normalised

    def logic_texts(self, event: str | None) -> list:
        """Every condition the What if tab shows for the viewed event, as ``(text, form)``: each field's branching logic (trimmed) and each form
        display rule that applies in the event (``computeVisibilityLogic``)."""
        texts: dict[str, str | None] = {}
        for info in self._model.fields.values():
            text = _js_strip(info.branching)
            if text:
                texts.setdefault(text, info.form)
        for node in self._model.form_nodes.values():
            for index, rule in enumerate(node.logic):
                events = node.logic_events[index] if index < len(node.logic_events) else []
                if event is None or not events or event in events:
                    texts.setdefault(rule, node.form)
        return list(texts.items())

    def _run(self, context: str | EvaluateRequestJson, explain_all: bool = False) -> VisibilityOutcome:
        data: EvaluateRequestJson = json.loads(context) if isinstance(context, str) else context
        if self._environment:
            event_values = data.get("values", {})
            environment_values = {"[" + name + "]": value for name, value in self._environment.items()}
            current_environment_values = event_values.get("", {})
            merged_values = {**event_values, "": {**environment_values, **current_environment_values}}
            data = {**data, "values": merged_values}
        values = data.get("values", {})
        instances = self._instances_for_evaluate(data.get("instances") or {})
        if data.get("complete") and not self._model.events:
            # a project without events has the one event REDCap calls event_1_arm_1, whatever the caller calls "no event": one bucket, under both keys
            values = _both_classic_keys(values, "values")
            instances = _both_classic_keys(instances, "instances")
        shown = self.logic_texts(data.get("event")) if explain_all else []
        outcome = evaluate_visibility_full(
            self._model,
            Context(
                values=values,
                mode=data.get("mode", "form"),
                event=data.get("event"),
                today=data.get("today"),
                now=data.get("now"),
                instances=instances,
                derive=bool(data.get("derive", False)),
                complete=bool(data.get("complete", False)),
                record=data.get("record"),
                fdl_keep_filled=bool(data.get("fdl_keep_filled", False)),
            ),
            also_explain=shown,
        )
        if explain_all:   # the conditions the tab shows, no others (an ``@IF`` condition is judged too, and is of no use there)
            wanted = {text for text, _form in shown}
            outcome.parts = {text: judged for text, judged in outcome.parts.items() if text in wanted}
        return outcome

    def evaluate(self, context: str | EvaluateRequestJson) -> dict[str, dict[str, Any]]:
        """``context`` is ``{"values": {event: {variable: value}}, "mode": "form"|"survey", "event": id|null, "today": "YYYY-MM-DD"}``.

        ``today`` is optional and is what ``"today"`` means in logic; without it the system clock's local date is used.

        ``derive`` is optional (default false): when true, a calculated field, or a field with a top-level ``@DEFAULT``, takes its value
        from its inputs when none is set. For exploring a project; leave it off for exported data, which already holds those values.

        ``instances`` is optional and holds the values of repeating forms:
        ``{event: {form: {instance: {variable: value}}}}`` (event ``""`` for no events). A field of a repeating form listed there
        gets one result per instance, keyed ``variable#instance``; without it every field has the one result it always had.

        ``complete`` is optional (default false): ``values`` and ``instances`` are the whole record as REDCap stores it, and logic is
        read as REDCap's server reads it (a value nobody saved is blank, a field hidden by branching keeps its value; see ``Context``).
        ``record`` is the record's name, for ``[record-name]``.
        """
        return self.evaluate_full(context)["results"]

    def evaluate_full(self, context: str | EvaluateRequestJson, explain_all: bool = False) -> dict[str, Any]:
        """What ``evaluate`` returns, as ``results``, plus ``blank``: the fields the evaluation treated as blank (sorted), and
        ``derived``: the value of each calculated or defaulted field that came from its inputs, by variable, in the viewed event, and
        ``parts``: for each condition judged in the viewed event (by its text), its top-level ``and`` / ``or`` parts as
        ``{joiner, text, result}`` (``result`` true, false or null), each judged exactly as the whole condition was, and
        ``declined``: why each calculated field with no entry in ``derived`` has none, by variable (``variable#instance`` in an instance): a reason
        such as ``no-saved-data-in-event``, ``no-blank-instance``, ``unknown-input`` or the logic module's own unsupported name (information only).

        ``explain_all`` also judges the parts of every condition ``logic_texts`` lists for the viewed event that the evaluation did not judge itself
        (a field's branching logic when its form is not used in the event, say), so ``parts`` has an entry for each condition the What if tab shows."""
        outcome = self._run(context, explain_all)
        return {
            "results": {key: _info_to_json(info) for key, info in outcome.results.items()},
            "blank": sorted(outcome.blank),
            "derived": dict(outcome.derived),
            "parts": outcome.parts,
            "declined": dict(outcome.declined),
        }

    def evaluate_json(self, context: str | EvaluateRequestJson) -> str:
        """``evaluate_full`` as JSON text, the one call the browser makes across the bridge."""
        return json.dumps(self.evaluate_full(context))

    def evaluate_browser(self, context: str | Mapping[str, Any]) -> dict[str, Any]:
        """What REDCap's data entry *page* does with the record's logic (JavaScript semantics, see ``browser.py``), for every form of one event.

        ``context``: ``{"event": id, "record": name, "values": {event: {variable: value}}, "instances": {...}, "today": "YYYY-MM-DD",
        "now": "YYYY-MM-DD HH:MM:SS", "environment": {smart variable: plain value}}`` (``values`` and ``instances`` as in ``evaluate``, the whole
        record as REDCap stores it). ``environment`` carries what depends on where REDCap runs (``user-name``, ``project-id``,
        ``redcap-version``, ``is-form``, ``is-survey``, ``record-dag-name``, ``event-id``) as plain values (``"alice"``, ``"12"``): they are
        quoted as REDCap pipes them (``'alice'``, ``12``) by ``browser_page.piped_environment``, the same conversion the constructor's
        ``environment`` gets. A value passed already quoted would be quoted twice, so do not.

        Returns ``{"pages": {form or form#instance: {field: result}}}``. A branching result is ``{"kind": "branching", "state": "shown" | "hidden" |
        "error" | "unknown", "reason"}`` (``error``: the page's JavaScript throws and the field keeps the state the page gave it); a
        calculation is ``{"kind": "calc" | "calctext" | "calcdate", "status": "ok" | "error" | "unknown", "value"}``, the text the page writes into the
        field. ``unknown`` means this module declines (``reason``), never a guess.
        """
        data = json.loads(context) if isinstance(context, str) else context
        # the constructor's values and the call's are both plain and piped the same way; the call's win
        environment = {**piped_environment(self._environment), **piped_environment(data.get("environment"))}
        if self._browser_project is None:
            self._browser_project = BrowserProject(self._model)
        project = self._browser_project
        event = data.get("event") or ""
        values = data.get("values", {})
        instances = self._instances_for_browser(data.get("instances") or {})
        if not self._model.events:
            # a project without events has the one event REDCap calls event_1_arm_1, whatever the caller calls "no event"
            event = CLASSIC_EVENT_NAME
            values = _under_classic_event(values)
            instances = _under_classic_event(instances)
        record = {"values": values, "instances": instances}
        saved = {(saved_event, form): sorted(int(number) for number in numbered) for saved_event, forms in record["instances"].items() for form, numbered in forms.items()}
        # the clock is checked as ``evaluate`` checks it (InvalidClock), so a malformed one is an error, never read as a date; an empty "now" is
        # no clock, as it is for ``evaluate`` (ClockUnknown), and stays unknown rather than invented
        today = data.get("today")
        if today is not None:
            parse_injected_today(today)
        now = data.get("now") or None
        if now is not None:
            parse_injected_now(now)
        pages: dict[str, Any] = {}
        info = self._model.event(event)
        for form in self._forms_of_event(event, info):
            repeats = project.is_repeating(event, form)
            numbers = (saved.get((event, "" if event in project.repeating_events else form), []) or [1]) if repeats else [None]
            for number in numbers:
                smart = piped_smart(project, data.get("record", ""), event, form, number, saved, environment)
                page = build_page(project, record, event, form, number, today=today, now=now, smart=smart, record_name=data.get("record") or None)
                key = form if number is None else f"{form}#{number}"
                pages[key] = {}
                for result in evaluate_page(project, page):
                    if result["kind"] == "branching":
                        state = "unknown" if result["status"] == "unknown" else "error" if result["status"] == "error" else ("shown" if result["shown"] else "hidden")
                        pages[key][result["field"]] = {"kind": "branching", "state": state, "reason": result["reason"]}
                    else:
                        pages[key][result["field"]] = {"kind": result["kind"], "status": result["status"], "value": result["value"], "reason": result["reason"]}
        return {"pages": pages}

    def required_environment(self) -> list:
        """The smart variables the project's logic and annotations use that depend on the session or the server, not on the project or the record
        (``[user-name]``, ``[user-fullname]``, ``[project-id]``, ``[survey-queue-url]`` ...): the ones the caller must supply,
        as ``values[""]["[name]"]`` for ``evaluate`` or in ``environment`` for ``evaluate_browser``. Those with a REDCap-verified value
        of nothing (no role, no DAG, no survey, not a form or survey: ``SESSION_DEFAULTS``) are not listed. Logic that uses a listed one
        the caller leaves out is ``unknown``, never guessed."""
        # the engine derives these from the model and the viewed event (or, for the page, from the record), so the caller never supplies them
        derived_here = set(SESSION_DEFAULTS) | EVENT_NEIGHBOUR_NAMES | {
            "event-name", "event-label", "event-number", "arm-number", "arm-label", "record-name", "instrument-name", "instrument-label",
        } | INSTANCE_NAMES
        # nothing pipes these, so REDCap leaves them as written: a caller cannot supply them either (``event-1`` is not an event smart variable)
        never_piped = {"arm-name", "is-instance"}
        event_number = re.compile(r"event-[0-9]+")

        def caller_supplies(name: str) -> bool:
            return name not in derived_here and name not in never_piped and event_number.fullmatch(name) is None

        texts = itertools.chain(
            (text for info in self._model.fields.values() for text in (info.branching, info.calc, info.annotation)),
            (text for rule in self._model.form_nodes.values() for text in rule.logic),
        )
        found = {match.group(1) for text in texts for match in _HYPHENATED_SMART.finditer(text or "") if caller_supplies(match.group(1))}
        if "form-url" in found:   # built from the installation's address, the project and the event (the version is the engine's own)
            found.discard("form-url")
            found |= {"redcap-base-url", "project-id", "event-id"}
        return sorted(found)
