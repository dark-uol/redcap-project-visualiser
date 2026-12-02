"""The inputs of a REDCap data entry page, built from a record, for ``browser.py``.

REDCap's page does not give its JavaScript the record: it gives it the inputs the page happens to hold. This follows
``DataEntry/index.php`` (the rows queried for the page and which of them it keeps), ``DataEntry::addHiddenFieldsOtherForms``,
``DataEntry::addHiddenFieldsRepeatingInstances`` and ``Form::addHiddenFieldsOtherEvents``, and is checked input by input against the
inputs REDCap rendered (``tests/redcap_browser_vectors.json``).

A record is ``{"values": {event: {variable: text | [codes]}}, "instances": {event: {form: {instance: {variable: ...}}}}}`` (form ``""`` for a
repeating event), the shape ``Context`` takes.
"""

import re
from typing import Any
from collections.abc import Callable, Iterable, Mapping

from .browser import BrowserField, BrowserPage, Grouped as _Grouped, checkbox_input_name, evaluate, parse_js_logic, shown, stored
from .logic import LogicFieldRef, Binary as _Binary, Call as _Call, Field as _Field, Unary as _Unary
from .visibility import (
    SESSION_DEFAULTS, counts_as_form_data, EventInfo, Model, matching_parenthesis as _matching_parenthesis,
    calculation_of, event_label_of, neighbour_event, split_top_level, top_level_default, top_level_setvalue,
)

Inputs = dict[str, dict[str, str]]
_BRACKET_EVENT_FIELD = re.compile(r"\[([a-z0-9][_a-z0-9]*)\]\[([a-z][_a-zA-Z0-9]*)(?:\([^)]*\))?\](\[(?:current|previous|next|first|last)-instance\])?")

_UNPIPED_NAME = re.compile(r"\[([a-z][a-z0-9]*(?:-[a-z0-9]+)+)\]")


def _references(node: Any) -> Iterable[LogicFieldRef]:
    """The field references of a parsed expression, left to right. An explicit stack, not recursion: a long chain of terms is deeper than
    the recursion limit, and this walk runs outside the evaluator's guard."""
    pending: list[Any] = [node]
    while pending:
        current = pending.pop()
        if isinstance(current, _Field):
            yield current.ref
        elif isinstance(current, _Grouped):
            pending.append(current.field)
        elif isinstance(current, _Unary):
            pending.append(current.operand)
        elif isinstance(current, _Binary):
            pending.append(current.right)
            pending.append(current.left)  # popped first, so the left operand is visited before the right
        elif isinstance(current, _Call):
            pending.extend(reversed(current.args))


def _page_calcdate(project: BrowserProject, info: Any, text: str) -> str:
    """The JavaScript ``calcdate(…)`` REDCap builds (``Calculate::buildCalcDateEquation``): the equation's own arguments, then the source date format
    (that of the first date field in the first argument), the destination's data type and its date format."""
    inside = re.sub(r"^calcdate\((.*), '[a-z_]+'\)$", r"\1", text, flags=re.S)
    annotation = info.annotation or ""
    found = re.search(r"@CALCDATE\s*\(", annotation, re.IGNORECASE)
    if found is not None:
        close = _matching_parenthesis(annotation, found.end() - 1)
        inside = annotation[found.end() : close].strip()
    first = split_top_level(inside)[0] if not inside.startswith("if") else inside
    source = "ymd"
    for ref in _references(parse_js_logic(first)):
        field = project.fields.get(ref.name)
        if field is not None and re.match(r"^(date|datetime|datetime_seconds)(_(ymd|mdy|dmy))?$", field.validation or ""):
            source = (field.validation or "")[-3:] if (field.validation or "")[-3:] in ("mdy", "dmy") else "ymd"
            break
    validation = info.validation or ""
    returned = validation[-3:] if validation[-3:] in ("mdy", "dmy") else "ymd"
    datatype = "datetime_seconds" if validation.startswith("datetime_seconds") else "datetime" if validation.startswith("datetime") else "date"
    return f"calcdate({inside}, '{source}', '{datatype}', '{returned}')"


class BrowserProject:
    """The parts of a project's metadata the page rules need."""

    def __init__(self, model: Model) -> None:
        self.model = model
        self.fields = model.fields
        self.primary_key = model.primary_key
        events = model.events_or_classic()   # a project without events has the one event REDCap calls event_1_arm_1
        self.events = [event.id for event in events]
        self.events_of_form: dict[str, set[str]] = {}
        for event in events:
            for form in event.forms:
                self.events_of_form.setdefault(form, set()).add(event.id)
        self.repeating_events = {event.id for event in events if event.repeating}
        self.repeating_forms = {(event.id, form) for event in events for form in event.forms if not event.repeating and model.repeats(form, event.id)}
        #: ``[event-1]`` and the like: REDCap takes it for no event and no smart variable, and leaves it as written in the logic (event names have underscores)
        self.unrecognised_smart = sorted({found for info in model.fields.values() for text in (info.branching, info.calc, info.annotation)
                                          for found in re.findall(r"\[(event-[0-9]+)\]", text or "")})
        # a form status is a dropdown of 0, 1, 2 on the page: a blank one reads as blank (never saved), not as 0
        self.browser_fields = {
            name: BrowserField(info.form, "select", "", ("0", "1", "2")) if info.type == "form_status" else BrowserField(info.form, info.type, info.validation or "", tuple(info.choices))
            for name, info in model.fields.items()
        }
        # what depends only on the form, worked out on first use: every page of the form (each event, instance and record) reads it, more than once
        self._form_fields: dict[str, list[str]] = {}
        self._other_form_calculations: dict[str, list[tuple[str, str]]] = {}
        self._logic_texts: dict[str, list[tuple[str, str, str]]] = {}

    def form_fields(self, form: str) -> list[str]:
        if form not in self._form_fields:
            self._form_fields[form] = [name for name, info in self.fields.items() if info.form == form]
        return self._form_fields[form]

    def is_repeating(self, event: str, form: str) -> bool:
        return event in self.repeating_events or (event, form) in self.repeating_forms

    def other_form_calculations(self, form: str) -> list[tuple[str, str]]:
        """``(field, text)`` of calculations of other forms that read this form's fields: ``getCalcFields`` does not feed them to the page, but the
        fields they read, and the calculated field itself, are added to the page as hidden inputs."""
        if form in self._other_form_calculations:
            return self._other_form_calculations[form]
        in_form = set(self.form_fields(form))
        self._other_form_calculations[form] = found = [(name, info.calc) for name, info in self.fields.items()
                if info.type == "calc" and info.form != form and not info.synthetic and info.calc.strip() and any("[" + other + "]" in info.calc for other in in_form)]
        return found

    def logic_texts(self, form: str) -> list[tuple[str, str, str]]:
        """``(field, kind, text)`` for what the page for ``form`` evaluates: calculations first (``getCalcFields``: the form's own and
        those of other forms that read its fields), then branching logic."""
        if form in self._logic_texts:
            return self._logic_texts[form]
        calculations: list[tuple[str, str, str]] = []
        for name, info in self.fields.items():
            if info.synthetic or info.form != form:
                continue
            found = calculation_of(info)
            if found is None:
                continue
            kind, text = found
            if kind == "calcdate":
                text = _page_calcdate(self, info, text)
            calculations.append((name, kind, text))
        branching = [(name, "branching", info.branching) for name, info in self.fields.items() if info.form == form and info.branching.strip() and not info.synthetic]
        self._logic_texts[form] = calculations + branching
        return self._logic_texts[form]


def _rows(project: BrowserProject, record: Mapping[str, Any], record_name: str | None = None) -> list[tuple[str, str, str, int | None]]:
    """The record as REDCap's data table holds it: ``(event, variable, value, instance)``. Instance 1 (and a plain row) is stored as NULL
    (None here); a saved form that has no status gets ``0``, as REDCap writes one. The record id is saved in the first event (given ``record_name``)."""
    rows: list[tuple[str, str, str, int | None]] = []
    if record_name and project.primary_key:
        rows.append((project.model.events_or_classic()[0].id, project.primary_key, record_name, None))

    def add(event: str, values: Mapping[str, Any], number: int | None) -> None:
        stored_instance = None if number in (None, 1) else number
        forms_with_data: list[str] = []
        for variable, value in values.items():
            for item in value if isinstance(value, list) else [value]:
                if item != "":
                    rows.append((event, variable, str(item), stored_instance))
                    form = project.fields[variable].form if variable in project.fields else ""
                    if form and form not in forms_with_data:
                        forms_with_data.append(form)
        for form in forms_with_data:   # only a saved instance gets a status of its own; a plain row's stays blank until the form is saved
            if number is not None and form + "_complete" not in values and project.is_repeating(event, form):
                rows.append((event, form + "_complete", "0", stored_instance))

    for event, values in (record.get("values") or {}).items():
        add(event, values, None)
    for event, forms in (record.get("instances") or {}).items():
        for _form, numbered in forms.items():
            for number, values in sorted(numbered.items(), key=lambda pair: int(pair[0])):
                add(event, values, int(number))
    return rows


def _display(project: BrowserProject, variable: str, value: str) -> str:
    info = project.fields.get(variable)
    if info is None or info.type != "text" or value == "" or value in project.model.missing_codes:
        return value
    validation = info.validation or ""
    date, _, time = value.partition(" ")
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", date)
    if match and validation.endswith("_mdy"):
        return (match.group(2) + "-" + match.group(3) + "-" + match.group(1) + " " + time).strip()
    if match and validation.endswith("_dmy"):
        return (match.group(3) + "-" + match.group(2) + "-" + match.group(1) + " " + time).strip()
    return value


_VALUE_TAG_IN_CONDITION = re.compile(r"@IF\s*\(.*@(?:DEFAULT|SETVALUE|PREFILL)", re.S | re.IGNORECASE)


def _inputs_value_tags_fill(project: BrowserProject, rows: list[tuple[str, str, str, int | None]], event: str, form: str, number: int,
                            own: Mapping[str, str]) -> set[str]:
    """The names of the inputs of the page's own form that ``@DEFAULT`` and ``@SETVALUE``/``@PREFILL`` fill as the server draws the page, before its
    JavaScript runs (``DataEntry::renderForm``: ``@SETVALUE`` always, ``@DEFAULT`` only into a blank input of a form that has no saved data, and a tag
    inside ``@IF(...)`` when its condition says so).

    The page's inputs are not changed: what they would hold depends on piping the page does not do, so logic reading one of them is declined
    (``BrowserPage.undecided``), not decided on a value the server would have replaced."""
    filled: set[str] = set()
    stored_in_form = any(
        row_event == event and (row_instance if row_instance is not None else 1) == number and variable != project.primary_key
        and variable in project.fields and project.fields[variable].form == form and counts_as_form_data(project.fields[variable])
        for row_event, variable, _value, row_instance in rows
    )
    for name in project.form_fields(form):
        info = project.fields[name]
        annotation = info.annotation or ""
        if "@" not in annotation or info.synthetic or calculation_of(info) is not None:
            continue
        names = [checkbox_input_name(name, code) for code in info.choices] if info.type == "checkbox" else [name]
        if _VALUE_TAG_IN_CONDITION.search(annotation):
            filled.update(names)
            continue
        setvalue = top_level_setvalue(annotation)
        text = setvalue if setvalue is not None else top_level_default(annotation)
        if text is None:
            continue
        if setvalue is None and (stored_in_form or any(own.get(item) for item in names)):
            continue   # @DEFAULT leaves a saved form, and a field that has a value, alone
        filled.update(names)
    return filled


def _register_references(project: BrowserProject, page: BrowserPage, texts: list[tuple[str, str, str]], event: str, form: str,
                         instance: int | None, current_instance: int, smart: Mapping[str, str] | None) -> tuple[dict[tuple[str, str, int, str], bool], list[str]]:
    registry: dict[tuple[str, str, int, str], bool] = {}  # (event, repeat instrument, instance, field) -> is it on this page
    referenced: list[str] = []
    for _field, _kind, text in texts:
        for ref in _references(parse_js_logic(text)):
            numbered = page.numbered(ref)
            target_event = numbered.event or event
            info = project.fields.get(ref.name)   # a name that is no field is still registered (REDCap writes a blank input for it)
            if info is not None:
                referenced.append(ref.name)
            if ref.instance in ("previous-instance", "next-instance") and instance is None:
                continue   # a page with no instance has no neighbouring one: REDCap pipes nothing and registers no input for it
            if ref.instance == "current-instance" and page.longitudinal and not page.strips_current_instance():
                continue   # a longitudinal project with nothing repeating: the piping leaves a literal '' where the reference stood, so no input is registered (redcap_norepeat_browser_vectors.json)
            form_of_field = info.form if info is not None else ""
            instance_text = numbered.instance if numbered.instance.isascii() and numbered.instance.isdecimal() else None
            # a checkbox written [f(code)] is looked up under that whole name when the instance is decided, so only a repeating event gives it one
            if instance_text is None and (
                target_event in project.repeating_events
                or (info is not None and not ref.code and project.is_repeating(target_event, form_of_field) and form_of_field == form)
            ):
                instance_text = str(current_instance)
            if instance_text is not None:
                on_page = info is not None and int(instance_text) == current_instance and target_event == event and form_of_field == form
                # a reference written without ____I (the field is on this page) registers with no repeat instrument: its hidden input stays blank
                instrument = "" if (target_event in project.repeating_events or on_page or info is None) else form_of_field
                registry[(target_event, instrument, int(instance_text), ref.name)] = on_page
    for _field, _kind, text in texts:   # a hyphenated name nothing pipes (``[arm-name]``) is still registered as an input of a repeating event's page
        for match in _UNPIPED_NAME.finditer(text):
            if (smart or {}).get(match.group(1), "[" + match.group(1) + "]") == "[" + match.group(1) + "]" and event in project.repeating_events and instance is not None:
                registry[(event, "", current_instance, match.group(1))] = False
    return registry, referenced


def _other_event_fields(project: BrowserProject, instance: int | None) -> dict[str, list[str]]:
    """The fields ``Form::addHiddenFieldsOtherEvents`` reads in each other event."""
    event_fields: dict[str, list[str]] = {}
    for info in project.fields.values():
        logic = " ".join(
            part for part in (info.branching, info.calc, info.annotation if (info.branching.strip() or info.calc.strip() or "@CALC" in (info.annotation or "")) else "") if part
        )  # the SQL selects fields with branching, a calculation or @CALC, and reads their annotation too
        for match in _BRACKET_EVENT_FIELD.finditer(logic):
            if match.group(3) == "[current-instance]" and instance is None:
                continue  # piped on a page with no instance it leaves `[]` after the field, and REDCap no longer finds the reference
            if match.group(1) in project.events and match.group(2) in project.fields and match.group(2) not in event_fields.setdefault(match.group(1), []):
                event_fields[match.group(1)].append(match.group(2))
    return event_fields


def _own_event_inputs(project: BrowserProject, page: BrowserPage, rows: list[tuple[str, str, str, int | None]], event: str, form: str,
                      current_instance: int, texts: list[tuple[str, str, str]], referenced: list[str], checkbox: Callable[[str], bool]) -> Inputs:
    # the page's own event: the form's fields and the fields of other forms its logic reads
    wanted: list[str] = []
    hidden_calculations = project.other_form_calculations(form)
    for _field, text in hidden_calculations:
        referenced.extend(ref.name for ref in _references(parse_js_logic(text)) if ref.name in project.fields)
    hidden_names = [field for field, _text in hidden_calculations]
    for name in project.form_fields(form) + [field for field, kind, _text in texts if kind != "branching"] + hidden_names + referenced:
        if name in project.fields and name not in wanted and (project.fields[name].form == form or name != project.primary_key):
            wanted.append(name)
    has_repeating = bool(project.repeating_events or project.repeating_forms)
    element: dict[str, Any] = {}
    for row_event, variable, value, row_instance in rows:
        if row_event != event or variable not in wanted:
            continue
        this_form = project.fields[variable].form
        repeating_form = project.is_repeating(event, this_form) and event not in project.repeating_events
        repeating_event = event in project.repeating_events
        number = row_instance if row_instance is not None else 1
        if has_repeating and number != current_instance and ((repeating_form and this_form == form) or repeating_event):
            continue
        if not repeating_form and not repeating_event and number > 1:
            continue
        if checkbox(variable):
            element.setdefault(variable, []).append(value)
        else:
            element[variable] = value
    own: dict[str, str] = {}
    for name in wanted:
        info = project.fields[name]
        if checkbox(name):
            for code in info.choices:
                own[checkbox_input_name(name, code)] = code if code in element.get(name, []) else ""
        else:
            own[name] = _display(project, name, element.get(name, ""))
    page.undecided = _inputs_value_tags_fill(project, rows, event, form, current_instance, own)
    return {"form": own}


def _repeating_instance_inputs(project: BrowserProject, record: Mapping[str, Any], inputs: Inputs, registry: dict[tuple[str, str, int, str], bool],
                               event: str, codes: set[str], checkbox: Callable[[str], bool]) -> None:
    # repeating instances of the page's own event (DataEntry::addHiddenFieldsRepeatingInstances)
    instances = record.get("instances") or {}

    def stored_instance_value(target_event: str, instrument: str, number: int, name: str) -> Any:
        source = instances.get(target_event, {}).get(instrument, {})
        entry = source.get(number) if number in source else source.get(str(number))
        return entry.get(name) if entry is not None else None

    for target_event, instrument, number, name in registry:
        if target_event != event:
            continue
        value = stored_instance_value(target_event, instrument, number, name)
        if name not in project.fields:
            inputs["form"][f"{name}____I{number}"] = ""
            continue
        if checkbox(name):
            target_instances = instances.get(target_event, {}).get(instrument, {})
            exists = number in target_instances or str(number) in target_instances
            checked = value if isinstance(value, list) else []
            for code in list(project.fields[name].choices) + (sorted(codes) if exists else []):
                inputs["form"][checkbox_input_name(name, code, f"____I{number}")] = code if code in checked else ""
        else:
            inputs["form"][f"{name}____I{number}"] = _display(project, name, "" if value is None else str(value))


def _other_event_inputs(project: BrowserProject, rows: list[tuple[str, str, str, int | None]], inputs: Inputs,
                        event_fields: dict[str, list[str]], registry: dict[tuple[str, str, int, str], bool], event: str,
                        checkbox: Callable[[str], bool]) -> None:
    # other events (Form::addHiddenFieldsOtherEvents)
    for other, these in event_fields.items():
        if other == event:
            continue
        data: dict[str, dict[str, Any]] = {}
        complete_names: list[str] = []
        for name in these:
            if not checkbox(name):
                data.setdefault(name, {})[""] = ""
            this_form = project.fields[name].form
            if project.is_repeating(other, this_form) and this_form + "_complete" not in complete_names:
                complete_names.append(this_form + "_complete")
        for row_event, variable, value, row_instance in rows:
            if row_event != other or value == "" or not (variable in these or variable in complete_names):
                continue
            key = "" if row_instance is None else row_instance
            if variable in project.fields and not checkbox(variable):
                data.setdefault(variable, {})[key] = value
            elif variable in project.fields:
                data.setdefault(variable, {}).setdefault(key, []).append(value)
            else:
                data.setdefault(variable, {})[key] = value
        for complete_name in complete_names:
            this_form = complete_name[: -len("_complete")]
            if not isinstance(data.get(complete_name), dict):
                continue
            for name in project.form_fields(this_form):
                if name not in data or checkbox(name):
                    continue
                for number in data[complete_name]:
                    data[name].setdefault(number, "")
        html_form = "form__" + other
        values: dict[str, str] = {}
        repeating_event = other in project.repeating_events
        for name in these:
            this_form = project.fields[name].form
            repeating_form = False if repeating_event else project.is_repeating(other, this_form)
            instrument = this_form if repeating_form else ""
            if not checkbox(name):
                for number, value in list(data.get(name, {}).items()):
                    if number == "" and (repeating_form or repeating_event):
                        number = 1
                    if isinstance(number, int):
                        registry.pop((other, instrument, number, name), None)
                    if not repeating_event and not repeating_form and number != "":
                        continue
                    suffix = f"____I{number}" if isinstance(number, int) and (repeating_form or repeating_event) else ""
                    values[name + suffix] = _display(project, name, value)
            else:
                option_codes = list(project.fields[name].choices)
                if name not in data:
                    for code in option_codes:
                        values[checkbox_input_name(name, code)] = ""
                else:
                    for number, checked in data[name].items():
                        if isinstance(number, int):
                            registry.pop((other, instrument, number, name), None)
                        suffix = f"____I{number}" if isinstance(number, int) and (number > 1 or repeating_form or repeating_event) else ""
                        for code in option_codes:
                            values[checkbox_input_name(name, code, suffix)] = code if code in checked else ""
        for target_event, instrument, number, name in list(registry):
            if target_event != other:
                continue
            if name not in project.fields:
                suffix = f"____I{number}" if isinstance(number, int) else ""
                values.setdefault(name + suffix, "")
                continue
            repeating_form = False if repeating_event else project.is_repeating(other, project.fields[name].form)
            suffix = f"____I{number}" if repeating_form or repeating_event else ""
            if not checkbox(name):
                values.setdefault(name + suffix, "")
            else:
                for code in project.fields[name].choices:
                    values.setdefault(checkbox_input_name(name, code, suffix), "")
        inputs[html_form] = values


def build_page(project: BrowserProject, record: Mapping[str, Any], event: str, form: str, instance: int | None, *, today: str | None = None,
               now: str | None = None, smart: Mapping[str, str] | None = None, record_name: str | None = None) -> BrowserPage:
    """The page REDCap would render for ``record`` at ``event``, ``form`` and ``instance`` (None when the form does not repeat). ``record_name``: the record id,
    which REDCap saves in the first event (a page of the form that holds the id field shows it)."""
    model = project.model
    codes = set(model.missing_codes)
    current_instance = instance or 1
    saved: dict[tuple[str, str], list[int]] = {}
    for saved_event, forms in (record.get("instances") or {}).items():
        for saved_form, numbered in forms.items():
            saved[(saved_event, saved_form)] = sorted(int(number) for number in numbered)
    page = BrowserPage(
        event=event, form=form, instance=current_instance, inputs={}, fields=project.browser_fields,
        repeating_forms=project.repeating_forms, repeating_events=project.repeating_events, events_of_form=project.events_of_form,
        missing_codes=codes, smart=smart, saved_instances=saved, today=today, now=now, longitudinal=bool(project.model.events),
    )
    texts = project.logic_texts(form)
    registry, referenced = _register_references(project, page, texts, event, form, instance, current_instance, smart)
    event_fields = _other_event_fields(project, instance)

    rows = _rows(project, record, record_name)

    def checkbox(name: str) -> bool:
        return name in project.fields and project.fields[name].type == "checkbox"

    inputs = _own_event_inputs(project, page, rows, event, form, current_instance, texts, referenced, checkbox)

    _repeating_instance_inputs(project, record, inputs, registry, event, codes, checkbox)
    _other_event_inputs(project, rows, inputs, event_fields, registry, event, checkbox)
    page.inputs = inputs
    return page


def evaluate_page(project: BrowserProject, page: BrowserPage) -> list[dict[str, Any]]:
    """What the page does on load: its calculations in page order, each result written into its field (later logic reads it), then its
    branching. One entry per field: ``{"field", "kind", "status", ...}`` with ``shown`` (branching) or ``value`` (calculation)."""
    results: list[dict[str, Any]] = []
    page.undecided = set(page.undecided or ())   # inputs a value tag fills (build_page), then the calculations declined below
    for field, kind, text in project.logic_texts(page.form):
        if kind == "branching":
            continue
        page.mode = "calculation"
        outcome = evaluate(text, page)
        value = stored(outcome, calculated_field=(kind == "calc"))
        if outcome.status == "ok" and field in page.inputs.get("form", {}):
            page.inputs["form"][field] = value or ""
        elif outcome.status == "unknown":
            page.undecided.add(field)
        results.append({"field": field, "kind": kind, "status": outcome.status, "value": value, "reason": outcome.reason})
    for field, kind, text in project.logic_texts(page.form):
        if kind != "branching":
            continue
        page.mode = "branching"
        outcome = evaluate(text, page)
        results.append({"field": field, "kind": kind, "status": outcome.status, "shown": shown(outcome), "reason": outcome.reason})
    return results


class _PipedSmartVariables(dict):
    """The piped smart variables of a page, plus the ones that carry an argument and are built from the page: ``[form-url:<instrument>]``,
    which REDCap writes as ``<base url>redcap_v<version>/DataEntry/index.php?pid=..&page=..&id=..&event_id=..&instance=..`` (checked against REDCap)."""

    def __init__(self, values: Mapping[str, str], record: str, instance: int | None, form: str = "", in_repeating_event: bool = False) -> None:
        super().__init__(values)
        self._record, self._instance, self._form, self._in_repeating_event = record, instance, form, in_repeating_event

    def _form_url(self, name: str) -> str | None:
        if not name.startswith("form-url:"):
            return None
        base, version, pid, event_id = (dict.get(self, key, "") for key in ("redcap-base-url", "redcap-version", "project-id", "event-id"))
        if not (base and version and pid and event_id):
            return None

        def strip(text: str) -> str:
            return text.strip("'")

        target = name[len("form-url:"):]
        # the page's instance is kept for the instrument that repeats on it and in a repeating event; any other instrument is its first instance
        number = self._instance if self._instance is not None and (self._in_repeating_event or target == self._form) else 1
        return f"'{strip(base)}redcap_v{strip(version)}/DataEntry/index.php?pid={pid}&page={target}&id={self._record}&event_id={event_id}&instance={number}'"

    def __contains__(self, name: object) -> bool:
        return dict.__contains__(self, name) or (isinstance(name, str) and self._form_url(name) is not None)

    def __getitem__(self, name: str) -> str:
        if not dict.__contains__(self, name):
            built = self._form_url(name)
            if built is not None:
                return built
        return dict.__getitem__(self, name)

    def get(self, name: str, default: Any = None) -> Any:
        if dict.__contains__(self, name):
            return dict.get(self, name, default)
        built = self._form_url(name) if isinstance(name, str) else None
        return built if built is not None else default


#: the environment smart variables REDCap pipes as numbers; every other one is text, quoted
NUMERIC_ENVIRONMENT = frozenset({"project-id", "event-id", "is-form", "is-survey", "event-number"})


def piped_environment(environment: Mapping[str, str] | None) -> dict[str, str]:
    """``environment`` as the page holds it: plain values (``{"user-name": "alice", "project-id": "12"}``) become the text REDCap pipes, a text
    quoted (``'alice'``) and a number bare (``12``). The one conversion for the engine's constructor values and for each call's, so both are
    written plain; a value already quoted would be quoted twice, so callers pass plain values only."""
    return {name: value if name in NUMERIC_ENVIRONMENT else "'" + value + "'" for name, value in (environment or {}).items()}


def piped_smart(project: BrowserProject, record_name: str, event: str, form: str, instance: int | None, saved: Mapping[tuple[str, str], list[int]],
                environment: Mapping[str, str] | None = None) -> Mapping[str, str]:
    """The smart variables REDCap's server pipes into logic before the page runs, as the text it substitutes (a string quoted, a number
    bare). What depends on where REDCap runs (``user-name``, ``project-id``, ``redcap-version``, ``is-form``, ``is-survey``,
    ``record-dag-name``, ``event-id``) comes from ``environment`` as already written (``'unit-test-user'``, ``1``: ``piped_environment`` makes
    these from plain values); a name neither side
    knows is left out, and the module then declines the logic that uses it."""
    model = project.model
    events = model.events
    names = [candidate.id for candidate in events]
    known_event = not events or event in names  # an event the project does not have is not one REDCap would pipe for
    if event in names:
        here = events[names.index(event)]
        same_arm = [candidate.id for candidate in events if candidate.arm == here.arm]
    else:  # a project without events has the one event REDCap calls event_1_arm_1 (label "Event 1", arm 1 "Arm 1")
        here = EventInfo(id=event) if events else model.classic_event()
        same_arm = [here.id]
    key = (event, "" if event in project.repeating_events else form)
    numbers = saved.get(key, []) if instance is not None else []

    def quote(text: str) -> str:
        return "'" + text + "'"

    def neighbour_name(name: str) -> str:
        found = neighbour_event(model, here, name) if known_event else None   # an event the project does not have has none (its names are left out below)
        return quote(found.id) if found else "''"

    def neighbour_label(name: str) -> str:
        found = neighbour_event(model, here, name) if known_event else None
        return quote(event_label_of(found)) if found else "''"

    result: dict[str, str] = {
        "event-name": quote(here.id), "event-label": quote(event_label_of(here)), "arm-label": quote(here.arm_name), "arm-number": quote(here.arm),
        "record-name": quote(record_name), "instrument-name": quote(form), "instrument-label": quote(model.form_labels.get(form, form)),
        **{name: neighbour_name(name) for name in ("first-event-name", "last-event-name", "previous-event-name", "next-event-name")},
        "current-instance": quote(str(instance)) if instance is not None else "''",
        "first-instance": quote(str(min(numbers))) if numbers else "'1'", "last-instance": quote(str(max(numbers))) if numbers else "'1'",
        # Piping.php 1428-1450: a repeating form or event's highest saved instance plus one (2 when none is saved: ``$newInstance`` starts at 1), nothing where it does not repeat
        "new-instance": quote(str(max(numbers) + 1 if numbers else 2)) if instance is not None else "''",
        "previous-instance": quote(str(instance - 1)) if instance is not None and instance - 1 in numbers else "''",   # the number before, when that instance exists
        "next-instance": quote(str(instance + 1)) if instance is not None and instance + 1 in numbers else "''",
        **{name: neighbour_label(name) for name in ("first-event-label", "last-event-label", "previous-event-label", "next-event-label")},
        "arm-name": "[arm-name]", "is-instance": "[is-instance]",
        **{name: f"[{name}]" for name in project.unrecognised_smart},
    }
    if known_event and here.id in same_arm:
        result["event-number"] = str(same_arm.index(here.id) + 1)   # the position within its arm (1 in a project without events)
    if not known_event:
        # an event the project does not have has no arm, number, label or neighbours: what would be made up from its name is left out, so logic using it is unknown
        for name in ("event-name", "event-label", "arm-label", "arm-number", "first-event-name", "last-event-name", "previous-event-name", "next-event-name",
                     "first-event-label", "last-event-label", "previous-event-label", "next-event-label"):
            result.pop(name, None)
    for name, text in SESSION_DEFAULTS.items():
        result[name] = text if name in ("is-form", "is-survey") else "'" + text + "'"
    result.update(environment or {})
    return _PipedSmartVariables(result, record_name, instance, form, event in project.repeating_events)
