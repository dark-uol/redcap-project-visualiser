"""What-if visibility: given values for some fields, decide which fields and forms are shown, hidden or unknown.

A port of ``evaluateVisibility`` and its helpers in ``src/lib/whatIf.ts``, plus the parts of ``buildModel`` in
``src/lib/graph.ts`` that it needs (the field table, the implicit ``<form>_complete`` fields and the form display
rule nodes). Pure standard library.
"""

from __future__ import annotations

import re
from functools import cached_property, lru_cache
from dataclasses import dataclass, field as dataclass_field
from typing import Any, Literal
from collections.abc import Callable, Mapping, Sequence, Set

from .logic import calculation_refusal, references_unknown_event, LogicFieldRef, LogicLookup, PhpError, evaluate_calculation, evaluate_condition, evaluate_value, is_space, piped_text_expression
from .wire import ParsedOdmJson

#: The key of the values bucket that applies in every event.
ANY_EVENT = ""
MAX_ROUNDS = 50
#: What REDCap calls the one event of a project that has none (a classic project).
CLASSIC_EVENT_NAME = "event_1_arm_1"

WhatIfValue = str | list[str]
VisibilityState = Literal["shown", "hidden", "unknown"]
VisibilityMode = Literal["form", "survey"]


def _checked_codes(value: WhatIfValue | None) -> list[str]:
    if isinstance(value, list):
        return value
    if value is None:
        return []
    return [_js_strip(code) for code in str(value).split(",")]


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------


@dataclass
class FieldInfo:
    variable: str
    type: str
    form: str
    branching: str = ""
    annotation: str = ""
    synthetic: bool = False
    #: The calculation of a calculated field ('' for any other).
    calc: str = ""
    #: The text validation type ('number', 'integer', 'date_dmy', ...; '' for none). Numeric ones make REDCap read a blank as NaN.
    validation: str = ""
    #: The codes of a multiple choice field, as written.
    choices: list[str] = dataclass_field(default_factory=list)
    #: The label of each choice, by code (piping writes labels, not codes).
    labels: dict[str, str] = dataclass_field(default_factory=dict)


@dataclass
class FormNode:
    form: str
    logic: list[str] = dataclass_field(default_factory=list)
    #: Per rule, the unique event names it applies the form in (empty = all events).
    logic_events: list[list[str]] = dataclass_field(default_factory=list)


@dataclass
class EventInfo:
    id: str
    label: str = ""
    arm: str = ""
    arm_name: str = ""
    forms: list[str] = dataclass_field(default_factory=list)
    #: A repeating event: every form in it repeats together, one instance per repetition of the event.
    repeating: bool = False


@dataclass
class Model:
    fields: dict[str, FieldInfo]
    form_nodes: dict[str, FormNode]
    events: list[EventInfo]
    #: Forms whose definition says they repeat (``FormDef Repeating``).
    repeating_forms: set[str] = dataclass_field(default_factory=set)
    #: ``(form, event)`` pairs named as repeating instruments.
    repeating_instruments: list[tuple[str, str]] = dataclass_field(default_factory=list)
    #: The label of each form, for ``[instrument-label]``.
    form_labels: dict[str, str] = dataclass_field(default_factory=dict)
    #: The project's missing data codes (``NA``, ``NI`` ...).
    missing_codes: set[str] = dataclass_field(default_factory=set)
    #: The label of each missing data code (``{'NA': 'Not applicable'}``), which piping writes in place of the code.
    missing_labels: dict[str, str] = dataclass_field(default_factory=dict)

    @cached_property
    def _events_by_id(self) -> dict[str, EventInfo]:
        result: dict[str, EventInfo] = {}
        for candidate in self.events:
            result.setdefault(candidate.id, candidate)
        return result

    def event(self, event_id: str | None) -> EventInfo | None:
        if event_id is None:
            return None
        return self._events_by_id.get(event_id)

    def viewed_event(self, event_id: str | None) -> EventInfo | None:
        """The event a record is viewed in, as REDCap knows it. A project without events is, to REDCap, one event: ``event_1_arm_1``
        (label ``Event 1``, arm 1 ``Arm 1``, holding every form), so it answers for no event, ``""`` and its own name."""
        found = self.event(event_id)
        if found is None and self.is_classic_event(event_id, allow_none=True):
            return self.classic_event()
        return found

    def is_classic_event(self, event_id: str | None, allow_none: bool = False) -> bool:
        """Whether ``event_id`` names the one event of a project without events: ``""`` and ``event_1_arm_1`` do, and ``None`` (no event given) too
        when ``allow_none``. Always false for a project that has events."""
        return not self.events and (event_id in ("", CLASSIC_EVENT_NAME) or (allow_none and event_id is None))

    def events_or_classic(self) -> list[EventInfo]:
        """The project's events; a project without events has the one event REDCap calls ``event_1_arm_1``."""
        return list(self.events) or [self.classic_event()]

    @property
    def primary_key(self) -> str:
        """The record identifier: the project's first field."""
        return next(iter(self.fields), "")

    @cached_property
    def _classic_event(self) -> EventInfo:
        forms: list[str] = []
        for info in self.fields.values():
            if info.form and info.form not in forms:
                forms.append(info.form)
        return EventInfo(id=CLASSIC_EVENT_NAME, label="Event 1", arm="1", arm_name="Arm 1", forms=forms)

    def classic_event(self) -> EventInfo:
        return self._classic_event

    def has_repeating(self) -> bool:
        """``$Proj->hasRepeatingFormsEvents()``: some form or event of the project repeats."""
        return bool(self.repeating_forms or self.repeating_instruments or any(event.repeating for event in self.events))

    def repeats(self, form_id: str, event_id: str | None) -> bool:
        """Does ``form_id`` repeat in ``event_id`` (None: in some event)?

        A repeating event repeats all its forms. Otherwise, when the form is named as a repeating instrument anywhere, the
        (form, event) pair decides; else the form definition's own flag does. This is the same rule as ``isRepeatingInstance``
        in ``src/lib/graph.ts``, and checked against REDCap (python/tests/redcap_vectors.json).
        """
        event = self.event(event_id)
        if event is not None and event.repeating:
            return True
        named_in = [event_name for (form, event_name) in self.repeating_instruments if form == form_id]
        if named_in:
            # a project without events has the one event, which every spelling of "no event" names
            return event_id is None or event_id in named_in or self.is_classic_event(event_id)
        return form_id in self.repeating_forms


def build_model(parsed: ParsedOdmJson) -> Model:
    """Build the model from the ``ParsedODM`` the TypeScript parser produces (as JSON)."""
    fields: dict[str, FieldInfo] = {}
    for item in parsed.get("fields", []):
        fields[item["variable"]] = FieldInfo(
            variable=item["variable"],
            type=item.get("type", ""),
            form=item.get("form", ""),
            branching=item.get("branching", "") or "",
            annotation=item.get("annotation", "") or "",
            synthetic=bool(item.get("synthetic", False)),
            calc=item.get("calc", "") or "",
            validation=item.get("validation", "") or "",
            choices=[str(choice["code"] if isinstance(choice, Mapping) else choice) for choice in (item.get("choices") or [])],
            labels={str(choice["code"]): str(choice["label"]) for choice in (item.get("choices") or []) if isinstance(choice, Mapping) and "label" in choice},
        )
    # <form>_complete status pseudo-fields are valid references but not ItemDefs
    for form in parsed.get("forms", []):
        variable = form["id"] + "_complete"
        if variable not in fields:
            fields[variable] = FieldInfo(variable=variable, type="form_status", form=form["id"], synthetic=True)

    form_nodes: dict[str, FormNode] = {}
    for rule in parsed.get("formLogic", []) or []:
        for form_id in rule["forms"]:
            node_id = "form:" + form_id
            node = form_nodes.get(node_id)
            if node is None:
                node = FormNode(form=form_id)
                form_nodes[node_id] = node
            node.logic.append(rule["logic"])
            node.logic_events.append([entry["event"] for entry in (rule.get("formEvents") or []) if entry["form"] == form_id])

    events = [
        EventInfo(
            id=item["id"],
            label=item.get("label", ""),
            arm=item.get("arm", ""),
            arm_name=item.get("armName", ""),
            forms=list(item.get("forms", [])),
            repeating=bool(item.get("repeating", False)),
        )
        for item in (parsed.get("events") or [])
    ]
    return Model(
        fields=fields,
        form_nodes=form_nodes,
        events=events,
        repeating_forms={form["id"] for form in parsed.get("forms", []) if form.get("repeating")},
        repeating_instruments=[(item["form"], item.get("event", "")) for item in (parsed.get("repeatingInstruments") or [])],
        form_labels={form["id"]: form.get("label", form["id"]) or form["id"] for form in parsed.get("forms", [])},
        missing_codes={str(code) for code in (parsed.get("missingDataCodes") or [])},
        missing_labels={str(code): str(label) for code, label in (parsed.get("missingDataLabels") or {}).items()},
    )


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MissingInput:
    """A value the evaluation needs but does not have: the variable, the event it lives in (None when no event is chosen) and,
    for a repeating form, the instance."""

    variable: str
    event: str | None
    instance: int | None = None


@dataclass
class VisibilityInfo:
    state: VisibilityState
    #: Short human-readable reasons, e.g. 'branching logic false', '@HIDDEN-SURVEY', 'form hidden by form display logic'.
    reasons: list[str] = dataclass_field(default_factory=list)
    #: Values needed to decide, deduplicated by variable and event, in order of first appearance.
    missing: list[MissingInput] = dataclass_field(default_factory=list)

    def same_as(self, other: VisibilityInfo) -> bool:
        return self.state == other.state and self.reasons == other.reasons and self.missing == other.missing


@dataclass
class Context:
    #: Values by event id. The key '' (ANY_EVENT) holds values that apply in every event; an event's own value wins over ''.
    values: Mapping[str, Mapping[str, WhatIfValue]]
    mode: VisibilityMode = "form"
    #: Unique event name the record is viewed in, or None when not chosen.
    event: str | None = None
    #: The date ``"today"`` means in logic, as ``YYYY-MM-DD``. None: the system clock's local date, so set it when results must be reproducible.
    today: str | None = None
    #: The moment ``@NOW`` means (``YYYY-MM-DD HH:MM:SS``); without it only ``@TODAY`` and date-only fields can be filled.
    now: str | None = None
    #: Values of repeating forms: event id ('' for every event / no events) -> form id -> instance number -> variable -> value.
    #: An instance listed here exists (even with no values); one not listed does not, and reads as blank. A repeating form
    #: with no entry at all is read from ``values`` as before, so a context without instances behaves exactly as it always did.
    #: Instance numbers may be ints or digit strings (JSON keys).
    instances: Mapping[str, Mapping[str, Mapping[Any, Mapping[str, WhatIfValue]]]] = dataclass_field(default_factory=dict)
    #: Work out the value of a calculated field, or of a field with a top-level ``@DEFAULT``, when none is set, instead of leaving it
    #: unknown. For exploring a project. Off, a value is only what was set: exported data already holds the stored calculations and
    #: defaults, and deriving them for cells that are missing would invent data.
    derive: bool = False
    #: ``values`` and ``instances`` are the whole record as REDCap stores it (what an export holds), and logic is read the way REDCap's
    #: server reads it: a value nobody set is blank, not unknown; a field hidden by branching logic keeps its stored value; which row a
    #: reference reads (plain event row, repeating instance, an event with no data) follows ``LogicTester``. Off (the default) is for
    #: exploring: a value nobody set is unknown.
    complete: bool = False
    #: The record's name, for ``[record-name]``.
    record: str | None = None
    #: Form display logic's "keep forms that have data" setting (REDCap's ``hide_filled_forms`` off): a form whose status is not blank
    #: stays available whatever the rules say.
    fdl_keep_filled: bool = False
    _numbered: dict[tuple[str, str], dict[int, Mapping[str, WhatIfValue]]] = dataclass_field(init=False, repr=False, compare=False, default_factory=dict)

    def __post_init__(self) -> None:
        for event, forms in self.instances.items():
            for form, numbered in forms.items():
                self._numbered[(event, form)] = {int(number): data for number, data in numbered.items()}

    def instances_of(self, event: str | None, form: str) -> dict[int, Mapping[str, WhatIfValue]] | None:
        """The numbered instances of ``form`` in ``event``, or None when the context holds none for it (the event's own entry wins over '')."""
        found = self._numbered.get((ANY_EVENT if event is None else event, form)) or self._numbered.get((ANY_EVENT, form))
        return found or None

    @property
    def numbered_instances(self) -> Mapping[tuple[str, str], Mapping[int, Mapping[str, WhatIfValue]]]:
        """The numbered instance rows indexed by event and form."""
        return self._numbered

    def value_of(self, event: str | None, key: str) -> WhatIfValue | None:
        """The value in ``event``, falling back to the value for every event when it is not set."""
        if event is not None:
            value = self.values.get(event, {}).get(key)
            if value is not None:
                return value
        return self.values.get(ANY_EVENT, {}).get(key)

    def stored_in_instance(self, event: str | None, form: str, number: int, variable: str) -> WhatIfValue | None:
        """The value saved for ``variable`` in instance ``number`` of a repeating form (None when the instance or the value is not there)."""
        return (self.instances_of(event, form) or {}).get(number, {}).get(variable)


def is_worked_per_instance(model: Model, context: Context, form: str) -> bool:
    """Whether the fields of ``form`` are worked out one instance at a time in ``context.event``: the form repeats there and the context
    holds instances of it (exploring) or is the whole record (``complete``, where an instance 1 is always there)."""
    return model.repeats(form, context.event) and bool(context.instances_of(context.event, form) or context.complete)


def cell_key(variable: str, instance: int | None) -> str:
    """The key of a result: the variable, plus ``#<instance>`` for a field of a repeating form with instances in the context."""
    return variable if instance is None else variable + "#" + str(instance)


@dataclass(frozen=True)
class Cell:
    """Where logic is being evaluated: an instance of a repeating form. Unqualified references to that form's fields mean this instance."""

    form: str
    instance: int


# ---------------------------------------------------------------------------
# Action tags
# ---------------------------------------------------------------------------


def split_top_level(text: str) -> list[str]:
    """Split ``text`` at top-level commas, honouring quotes and nested parentheses."""
    parts: list[str] = []
    depth = 0
    quote = ""
    current = ""
    index = 0
    while index < len(text):
        character = text[index]
        if quote:
            current += character
            if character == "\\" and index + 1 < len(text):
                index += 1
                current += text[index]
            elif character == quote:
                quote = ""
            index += 1
            continue
        if character in "\"'":
            quote = character
            current += character
            index += 1
            continue
        if character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
        if character == "," and depth == 0:
            parts.append(current)
            current = ""
            index += 1
            continue
        current += character
        index += 1
    parts.append(current)
    return parts


_JOINER = re.compile(r"(?:and|or)\b|&&|\|\|", re.IGNORECASE)
_BEFORE_WORD_JOINER = " \t\n\r\f\v)]'\""


def split_logic_parts(text: str) -> list[tuple[str, str]]:
    """``text`` split at its top-level ``and`` / ``or`` (outside brackets, parentheses and quotes) as ``(joiner, operand)`` pairs, the joiner as
    written ("" for the first). Identical to TypeScript's ``splitLogicParts``, so the browser can match the parts by text. Text with no
    top-level joiner is a single part."""
    parts: list[tuple[str, str]] = []
    depth = 0
    quote = ""
    start = 0
    joiner = ""
    index = 0
    while index < len(text):
        character = text[index]
        if quote:
            if character == "\\":
                index += 1
            elif character == quote:
                quote = ""
            index += 1
            continue
        if character in "\"'":
            quote = character
        elif character in "([":
            depth += 1
        elif character in ")]":
            depth = max(0, depth - 1)
        elif depth == 0:
            symbolic = character in "&|"
            word_allowed = index > 0 and text[index - 1] in _BEFORE_WORD_JOINER
            match = _JOINER.match(text, index) if symbolic or word_allowed else None
            if match:
                before = text[start:index].strip()
                if before:
                    parts.append((joiner, before))
                joiner = match.group(0)
                start = index + len(joiner)
                index = start
                continue
        index += 1
    rest = text[start:].strip()
    if rest:
        parts.append((joiner, rest))
    return parts


def _matching_parenthesis(text: str, open_index: int) -> int:
    """Index of the ``)`` matching the ``(`` at ``open_index``, skipping quoted strings; -1 when unbalanced."""
    depth = 0
    quote = ""
    index = open_index
    while index < len(text):
        character = text[index]
        if quote:
            if character == "\\":
                index += 1
            elif character == quote:
                quote = ""
        elif character in "\"'":
            quote = character
        elif character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return -1


matching_parenthesis = _matching_parenthesis


_TAG_CHARACTERS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")


def _js_strip(text: str) -> str:
    start, end = 0, len(text)
    while start < end and is_space(text[start]):
        start += 1
    while end > start and is_space(text[end - 1]):
        end -= 1
    return text[start:end]


@dataclass(frozen=True)
class _Tag:
    name: str
    #: The tag as written, when it stands alone between spaces, tabs or line breaks (REDCap's ``@HIDDEN`` check splits the annotation on
    #: spaces and compares whole, case-sensitive words); '' otherwise.
    word: str = ""


@dataclass(frozen=True)
class _If:
    condition: str
    then_text: str
    else_text: str


@lru_cache(maxsize=4096)
def parse_action_tags(annotation: str) -> tuple[_Tag | _If, ...]:
    """The tags (upper-cased names) and ``@IF(...)`` constructs in an annotation. Cached, so the result is immutable (a tuple of frozen items)."""
    items: list[_Tag | _If] = []
    position = 0
    while True:
        at = annotation.find("@", position)
        if at < 0:
            return tuple(items)
        end = at + 1
        while end < len(annotation) and annotation[end] in _TAG_CHARACTERS:
            end += 1
        if end == at + 1:  # an '@' not followed by a tag name matches nothing
            position = at + 1
            continue
        name = annotation[at + 1 : end].upper()
        position = end
        if name == "IF":
            open_index = end
            while open_index < len(annotation) and is_space(annotation[open_index]):
                open_index += 1
            if open_index < len(annotation) and annotation[open_index] == "(":
                close = _matching_parenthesis(annotation, open_index)
                if close >= 0:
                    parts = split_top_level(annotation[open_index + 1 : close])
                    items.append(
                        _If(
                            condition=parts[0] if parts else "",
                            then_text=_js_strip(parts[1]) if len(parts) > 1 else "",
                            else_text=_js_strip(",".join(parts[2:])),
                        )
                    )
                    position = close + 1
                    continue
        before = annotation[at - 1] if at > 0 else " "
        after = annotation[end] if end < len(annotation) else " "
        items.append(_Tag(name, annotation[at:end] if before in " \r\n\t" and after in " \r\n\t" else ""))


@dataclass
class _Contribution:
    state: VisibilityState
    reasons: list[str]
    missing: list[MissingInput]


@dataclass
class _Tracked:
    result: bool | None
    missing: list[MissingInput]


#: Judges a condition. The second argument is where it is evaluated: an instance of a repeating form, or None.
Evaluate = Callable[..., _Tracked]


def _unique_inputs(inputs: list[MissingInput]) -> list[MissingInput]:
    seen: set[MissingInput] = set()
    unique: list[MissingInput] = []
    for item in inputs:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


def _combine(parts: list[_Contribution]) -> _Contribution:
    reasons = [reason for part in parts for reason in part.reasons]
    missing = _unique_inputs([item for part in parts for item in part.missing])
    if any(part.state == "hidden" for part in parts):
        state = "hidden"
    elif any(part.state == "unknown" for part in parts):
        state = "unknown"
    else:
        state = "shown"
    return _Contribution(state, reasons, missing)


def _tag_contribution(annotation: str, mode: VisibilityMode, evaluate: Evaluate, cell: Cell | None, form: str | None = None) -> _Contribution:
    """``form`` is the field's form: REDCap resolves ``@IF`` with the page's form (``Form::replaceIfActionTag``), so ``[instrument-name]`` and ``[first-instance]`` read it."""
    parts: list[_Contribution] = []
    for item in parse_action_tags(annotation):
        if isinstance(item, _Tag):
            hides = item.word == "@HIDDEN" or (item.word == "@HIDDEN-SURVEY" and mode == "survey") or (item.word == "@HIDDEN-FORM" and mode == "form")
            parts.append(_Contribution("hidden" if hides else "shown", ["@" + item.name] if hides else [], []))
            continue
        condition = evaluate(item.condition, cell, form)
        if condition.result is True:
            parts.append(_tag_contribution(item.then_text, mode, evaluate, cell, form))
        elif condition.result is False:
            parts.append(_tag_contribution(item.else_text, mode, evaluate, cell, form))
        else:
            when_true = _tag_contribution(item.then_text, mode, evaluate, cell, form)
            when_false = _tag_contribution(item.else_text, mode, evaluate, cell, form)
            if when_true.state == "shown" and when_false.state == "shown":
                parts.append(_Contribution("shown", [], []))
            elif when_true.state == "hidden" and when_false.state == "hidden":
                parts.append(_combine([when_true, when_false]))
            else:
                parts.append(_Contribution("unknown", ["@IF condition unknown"], condition.missing))
    return _combine(parts)


_IF_TAG = re.compile(r"@IF\s*\(")   # REDCap's own pattern is case-sensitive (``Form::replaceIfActionTag``)


def resolve_conditionals(annotation: str, evaluate: Evaluate, cell: Cell | None, form: str | None) -> tuple[str | None, list[MissingInput]]:
    """``annotation`` with every ``@IF(condition, then, else)`` replaced by the branch its condition picks, nested ones included, as REDCap's
    data entry form does before it reads any value tag (``Form::replaceIfActionTag``, ``DataEntry::renderForm``): the condition is judged with the
    page's form and instance (``form`` and ``cell``). None when a condition that matters is unknown (the branches differ), with its missing inputs;
    an ``@IF`` whose parenthesis is never closed is left as written, which is what REDCap does."""
    text = annotation
    position = 0
    while True:
        found = _IF_TAG.search(text, position)
        if found is None:
            return text, []
        close = _matching_parenthesis(text, found.end() - 1)
        if close < 0:
            position = found.end()
            continue
        parts = split_top_level(text[found.end() : close])
        then_text = _js_strip(parts[1]) if len(parts) > 1 else ""
        else_text = _js_strip(",".join(parts[2:]))
        condition = evaluate(parts[0] if parts else "", cell, form)
        if condition.result is None:
            when_true, _ignored = resolve_conditionals(then_text, evaluate, cell, form)
            when_false, _ignored = resolve_conditionals(else_text, evaluate, cell, form)
            if when_true is None or when_true != when_false:
                return None, condition.missing
            chosen: str | None = when_true
        else:
            chosen, missing = resolve_conditionals(then_text if condition.result else else_text, evaluate, cell, form)
            if chosen is None:
                return None, missing
        text = text[: found.start()] + chosen + text[close + 1 :]
        position = found.start() + len(chosen)


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


def _shown() -> VisibilityInfo:
    return VisibilityInfo("shown", [], [])


def _not_in_event() -> VisibilityInfo:
    return VisibilityInfo("hidden", ["form not used in this event"], [])


def _form_used_in_event(model: Model, form_id: str, event: str | None) -> bool:
    """False when an event is chosen and the form is not designated in it (unknown event ids are not held against the form)."""
    if event is None:
        return True
    definition = model.event(event)
    return definition is None or form_id in definition.forms


def _form_node_info(index: _ModelIndex, node_id: str, context: Context, evaluate: Evaluate, cell: Cell | None = None) -> VisibilityInfo:
    model = index.model
    node = model.form_nodes.get(node_id)
    if node is None:
        return _shown()
    if not _form_used_in_event(model, node.form, context.event):
        return _not_in_event()
    applicable: list[str] = []
    for position, logic in enumerate(node.logic):
        events = node.logic_events[position] if position < len(node.logic_events) else []
        if context.event is None or len(events) == 0 or context.event in events:
            applicable.append(logic)
    # no rule applies in this event: the form is not restricted
    if not applicable:
        return _shown()
    # REDCap keeps a form available once it has data (its status is not blank), whatever the rules say (the project default)
    if context.complete and context.fdl_keep_filled:
        form_variables = index.form_variables.get(node.form, set())  # includes <form>_complete
        row = context.values.get(context.event if context.event is not None else ANY_EVENT, {}) if cell is None else (context.instances_of(context.event, node.form) or {}).get(cell.instance, {})
        # a form with any stored value has a status (REDCap counts it as incomplete at least), a form with none is blank
        record_identifier = model.primary_key   # stored too, but not data (``Records::formHasData`` leaves it out)
        if any(name in form_variables and name != record_identifier and row[name] not in (None, "", []) for name in row):
            return _shown()
    # display logic belongs to the form, not to one of its instances: evaluated outside any instance, but with its form
    # (FormDisplayLogic::checkFormDisplayLogicRule passes it, so [instrument-name] is the form the rule is on)
    results = [evaluate(logic, cell, node.form) for logic in applicable]
    if any(result.result is True for result in results):
        return _shown()
    if all(result.result is False for result in results):
        return VisibilityInfo("hidden", ["form hidden by form display logic"], [])
    return VisibilityInfo(
        "unknown",
        ["form display logic unknown"],
        _unique_inputs([item for result in results if result.result is None for item in result.missing]),
    )


def _field_outcome(
    model: Model,
    field: FieldInfo,
    context: Context,
    evaluate: Evaluate,
    form_states: dict[str, VisibilityInfo],
    instance: int | None = None,
) -> tuple[VisibilityInfo, bool]:
    """The field's visibility (in ``instance`` of its repeating form, when given), and whether it is blank (hidden by branching
    logic or a hidden form, so it cannot hold an answer).

    Action-tag hiding keeps the value: @HIDDEN fields often carry @DEFAULT or calculated values.
    """
    if not _form_used_in_event(model, field.form, context.event):
        return _not_in_event(), True
    cell = None if instance is None else Cell(field.form, instance)
    parts: list[_Contribution] = []
    form_key = "form:" + field.form
    form_state = None
    if form_key in model.form_nodes:
        instance_key = form_key
        if instance is not None and form_key + "#" + str(instance) in form_states:
            instance_key = form_key + "#" + str(instance)
        form_state = form_states.get(instance_key)
    if form_state is not None and form_state.state != "shown":
        parts.append(_Contribution(form_state.state, list(form_state.reasons), list(form_state.missing)))
    if field.annotation:
        parts.append(_tag_contribution(field.annotation, context.mode, evaluate, cell, field.form))
    branching_false = False
    if field.branching and _js_strip(field.branching):
        result = evaluate(field.branching, cell, field.form)
        branching_false = result.result is False
        if branching_false:
            parts.append(_Contribution("hidden", ["branching logic false"], []))
        elif result.result is None:
            parts.append(_Contribution("unknown", ["branching logic unknown"], result.missing))
    # once something definitely hides the field, the undecided parts no longer matter: report only what hides it
    hidden_parts = [part for part in parts if part.state == "hidden"]
    combined = _combine(hidden_parts if hidden_parts else parts)
    info = VisibilityInfo(combined.state, _unique(combined.reasons), combined.missing)
    return info, branching_false or (form_state is not None and form_state.state == "hidden")


_NUMERIC_VALIDATIONS = re.compile(r"(?:number|float|integer|int)(?:_[0-9a-z_]+)?$")
_NUMERIC_CODE = re.compile(r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?")


def wraps_in_chk_null(field: FieldInfo | None, with_code: bool, missing_codes: Set[str] = frozenset()) -> bool:
    """Does REDCap read this field through ``chkNull`` (a blank or non-number becomes NaN)? Numeric validation, calculated, slider,
    yes/no, true/false and file fields, a multiple choice field whose codes are all numbers, and every checkbox option."""
    if field is None:
        return False
    if field.type == "checkbox":
        return with_code
    if field.type in ("calc", "slider", "yesno", "truefalse", "file"):
        return True
    if _NUMERIC_VALIDATIONS.match(field.validation or ""):
        return True
    # a missing data code that is not a number makes the whole field read as text
    return field.type in ("radio", "dropdown", "select") and bool(field.choices) and all(_NUMERIC_CODE.fullmatch(code) for code in [*missing_codes, *field.choices])


def smart_key(name: str) -> str:
    """Smart variables are set like fields, under their bracketed name, which keeps the key apart from every REDCap variable name."""
    return "[" + name + "]"


#: The session and server smart variables whose value is "nothing" when the thing does not exist: no role, no survey (the project and record of
#: a pipeline). ``record-dag-name``/``-label``/``-id`` are not here: whether a record is in a data access group, and which, is a fact about that record
#: that nothing in the project or its export says, so the caller supplies them (blank for a record in no group) and, left out, they are unknown.
#: REDCap pipes exactly these (``tests/redcap_env_vectors.json``); the identity ones (``user-name``, ``project-id``, ``redcap-version``,
#: ``event-id``, urls) differ per installation and stay the caller's.
SESSION_DEFAULTS = {
    "user-role-label": "", "user-role-name": "", "user-role-id": "", "user-dag-name": "", "user-dag-label": "", "user-dag-id": "",
    "survey-queue-url": "", "survey-link": "", "survey-title": "",
    "is-form": "0", "is-survey": "0",
    "redcap-version": "16.0.56",   # the version this engine follows (and the oracle ran)
}


def event_label_of(event: EventInfo) -> str:
    """``[event-label]``: the event's name as REDCap shows it. An ODM export writes it as ``Name (Arm N: arm name)``; piping gives just ``Name``."""
    suffix = f" (Arm {event.arm}: {event.arm_name})"
    return event.label[: -len(suffix)] if suffix.strip() != "(Arm :)" and event.label.endswith(suffix) else event.label


_EVENT_NEIGHBOUR_NAMES = frozenset(prefix + "-event-" + kind for prefix in ("first", "last", "previous", "next") for kind in ("name", "label"))
EVENT_NEIGHBOUR_NAMES = _EVENT_NEIGHBOUR_NAMES


def neighbour_event(model: Model, viewed: EventInfo, name: str) -> EventInfo | None:
    """The event ``[first-event-name]``, ``[last-event-name]``, ``[previous-event-name]`` or ``[next-event-name]`` (or the ``-label``) means from ``viewed``:
    first and last stay in the arm; previous and next walk REDCap's event list, which runs across arms (``getPrevEventId``/``getNextEventId``).
    None when there is none."""
    ordered = list(model.events) or [viewed]
    arm = [item for item in ordered if item.arm == viewed.arm]
    position = [item.id for item in ordered].index(viewed.id)
    if name.startswith("first-"):
        return arm[0]
    if name.startswith("last-"):
        return arm[-1]
    if name.startswith("previous-"):
        return ordered[position - 1] if position > 0 else None
    return ordered[position + 1] if position + 1 < len(ordered) else None


def _event_smart_value(event: EventInfo, name: str) -> str | None:
    """Smart variables that follow from the event the record is viewed in; None for any other name."""
    if name == "event-name":
        return event.id
    if name == "event-label":
        return event_label_of(event)
    if name == "arm-number":
        return event.arm
    if name == "arm-label":
        return event.arm_name
    return None


def _joined(value: WhatIfValue | None) -> str | None:
    return ",".join(value) if isinstance(value, list) else value


#: A field's cell: its variable, and the instance of its repeating form (None for a field that is not one of several).
BlankCells = set[tuple[str, int | None]]


@dataclass
class _Read:
    """What reading a field gave: its value (None: not known yet), the instance it came from, and, for a derived field whose value is
    not known, the inputs that decide it."""

    value: str | None
    instance: int | None = None
    deciding: list[MissingInput] | None = None
    #: Why a calculation gave no value (a ``DECLINED_*`` reason or the logic module's own, see ``_decline_reason``); None when it gave one or is not a calculation.
    declined: str | None = None


def target_event(ref: LogicFieldRef, base: str | None) -> str | None:
    """The event a reference reads from: its own prefix, else ``base``, the event it is being read in (None when neither)."""
    return ref.event or base


_CALCULATION_TAG = re.compile(r"@(CALCTEXT|CALCDATE)\s*\(", re.IGNORECASE)


def calculation_of(field: FieldInfo) -> tuple[str, str] | None:
    """How a field gets its value from other fields, as ``(kind, expression)``: its ``calc`` ('calc'), ``@CALCTEXT(…)`` ('calctext'), or
    ``@CALCDATE(…)`` ('calcdate', as the ``calcdate(…, 'date')`` call REDCap builds). None for any other field."""
    if field.calc.strip():
        return "calc", field.calc
    found = _CALCULATION_TAG.search(field.annotation or "")
    if found is None:
        return None
    close = _matching_parenthesis(field.annotation, found.end() - 1)
    if close < 0:
        return None
    inside = field.annotation[found.end() : close]
    if found.group(1).upper() == "CALCTEXT":
        return "calctext", inside
    validation = field.validation or ""
    datatype = "datetime_seconds" if validation.startswith("datetime_seconds") else "datetime" if validation.startswith("datetime") else "date"
    return "calcdate", _calcdate_expression(inside, datatype)


#: Why a calculation was not worked out (``VisibilityOutcome.declined``); beyond these, the logic module's own ``unsupported`` reason is passed through.
DECLINED_NO_DATA_IN_EVENT = "no-saved-data-in-event"
DECLINED_NO_BLANK_INSTANCE = "no-blank-instance"
DECLINED_REFUSED_LOGIC = "refused-logic"
DECLINED_NOT_COLLECTED = "not-collected-in-event"
DECLINED_UNKNOWN_INPUT = "unknown-input"


def _decline_reason(unsupported: list[str]) -> str:
    return unsupported[0] if unsupported else DECLINED_UNKNOWN_INPUT


def evaluate_calculated(calculation: tuple[str, str], lookup: LogicLookup, known_events: frozenset | None = None) -> tuple[str | None, list[str]]:
    """What REDCap stores for a calculated field: ``calculation`` is ``("calc" | "calctext" | "calcdate", equation)``. An equation that names an event
    the project does not have is refused by REDCap (no value), so it is left unknown."""
    if known_events is not None and references_unknown_event(calculation[1], known_events):
        return None, ["unknown-event"]
    if calculation[0] == "calc":
        return evaluate_calculation(calculation[1], lookup)
    return evaluate_value(calculation[1], lookup, calculated=True)


def _calcdate_expression(inside: str, datatype: str) -> str:
    """``calcdate(<arguments>, '<datatype>')``: REDCap appends the field's data type as the next argument (so a fourth one written
    by hand takes its place)."""
    pieces = split_top_level(inside)
    while len(pieces) < 3:
        pieces.append("'d'")
    return "calcdate({}, '{}')".format(", ".join(pieces[:3]), datatype)


_DEFAULT_TAG = re.compile(r"@DEFAULT\s*=\s*(?:'([^']+)'|\"([^\"]+)\")")   # REDCap's getValueInQuotesActionTag: quoted, not empty, case-sensitive
_IF_OPEN = re.compile(r"@IF\s*\(", re.IGNORECASE)


def _choice_labels(model: Model) -> dict[str, dict[str, str]]:
    """The labels piping writes for each choice field (yes/no and true/false have their own)."""
    result: dict[str, dict[str, str]] = {}
    for name, info in model.fields.items():
        if info.type == "yesno":
            result[name] = {"1": "Yes", "0": "No"}
        elif info.type == "truefalse":
            result[name] = {"1": "True", "0": "False"}
        elif info.type == "form_status":
            result[name] = {"0": "Incomplete", "1": "Unverified", "2": "Complete"}
        elif info.type in ("radio", "dropdown", "select", "checkbox") and info.labels:
            result[name] = dict(info.labels)
    return result


_CLOCK_TAG = re.compile(r"@(NOW|TODAY)(-SERVER|-UTC)?(?![A-Za-z0-9_-])")
_INSTANCE_TOKEN = re.compile(r"[0-9]+|(?:current|previous|next|first|last)-instance")


def clock_fill(annotation: str, validation: str, today: str | None, now: str | None) -> str | None:
    """What REDCap's page puts into a blank field tagged ``@NOW``/``@TODAY`` (``-SERVER``, ``-UTC``), as ``DataEntrySurveyCommon.js`` does with the
    clock given (checked against REDCap's own helpers: ``tests/redcap_clock_vectors.json``). None when the tag is absent or the clock too short."""
    tags = {match.group(0) for match in _CLOCK_TAG.finditer(_tags_outside_quoted_values(annotation))}
    for tag in ("@NOW-SERVER", "@NOW-UTC", "@NOW", "@TODAY-SERVER", "@TODAY-UTC", "@TODAY"):   # the page's order
        if tag in tags:
            break
    else:
        return None
    moment = now if now else None
    date = today or (moment[:10] if moment else None)
    validation_type = validation or ""

    def date_in(format_text: str, text: str) -> str:
        if "_dmy" in format_text:
            return text[8:10] + "-" + text[5:7] + "-" + text[0:4]
        if "_mdy" in format_text:
            return text[5:7] + "-" + text[8:10] + "-" + text[0:4]
        return text[:10]

    if validation_type in ("time", "time_hh_mm_ss", "time_mm_ss"):   # the page checks the format first: a time field gets the time whichever tag it has
        if moment is None:
            return None
        return {"time": moment[11:16], "time_hh_mm_ss": moment[11:19], "time_mm_ss": moment[14:19]}[validation_type]
    if tag.startswith("@TODAY"):
        return date_in(validation_type, date) if date else None
    if moment is None:
        return None
    seconds = validation_type == "" or validation_type.startswith("datetime_seconds")
    text = date_in(validation_type, moment) + " " + moment[11:19]
    if validation_type in ("date_mdy", "date_dmy", "date_ymd"):
        text = text[:10]
    elif not seconds:
        text = text[:16]
    return text


def top_level_setvalue(annotation: str) -> str | None:
    """The text of ``@SETVALUE=…`` (or ``@PREFILL``): REDCap writes its piped text into the field whenever the form is drawn.

    ``@SETVALUE`` wins when both are there (``DataEntry`` looks for it first and only then for ``@PREFILL``), and so does a tag written without
    quoted text: REDCap pipes ``''`` and writes it (it blanks the field).
    """
    for tag in ("@SETVALUE", "@PREFILL"):
        if re.search(re.escape(tag) + r"(?![A-Za-z0-9_-])", annotation or ""):
            match = re.search(re.escape(tag) + r"\s*=\s*(?:'([^']+)'|\"([^\"]+)\")", annotation)
            return "" if match is None else next(group for group in match.groups() if group is not None)
    return None


_LINE_BREAK = re.compile(r"<br(\s*)?/?>", re.IGNORECASE)


def break_tags_to_newlines(text: str) -> str:
    """REDCap's ``br2nl``: a drawn form puts real line breaks into a text field where the tag's text has ``<br>``."""
    return _LINE_BREAK.sub("\n", text)


_QUOTED_TAG_VALUE = re.compile(r"=\s*(?:'[^']*'|\"[^\"]*\")")


def _tags_outside_quoted_values(annotation: str) -> str:
    """The annotation without the quoted text of its tags: ``@DEFAULT='@TODAY'`` puts the words ``@TODAY`` into the field, it does not fill a date."""
    return _QUOTED_TAG_VALUE.sub("=", annotation or "")


def top_level_default(annotation: str) -> str | None:
    """The text of a top-level ``@DEFAULT=…`` in an action-tag annotation, or None.

    A default inside an ``@IF(…)`` is not found: it depends on a condition, and is not derived yet.
    """
    conditional: list[tuple[int, int]] = []
    position = 0
    while True:
        found = _IF_OPEN.search(annotation, position)
        if found is None:
            break
        close = _matching_parenthesis(annotation, found.end() - 1)
        if close >= 0:
            conditional.append((found.start(), close))
            position = close + 1
        else:
            position = found.end()
    for match in _DEFAULT_TAG.finditer(annotation):
        if any(start <= match.start() <= end for start, end in conditional):
            continue
        for group in match.groups():
            if group is not None:
                return group
    return None


_INSTANCE_OFFSETS = {"current-instance": 0, "previous-instance": -1, "next-instance": 1}


class _ModelIndex:
    """What the model alone decides, worked out once for an evaluation: the sets the piping reads, and the form of each field."""

    def __init__(self, model: Model) -> None:
        self.model = model
        self.checkbox_names = frozenset(name for name, info in model.fields.items() if info.type == "checkbox")
        self.piping_events = model.events_or_classic()
        self.known_event_ids = frozenset(item.id for item in self.piping_events)
        self.choice_labels = _choice_labels(model)
        self.field_names = frozenset(model.fields)
        self.has_repeating_event = any(definition.repeating for definition in model.events)
        self.form_of_field = {name: info.form for name, info in model.fields.items()}
        self.all_forms = frozenset(self.form_of_field.values())
        variables: dict[str, set[str]] = {}
        for name, info in model.fields.items():
            variables.setdefault(info.form, set()).add(name)
        self.form_variables = variables  # includes <form>_complete


class _Tracking:
    """A lookup that reads in ``base``, and the inputs it found not to be known."""

    def __init__(self, evaluator: _Evaluator, cell: Cell | None, base: str | None, form: str | None = None) -> None:
        self.evaluator = evaluator
        self.cell = cell
        self.base = base
        self.form = form
        self.recorded: list[MissingInput] = []
        #: Reading for ``@DEFAULT``/``@SETVALUE`` text (REDCap's piping), not for logic: a repeating field written with no instance, outside any
        #: instance, means its first one there.
        self.piping = False

    def replaced_by_blank_literal(self, ref: LogicFieldRef) -> bool:
        """``[x][current-instance]`` in a longitudinal project with nothing repeating: REDCap's piping puts a literal '' in its place (see ``complete_read``)."""
        return _pipes_blank_literal(self.evaluator.model, self.evaluator.context, ref)

    def chk_null(self, ref: LogicFieldRef) -> bool:
        if self.replaced_by_blank_literal(ref):
            return False   # not read from a field
        model = self.evaluator.model
        return wraps_in_chk_null(model.fields.get(ref.name), bool(ref.code), model.missing_codes)

    def missing_codes(self) -> set[str]:
        return self.evaluator.model.missing_codes

    def field(self, ref: LogicFieldRef) -> str | None:
        read = self.evaluator.lookup_field(ref, self.cell, self.base, self.piping)
        if read.value is None:
            # nobody sets a calculation: report the inputs that decide it, and the field itself only when they are not known
            if read.deciding:
                self.recorded.extend(read.deciding)
            else:
                self.recorded.append(MissingInput(ref.name, target_event(ref, self.base), read.instance))
        return read.value

    def smart(self, name: str) -> str | None:
        value = self.evaluator.lookup_smart(name, self.cell, self.form)
        if value is None:
            self.recorded.append(MissingInput(smart_key(name), None))
        return value

    def today(self) -> str | None:
        return self.evaluator.context.today

    def now(self) -> str | None:
        return self.evaluator.context.now

    def date_order(self, ref: LogicFieldRef) -> str:
        """'dmy', 'mdy' or 'ymd' from the referenced field's validation suffix; '' when unknown."""
        field = self.evaluator.model.fields.get(ref.name)
        suffix = (field.validation if field is not None else "") or ""
        order = suffix.rsplit("_", 1)[-1]
        return order if suffix.startswith("date") and order in ("dmy", "mdy", "ymd") else ""


class _Evaluator:
    """Evaluates logic and works out derived values for one model and context, given the cells treated as blank."""

    def __init__(self, index: _ModelIndex, context: Context, blank_cells: BlankCells) -> None:
        self.index = index
        self.model = index.model
        self.context = context
        self.blank_cells = blank_cells
        self.checkbox_names = index.checkbox_names
        self.piping_events = index.piping_events
        self.known_event_ids = index.known_event_ids
        self.choice_labels = index.choice_labels
        self.field_names = index.field_names
        self.derive = context.derive
        self.viewed_event = self.model.viewed_event(context.event)
        self.declined: dict[str, str] = {}
        self.derivations: dict[tuple[str, str | None], _Read] = {}
        self.in_progress: set[tuple[str, str | None]] = set()
        #: The fields ``LogicTester`` hands ``Records::getData`` for the logic being evaluated (None: no one logic, the whole record is read).
        self.fetched_fields: set[str] | None = None


    def resolve_instance(self, ref: LogicFieldRef, field: FieldInfo, target: str | None, numbered: dict[int, Any], cell: Cell | None) -> int:
        """The instance number a reference to a field of a repeating form means.

        Unqualified, or ``current-instance``: the instance being evaluated when the reference is in the same form (or in the same
        repeating event, whose forms share instance numbers); anywhere else the first instance. ``previous-instance`` and
        ``next-instance`` are that number less or plus one; ``first-instance`` and ``last-instance`` are the lowest and highest
        that exist; a number means that instance. These are assumptions about REDCap, not yet checked against its behaviour.
        """
        event = self.model.event(target)
        shares_numbering = cell is not None and target == self.context.event and (cell.form == field.form or (event is not None and event.repeating))
        current = cell.instance if cell is not None and shares_numbering else min(numbered)
        instance_spec = ref.instance
        if instance_spec == "first-instance":
            return min(numbered)
        if instance_spec == "last-instance":
            return max(numbered)
        if instance_spec == "previous-instance":
            return current - 1
        if instance_spec == "next-instance":
            return current + 1
        if instance_spec and instance_spec != "current-instance":
            return int(instance_spec)
        return current


    def piped_expression(self, text: str, event: str | None, form: str | None = None) -> str:
        """``text`` (``@DEFAULT``/``@SETVALUE`` text with ``[field]`` references in it) as an expression that builds it, as REDCap's piping reads
        each reference in ``event``: ``[field][2]`` and ``[event][field][first-instance]`` name an instance (``_piped_text_expression`` knows
        no instances), ``[event-name][field]`` and its neighbours name the event they mean, ``[field:label]`` is the label ``[field]`` already
        is, and what names no event or field stays as written. ``form`` is the form the text belongs to, which the bare ``[new-instance]`` needs."""
        def literal(segment: str) -> str:
            return '"' + segment.replace("\\", "\\\\").replace('"', '\\"') + '"'

        viewed = self.model.viewed_event(event)

        def rewrite(run_text: str, tokens: list[str]) -> list[str] | None:
            """The pieces for the one reference ``run_text`` when it needs more than plain piping, else None (the scanner pipes it as it is)."""
            changed = False
            if tokens == ["new-instance"] and form is not None:
                # Piping.php 1428-1450, stand-alone: the highest saved instance of the form plus one (1 + 1 when none is saved) where the form (or its event)
                # repeats, else nothing
                new_event = viewed.id if viewed is not None else event
                return [literal(str(max(self.saved_numbers(form, new_event), default=1) + 1) if self.model.repeats(form, new_event) else "")]
            instance = tokens[-1] if len(tokens) >= 2 and _INSTANCE_TOKEN.fullmatch(tokens[-1]) else None
            # ``[field][new-instance]``: a field REDCap knows takes the instance after the highest saved one where its form repeats (decided below)
            new_instance = len(tokens) >= 2 and tokens[-1] == "new-instance" and re.split(r"[(:]", tokens[-2])[0] in self.model.fields
            base = tokens[:-1] if instance is not None or new_instance else tokens
            # ``[field:label][2]``: Piping.php 2708 reads the instance after the whole ``field:label`` token, so the label is asked of that instance
            if base and re.fullmatch(r"[a-z][a-z0-9_]*(?:\([^()]*\))?:label", base[-1]):
                base[-1] = base[-1][: -len(":label")]
                changed = True
            if len(base) == 2 and (base[0] == "event-name" or base[0] in _EVENT_NEIGHBOUR_NAMES) and viewed is not None:
                chosen = viewed if base[0] == "event-name" else neighbour_event(self.model, viewed, base[0])
                base = ["unsupported_event" if chosen is None else chosen.id, base[1]]
                changed = True
            suffix = ""
            if new_instance:
                # Piping.php 1428-1450: ``[new-instance]`` becomes the highest saved instance of the form plus one (1 + 1 when none is saved) where the
                # form (or its event) repeats, else nothing: ``[field][]`` is what is left, and the piping that follows (Piping.php 2708) reads
                # ``[field]`` and leaves the empty brackets as text
                new_event = base[0] if len(base) == 2 else (viewed.id if viewed is not None else event)
                if len(base) == 2 and new_event not in self.known_event_ids and new_event != "unsupported_event":
                    new_event = self.piping_events[0].id
                new_form = self.model.fields[re.split(r"[(:]", base[-1])[0]].form
                if new_event != "unsupported_event" and self.model.repeats(new_form, new_event):
                    instance = str(max(self.saved_numbers(new_form, new_event), default=1) + 1)
                else:
                    suffix = literal("[]")
                changed = True
            if instance is None and not changed:
                return None
            written = "".join(f"[{token}]" for token in base)
            if instance is not None and len(base) == 2 and base[0] not in self.known_event_ids and base[0] != "unsupported_event":
                base[0] = self.piping_events[0].id   # an event the project does not have means its first
                written = "".join(f"[{token}]" for token in base)
            piece = piped_text_expression(
                written, self.known_event_ids, self.checkbox_names, self.field_names, self.model.missing_labels, self.choice_labels, self.piping_events[0].id
            )[len("concat(") : -1]
            if instance is None:
                return [piece] + ([suffix] if suffix else [])
            if re.fullmatch(r'"(?:[^"\\]|\\.)*"', piece):
                return [literal(run_text)]   # names no field: left as written
            name = base[-1].split("(")[0].split(":")[0]
            return [re.sub(rf"(\[{re.escape(name)}(?:\([^()\]]*\))?\])", lambda found: found.group(1) + f"[{instance}]", piece)]

        return piped_text_expression(text, self.known_event_ids, self.checkbox_names, self.field_names, self.model.missing_labels, self.choice_labels, self.piping_events[0].id, rewrite)

    def piped_value(self, text: str, cell: Cell | None, event: str | None, form: str | None) -> tuple[str | None, list[MissingInput]]:
        """What REDCap's drawn form puts in a field for the text of ``@DEFAULT``/``@SETVALUE`` (line breaks made real), or None when an input is not
        known, with those inputs."""
        tracking = _Tracking(self, cell, event, form)
        tracking.piping = True
        value, _unsupported = evaluate_value(self.piped_expression(text, event, form), tracking)
        return (None if value is None else break_tags_to_newlines(value)), tracking.recorded

    def saved_numbers(self, form: str, event: str | None) -> set[int]:
        """The instance numbers saved for a form; in a repeating event, those saved for any form of the event (they share their numbers)."""
        numbers = set(self.context.instances_of(event, form) or {})
        definition = self.model.event(event)
        if definition is not None and definition.repeating:
            for other in definition.forms:
                numbers |= set(self.context.instances_of(event, other) or {})
        return numbers

    def instance_numbers(self, form: str, event: str | None) -> list[int]:
        """The instances to work out for a repeating form: those saved for it; in a repeating event, those saved for any form of the event
        (they share their numbers); an instance 1 always exists."""
        return sorted(self.saved_numbers(form, event)) or [1]

    def instance_has_data(self, form: str, event: str | None, number: int) -> bool:
        """``Records::formHasData`` for one instance of a repeating form (or event).

        Saving an instance of a repeating form writes its form status as ``0`` when none was given (``Records::saveData``, Records.php 7205-7240), and a form
        status counts as data, so an instance holding any value (a plain text field included) has data."""
        stored = (self.context.instances_of(event, form) or {}).get(number, {})
        for name, value in stored.items():
            info = self.model.fields.get(name)
            if info is None or info.form != form or name == self.model.primary_key or value in ("", [], None) or calculation_of(info) is not None:
                continue
            return True
        return False

    def form_has_data(self, form: str, event: str | None) -> bool:
        """``Records::formHasData``: any stored value in the form (its status included) other than a calculation or the record id."""
        stored = self.context.values.get(event if event is not None else ANY_EVENT, {})
        for name, value in stored.items():
            info = self.model.fields.get(name)
            if info is None or info.form != form or name == self.model.primary_key or value in ("", [], None):
                continue
            if not counts_as_form_data(info):
                continue
            return True
        return False

    def event_has_saved_data(self, event: str | None) -> bool:
        """Whether REDCap's calculation (``Calculate::calculateMultipleFields``) works in ``event`` for this record: a longitudinal project's
        calculations are made only in events where the record has saved data (Calculate.php 173-188 collect them with ``returnEmptyEvents`` false,
        262 and 362-374 skip every other event; the vectors confirm it row by row). The record id counts as data (REDCap stores it in the first event of
        the record's arm), so pass it in ``values``. A project without events always calculates."""
        if not self.model.events:
            return True
        key = ANY_EVENT if event is None else event
        for source in (self.context.values.get(key, {}), self.context.values.get(ANY_EVENT, {})):
            if any(name in self.model.fields and value not in ("", [], None) for name, value in source.items()):
                return True
        for (instance_event, _form), numbered in self.context.numbered_instances.items():
            if instance_event in (key, ANY_EVENT) and any(
                    name in self.model.fields and value not in ("", [], None) for row in numbered.values() for name, value in row.items()):
                return True
        return False

    def resolved_annotation(self, field: FieldInfo, cell: Cell | None, target: str | None) -> tuple[str | None, list[MissingInput]]:
        """A field's annotation once its ``@IF`` tags are resolved with the field's form and the instance ``cell``, as REDCap's form does first
        (``resolve_conditionals``). None (with the missing inputs) when a condition that matters is unknown, or the field is read in an event other
        than the viewed one, whose page REDCap would have drawn with its own record and instance."""
        annotation = field.annotation or ""
        if _IF_TAG.search(annotation) is None:
            return annotation, []
        if target is not None and target != self.context.event:
            return None, []
        return resolve_conditionals(annotation, self.evaluate, cell, field.form)

    def value_tags(self, field: FieldInfo, cell: Cell | None, target: str | None) -> tuple[str | None, str | None, bool, list[MissingInput]]:
        """``(@SETVALUE/@PREFILL text, @DEFAULT text, decided, missing inputs)`` of a field's annotation once its ``@IF`` is resolved (``resolved_annotation``).
        Not decided: a condition that matters is unknown (or the field is read in an event other than the viewed one)."""
        annotation, missing = self.resolved_annotation(field, cell, target)
        if annotation is None:
            return None, None, False, missing
        return top_level_setvalue(annotation), top_level_default(annotation), True, []

    def clock_fill_of(self, field: FieldInfo, cell: Cell | None, target: str | None) -> str | None:
        """What the page puts in the blank ``@NOW``/``@TODAY`` field (``clock_fill``) once its ``@IF`` is resolved: the clock tag survives only in the branch the
        condition picks (checked against REDCap's own resolved tags, ``tg116``, ``tg117`` in ``redcap_action_tag_vectors.json``). None when it is not decided."""
        annotation, _missing = self.resolved_annotation(field, cell, target)
        return None if annotation is None else clock_fill(annotation, field.validation, self.context.today, self.context.now)


    def derived_read(self, field: FieldInfo, target: str | None) -> _Read:
        """The value of a calculated field, or of a field with a ``@DEFAULT``, from the inputs it reads (in the event it is read in)."""
        key = (field.variable, target)
        known = self.derivations.get(key)
        if known is not None:
            return known
        if key in self.in_progress:
            return _Read(None, None, [])  # a calculation that depends on itself cannot be decided
        calculation = calculation_of(field)
        setvalue, default_text, decided, unresolved = self.value_tags(field, None, target) if calculation is None else (None, None, True, [])
        if not decided:
            return _Read(None, None, _unique_inputs(unresolved))  # an @IF whose condition is unknown: whichever tag it picks is unknown
        fallback = setvalue if setvalue is not None else default_text
        if setvalue is None and fallback is not None and self.context.complete and self.form_has_data(field.form, target):
            fallback = None  # @DEFAULT only fills a form that has not been saved (the record exists, so it is judged by the data)
        if calculation is None and fallback is None:
            return _Read(self.clock_fill_of(field, None, target))  # a blank @NOW/@TODAY field holds the injected clock, as derived_values shows
        self.in_progress.add(key)
        if calculation is None:
            value, recorded = self.piped_value(fallback or "", None, target, field.form)
        else:
            tracking = _Tracking(self, None, target, field.form)
            value, unsupported = evaluate_calculated(calculation, tracking, self.known_event_ids)
            recorded = tracking.recorded
            if calculation[0] == "calcdate" and value == "NAN":
                value = ""  # a date that cannot be worked out is blank
        self.in_progress.discard(key)
        read = _Read(value) if value is not None else _Read(None, None, _unique_inputs(recorded), _decline_reason(unsupported) if calculation is not None else None)
        self.derivations[key] = read
        return read


    def has_repeated_instances(self) -> bool:
        """``$hasRepeatedInstances`` of ``Records::getData`` (Records.php 2500, 2573, 2936, 2947): the blank instance 1 of a repeating form is added only when the
        project is longitudinal with a repeating event (set before any row is read), or a row of a repeating form or event was read for the record.

        Only the rows of the fetched fields are read: ``LogicTester`` (LogicTester.php 85-118) asks for the fields the logic names, and the form status of each
        that is on a repeating instrument. Saving an instance writes its form status (Records.php 7205-7240), so a form with a saved instance has rows for
        its status. With no one logic (a calculation, piped text) every field counts."""
        if self.index.has_repeating_event:
            return True
        scope = self.fetched_fields
        forms = self.index.all_forms if scope is None else {self.index.form_of_field[name] for name in scope if name in self.index.form_of_field}
        for event_forms in self.context.instances.values():
            for form, instances in event_forms.items():
                if form in forms and any(value not in (None, "", []) and name in self.model.fields for row in instances.values() for name, value in row.items()):
                    return True
        return False

    def complete_read(self, ref: LogicFieldRef, cell: Cell | None, base: str | None, piping: bool = False) -> _Read:
        """Read a reference the way REDCap's server does (``LogicTester::buildLogicArgs`` over what ``Records::getData`` returns).

        A plain row per event (blank for a value nobody stored, ``0`` for an unchecked box of a form the event uses); a row per instance of
        a repeating form or event; an event with no data at all has a plain row of blanks, while an event holding only instances has
        none. A reference to something REDCap cannot find (no plain row, no such instance) makes the whole logic ``false``."""
        field = self.model.fields.get(ref.name)
        if field is None:
            return _Read(None)
        target = target_event(ref, base)
        key = ANY_EVENT if target is None else target
        definition = self.model.event(target)
        is_box = field.type == "checkbox"
        if ref.code and is_box and field.choices and ref.code not in field.choices:
            raise PhpError("missing checkbox choice")
        if _pipes_blank_literal(self.model, self.context, ref):
            # a longitudinal project with nothing repeating: ``Piping::pipeSpecialTags`` does not strip ``[current-instance]`` (it only reads it relative to a
            # repeating instance, Piping.php 675-683, 1455-1478) but pipes nothing in its place, a literal '' (checked, redcap_norepeat_vectors.json)
            return _Read("", None)
        repeating_event = definition is not None and definition.repeating
        form_repeats = self.model.repeats(field.form, target) and not repeating_event
        repeats_here = (repeating_event and definition is not None and field.form in definition.forms) or form_repeats
        own = (self.context.instances_of(target, field.form) or {}) if repeats_here else {}
        # getData always has an instance 1 of a repeating form or event, blank when nothing was saved there
        existing = sorted(set(own) | ({number for form in definition.forms for number in (self.context.instances_of(target, form) or {})} if repeating_event and definition else set()))
        # logicAppendCurrentInstance: inside an instance, every reference to a repeating field means that instance
        instance_spec = ref.instance
        current_number = cell.instance if cell is not None else None
        if not instance_spec and cell is not None and repeats_here:
            instance_spec = str(cell.instance)
        elif not instance_spec and piping and repeats_here:
            instance_spec = "1"   # piped text written outside the instance (REDCap's ``[rv]``) reads instance 1; logic would read nothing
        number: int | None = None
        if instance_spec == "current-instance":
            number = current_number if current_number is not None else 0
        elif instance_spec == "previous-instance":
            number = current_number - 1 if current_number is not None else 0
        elif instance_spec == "next-instance":
            number = current_number + 1 if current_number is not None else 0
        elif instance_spec == "first-instance":
            number = existing[0] if existing else 1  # instance 1 is always there
        elif instance_spec == "last-instance":
            number = existing[-1] if existing else 1
        elif instance_spec:
            number = int(instance_spec)
        is_instance = number is not None and repeats_here
        if instance_spec in ("previous-instance", "next-instance") and not repeats_here:
            return _Read("")   # a field that does not repeat has no neighbouring instance: REDCap pipes nothing
        if is_instance and number is not None and number < 1:
            return _Read("", number)
        if is_instance and number is not None and (number in own or number == 1 or number in existing):
            row = own.get(number, {})
            value = row.get(ref.name)
            if field.type == "form_status" and value in (None, "", []) and any(
                    item not in (None, "", []) and self.model.fields[name].form == field.form for name, item in row.items() if name in self.model.fields):
                value = "0"   # saving an instance gives its form a status of 0 (incomplete) when none was set
            if number not in own and number not in existing and not self.has_repeated_instances():
                return _Read("", number)   # no placeholder instance 1: ``Records::getData`` adds one only when ``$hasRepeatedInstances`` (see ``has_repeated_instances``)
            if is_box:
                chosen = _checked_codes(value)
                return _Read(("1" if ref.code in chosen else "0") if ref.code else ",".join(chosen), number)
            return _Read("" if value is None else _joined(value), number)
        if repeating_event:
            raise PhpError("a repeating event has no plain row")
        value = self.context.values.get(key, {}).get(ref.name)
        if is_box:
            chosen = _checked_codes(value)
            in_event = definition is None or field.form in definition.forms
            if form_repeats or not in_event:
                return _Read("", None)
            return _Read(("1" if ref.code in chosen else "0") if ref.code else ",".join(chosen), None)
        return _Read("" if value is None or form_repeats else _joined(value), None)

    def lookup_field(self, ref: LogicFieldRef, cell: Cell | None, base: str | None, piping: bool = False) -> _Read:
        """The value of a reference (value None: unknown) and the instance it was read from (None: not an instance of a repeating form).

        ``base`` is the event an unprefixed reference means: the viewed event, or, inside a derived field, the event that field is read in.
        """
        if self.context.complete:
            return self.complete_read(ref, cell, base, piping)
        target = target_event(ref, base)
        field = self.model.fields.get(ref.name)
        is_checkbox = field is not None and field.type == "checkbox"
        blank = "0" if is_checkbox and ref.code else ""
        # REDCap reads a field from an event it is not collected in as blank
        if target is not None and field is not None:
            definition = self.model.event(target)
            if definition is not None and field.form not in definition.forms:
                return _Read(blank)
        repeats = field is not None and self.model.repeats(field.form, target)
        numbered = self.context.instances_of(target, field.form) if field is not None and repeats else None
        instance: int | None = None
        value: WhatIfValue | None = None
        if numbered is not None:
            assert field is not None
            instance = self.resolve_instance(ref, field, target, numbered, cell)
            if instance not in numbered:
                return _Read(blank, instance)  # an instance that does not exist reads as blank
            # a field hidden in this instance counts as blank, as a participant would experience it
            if target == self.context.event and (ref.name, instance) in self.blank_cells:
                return _Read(blank, instance)
            value = numbered[instance].get(ref.name)
        else:
            if ref.instance and repeats:
                return _Read(None)  # an instance of a repeating form the context holds no instances of cannot be read
            # a field hidden by branching or form display logic counts as blank, as a participant would experience it
            if target == self.context.event and (ref.name, None) in self.blank_cells:
                return _Read(blank)
            value = self.context.value_of(target, ref.name)
            # nothing set: a calculation or a default can still give it a value (not yet for fields of instances)
            if value is None:
                if self.derive and field is not None and not (ref.code and is_checkbox):
                    return self.derived_read(field, target)
                return _Read(None)
        if value is None:
            return _Read(None, instance)
        if ref.code and is_checkbox:
            checked = _checked_codes(value)
            return _Read("1" if ref.code in checked else "0", instance)
        return _Read(_joined(value), instance)


    def lookup_smart(self, name: str, cell: Cell | None, form: str | None = None) -> str | None:
        # the instance being evaluated answers its own smart variables; blank outside a repeating form
        if name in _INSTANCE_OFFSETS or name in ("first-instance", "last-instance"):
            if name in ("first-instance", "last-instance"):
                # REDCap pipes the lowest or highest saved instance of the form, and 1 when none is saved: for a form that does not repeat too
                of_form = cell.form if cell is not None else form
                if of_form is None:
                    return ""
                saved = self.saved_numbers(of_form, self.context.event)
                return str(min(saved) if name == "first-instance" else max(saved)) if saved else "1"
            if self.context.complete and cell is not None:
                # REDCap: the instance numbered one less or one more when it exists, else blank (not the nearest saved instance)
                existing = self.saved_numbers(cell.form, self.context.event)
                if name == "previous-instance":
                    return str(cell.instance - 1) if cell.instance - 1 in existing else ""
                if name == "next-instance":
                    return str(cell.instance + 1) if cell.instance + 1 in existing else ""
                return str(cell.instance)
            number = None if cell is None else cell.instance + _INSTANCE_OFFSETS.get(name, 0)
            return "" if number is None or number < 1 else str(number)
        # what the model and the viewed event decide, in exploring mode as in complete mode (they do not depend on the record's data)
        if self.viewed_event is not None and name in _EVENT_NEIGHBOUR_NAMES:
            chosen = neighbour_event(self.model, self.viewed_event, name)
            if chosen is None:
                return ""
            return event_label_of(chosen) if name.endswith("-label") else chosen.id
        if name == "event-number" and self.viewed_event is not None:
            same_arm = [item.id for item in (self.model.events or [self.viewed_event]) if item.arm == self.viewed_event.arm]
            return str(same_arm.index(self.viewed_event.id) + 1)
        if name in ("instrument-name", "instrument-label"):
            current_form = form if form is not None else (cell.form if cell is not None else None)
            if current_form is not None:
                return current_form if name == "instrument-name" else self.model.form_labels.get(current_form, current_form)
            if self.context.complete:
                return None
        if name == "record-name" and (self.context.complete or self.context.record is not None):
            return self.context.record
        # the event the record is viewed in answers its own smart variables; anything else is a value the user sets
        if name == "event-name" and self.context.event:
            return self.context.event
        if self.viewed_event is not None:
            derived = _event_smart_value(self.viewed_event, name)
            if derived is not None:
                return derived
        key = smart_key(name)
        value: WhatIfValue | None = None
        value = self.context.value_of(self.context.event, key)
        if value is None and name.startswith("form-url:"):
            # built from the installation's base url, version and project id, the record, the event id and the instance (checked against REDCap)
            def environment(variable: str) -> str | None:
                found = self.context.value_of(self.context.event, smart_key(variable))
                if found is None and self.context.complete:
                    found = SESSION_DEFAULTS.get(variable)   # the version this engine follows, unless the caller says otherwise
                return _joined(found)

            base, version, project_id, event_id = (environment(item) for item in ("redcap-base-url", "redcap-version", "project-id", "event-id"))
            if base and version and project_id and event_id and self.context.record:
                # the page's instance is kept for the instrument that repeats on it and in a repeating event; any other instrument is its first instance
                target_form = name[len("form-url:"):]
                in_repeating_event = self.viewed_event is not None and self.viewed_event.repeating
                number = cell.instance if cell is not None and (in_repeating_event or cell.form == target_form) else 1
                return f"{base}redcap_v{version}/DataEntry/index.php?pid={project_id}&page={target_form}&id={self.context.record}&event_id={event_id}&instance={number}"
        if value is None and self.context.complete and name in SESSION_DEFAULTS:
            return SESSION_DEFAULTS[name]   # a pipeline has no role, DAG or survey unless the caller says otherwise
        return _joined(value)

    def evaluate(self, text: str, cell: Cell | None, form: str | None = None) -> _Tracked:
        tracking = _Tracking(self, cell, self.context.event, form)
        names = {match.split("(")[0].split(":")[0] for match in re.findall(r"\[([^\[\]]+)\]", text)}
        self.fetched_fields = {name for name in names if name in self.model.fields}
        try:
            result = evaluate_condition(text, tracking).result
        finally:
            self.fetched_fields = None
        return _Tracked(result, _unique_inputs(tracking.recorded) if result is None else [])

    def derived_values(self) -> dict[str, str]:
        """The value each calculated field, or field with a top-level ``@DEFAULT``, has in the viewed event, when it comes from its
        inputs: not set by hand, collected in the event, not hidden so that it reads blank, and decided. The intermediate steps of a
        chain of calculations. (Not for a field of a repeating form that has instances in the context: derivation is not done there yet.)"""
        values: dict[str, str] = {}
        if not self.derive:
            return values
        self.declined.clear()
        context = self.context
        definition = self.model.event(context.event)
        for variable, field in self.model.fields.items():
            calculation = calculation_of(field)
            clock_tag = _CLOCK_TAG.search(_tags_outside_quoted_values(field.annotation)) is not None
            # a value tag inside an @IF counts here: which one applies is decided below, per instance (``value_tags``)
            conditional = calculation is None and _IF_TAG.search(field.annotation or "") is not None
            has_value_tag = conditional or top_level_default(field.annotation) is not None or top_level_setvalue(field.annotation) is not None
            if calculation is None and not has_value_tag and not clock_tag:
                continue
            refusal = None if calculation is None else calculation_refusal(calculation[1], self.known_event_ids)
            if refusal is not None:
                self.declined[variable] = DECLINED_REFUSED_LOGIC   # REDCap drops the field wherever it is, so this comes before every other reason
                continue
            if context.complete and calculation is not None and not self.event_has_saved_data(context.event):
                self.declined[variable] = DECLINED_NO_DATA_IN_EVENT
                continue  # the server calculates nothing in an event the record has no data in (``event_has_saved_data``)
            if definition is not None and field.form not in definition.forms:
                if calculation is not None:
                    self.declined[variable] = DECLINED_NOT_COLLECTED
                continue
            if (variable, None) in self.blank_cells and not context.complete:  # REDCap calculates a hidden field too
                continue
            if clock_tag and calculation is None and not has_value_tag:
                self._derive_clock(values, field)
            elif is_worked_per_instance(self.model, context, field.form):
                if context.complete and calculation is None and has_value_tag:
                    self._derive_instance_tags(values, field, clock_tag)
                elif context.complete and calculation is not None:
                    self._derive_instance_calculation(values, field, calculation)
            else:
                self._derive_plain(values, field)
        return values

    def _derive_clock(self, values: dict[str, str], field: FieldInfo) -> None:
        """The page fills a blank date or time from the browser's clock (per instance of a repeating form)."""
        context = self.context
        variable = field.variable
        filled = self.clock_fill_of(field, None, context.event)
        if filled is None:
            return
        if is_worked_per_instance(self.model, context, field.form):
            for number in self.instance_numbers(field.form, context.event):
                stored = context.stored_in_instance(context.event, field.form, number, variable)
                if stored in (None, "", []):
                    values[cell_key(variable, number)] = filled
        else:
            stored_plain = context.value_of(context.event, variable)
            if stored_plain in (None, "", []):
                values[variable] = filled

    def _derive_instance_tags(self, values: dict[str, str], field: FieldInfo, clock_tag: bool) -> None:
        """@SETVALUE always; @DEFAULT only into an instance that has no data and a blank field; an @IF is resolved for that instance first."""
        context = self.context
        variable = field.variable
        for number in self.instance_numbers(field.form, context.event):
            cell = Cell(field.form, number)
            text_tag, default_text, decided, _unresolved = self.value_tags(field, cell, context.event)
            if not decided:
                continue
            stored = context.stored_in_instance(context.event, field.form, number, variable)
            if text_tag is None and default_text is None:
                filled_here = self.clock_fill_of(field, cell, context.event) if clock_tag else None   # an @IF may pick a clock tag
                if filled_here is not None and stored in (None, "", []):
                    values[cell_key(variable, number)] = filled_here
                continue
            if text_tag is None and (stored not in (None, "", []) or self.instance_has_data(field.form, context.event, number)):
                continue
            value, _recorded = self.piped_value(text_tag if text_tag is not None else default_text or "", cell, context.event, field.form)
            if value is not None:
                values[cell_key(variable, number)] = value

    def _derive_instance_calculation(self, values: dict[str, str], field: FieldInfo, calculation: tuple[str, str]) -> None:
        """Per instance; the value is worked out inside that instance. A form with no saved instance has the blank instance 1 only when
        ``Records::getData`` added it (``has_repeated_instances``): in a project where nothing of any repeating form was saved, REDCap calculates nothing."""
        context = self.context
        variable = field.variable
        numbers = sorted(self.saved_numbers(field.form, context.event)) or ([1] if self.has_repeated_instances() else [])
        if not numbers:
            self.declined[variable + "#1"] = DECLINED_NO_BLANK_INSTANCE
        for number in numbers:
            if context.stored_in_instance(context.event, field.form, number, variable) is not None:
                continue
            tracking = _Tracking(self, Cell(field.form, number), context.event, field.form)
            value, unsupported = evaluate_calculated(calculation, tracking, self.known_event_ids)
            if value == "NAN" and calculation[0] == "calcdate":
                value = ""
            if value is not None:
                values[cell_key(variable, number)] = value
            else:
                self.declined[cell_key(variable, number)] = _decline_reason(unsupported)

    def _derive_plain(self, values: dict[str, str], field: FieldInfo) -> None:
        """A field outside any repeating form's instances: its calculation or default, read in the viewed event."""
        context = self.context
        variable = field.variable
        set_by_hand = context.value_of(context.event, variable)
        if set_by_hand is not None and self.value_tags(field, None, context.event)[0] is None:
            return  # @SETVALUE overwrites what is stored; anything else keeps it (an @IF that cannot be decided leaves the stored value as it is)
        read = self.derived_read(field, context.event)
        if read.value is not None:
            values[variable] = read.value
        elif read.declined is not None:
            self.declined[variable] = read.declined


def _make_evaluate(model: Model, context: Context, blank_cells: BlankCells) -> _Evaluator:
    return _Evaluator(_ModelIndex(model), context, blank_cells)



@dataclass
class VisibilityOutcome:
    """What an evaluation worked out."""

    #: The visibility of every field and form node.
    results: dict[str, VisibilityInfo]
    #: The fields it treated as blank (hidden by branching logic or a hidden form), so logic can be judged again exactly as it was.
    blank: set[str]
    #: The value of each calculated or defaulted field that came from its inputs, by variable, in the viewed event (empty unless ``derive``).
    derived: dict[str, str]
    #: For each condition judged in the viewed event (branching logic, ``@IF`` conditions, form display rules), by its text: its top-level
    #: ``and`` / ``or`` parts and how each came out (True, False, or None for unknown), judged as the whole condition was.
    parts: dict[str, list[dict[str, Any]]] = dataclass_field(default_factory=dict)
    #: Why a calculated field of the viewed event has no entry in ``derived``, by variable (``variable#instance`` in a repeating form's instance): the
    #: engine's own reason for declining it (``DECLINED_*``, or what the logic module names as unsupported, or ``unknown-input``). Extra information only.
    declined: dict[str, str] = dataclass_field(default_factory=dict)
    converged: bool = True


def counts_as_form_data(info: FieldInfo) -> bool:
    """Whether a stored value of this field makes ``Records::formHasData`` true (Records.php 7667).

    Its SQL leaves out ``!(element_type = 'calc' or (element_type = 'text' and (misc like '%@CALCTEXT%' or misc like '%@CALCDATE%')))``. REDCap saves an
    empty field annotation as NULL (``checkNull``), ``NULL like ...`` is NULL, so for a text field with no annotation the whole condition is NULL and the
    row does not count: a form whose only stored values are plain, un-annotated text fields (numbers and dates are text too) has no data."""
    if calculation_of(info) is not None:
        return False
    return not (info.type == "text" and not info.annotation.strip())


def _pipes_blank_literal(model: Model, context: Context, ref: LogicFieldRef) -> bool:
    """``[x][current-instance]`` read as REDCap reads a record (``complete``) in a longitudinal project with nothing repeating: piping puts a
    literal '' in its place, so it is read from no field."""
    return context.complete and ref.instance == "current-instance" and bool(model.events) and not model.has_repeating()


def evaluate_visibility(model: Model, context: Context) -> dict[str, VisibilityInfo]:
    """Keys: every field variable in the model, plus every form node id (``form:<form id>``)."""
    return evaluate_visibility_full(model, context).results


def evaluate_visibility_full(model: Model, context: Context, also_explain: Sequence[tuple[str, str | None]] = ()) -> VisibilityOutcome:
    """The visibility of every field and form node, the fields it treated as blank, and the values it worked out.

    The blank set lets a caller judge a piece of logic again exactly as it was judged here (TypeScript ``explainLogic``).

    Keys are field variables and form node ids. A field of a repeating form the context holds instances of has one result per
    instance instead, keyed ``variable#instance``; the blank set uses the same keys.

    ``also_explain`` is a list of ``(condition, form)`` the caller wants the parts of too (conditions the evaluation itself did not judge in this
    event, such as a field of a form the event does not use): they are judged exactly as the evaluation judges a condition outside any instance,
    after it, and only add entries to ``parts``. Nothing else about the outcome depends on it.
    """
    # what to judge: each field once, or once per instance when it is in a repeating form the context holds instances of
    cells: list[tuple[FieldInfo, int | None]] = []
    for field in model.fields.values():
        numbered = context.instances_of(context.event, field.form) if model.repeats(field.form, context.event) else None
        if numbered:
            cells.extend((field, number) for number in sorted(numbered))
        elif context.complete and model.repeats(field.form, context.event) and (context.event is not None or not model.events) and _form_used_in_event(model, field.form, context.event):
            cells.append((field, 1))  # REDCap always shows instance 1 of a repeating form, blank when nothing was saved
        else:
            cells.append((field, None))

    current: dict[str, VisibilityInfo] = {}
    for field, instance in cells:
        current[cell_key(field.variable, instance)] = VisibilityInfo("unknown")
    for node_id in model.form_nodes:
        current[node_id] = VisibilityInfo("unknown")

    index = _ModelIndex(model)
    blank_cells: BlankCells = set()
    judged: list[tuple[str, Cell | None, str | None]] = []
    viewed = model.viewed_event(context.event)
    converged = True
    for _round in range(MAX_ROUNDS):
        previous = current
        round_evaluate = _Evaluator(index, context, blank_cells).evaluate
        judged = []

        def evaluate(text: str, cell: Cell | None = None, form: str | None = None, _judge: Evaluate = round_evaluate, _log: list[Any] = judged) -> _Tracked:
            _log.append((text, cell, form))
            return _judge(text, cell, form)

        following: dict[str, VisibilityInfo] = {}
        next_blank: BlankCells = set()
        for node_id in model.form_nodes:
            following[node_id] = _form_node_info(index, node_id, context, evaluate)
            node_form = model.form_nodes[node_id].form
            if context.complete and viewed is not None and node_form in viewed.forms and model.repeats(node_form, context.event):
                # in a repeating event REDCap judges the rule inside each instance
                for number in sorted(context.instances_of(context.event, node_form) or {1: {}}):
                    following[node_id + "#" + str(number)] = _form_node_info(index, node_id, context, evaluate, Cell(node_form, number))
        for field, instance in cells:
            info, blank = _field_outcome(model, field, context, evaluate, following, instance)
            following[cell_key(field.variable, instance)] = info
            if blank:
                next_blank.add((field.variable, instance))
        changed = any(key not in previous or not previous[key].same_as(info) for key, info in following.items())
        current = following
        blank_cells = next_blank
        if not changed:
            break
    else:
        converged = False
    evaluator = _Evaluator(index, context, blank_cells)
    derived = evaluator.derived_values()
    return VisibilityOutcome(
        current,
        {cell_key(variable, instance) for variable, instance in blank_cells},
        derived,
        _explained_parts(judged + [(text, None, form) for text, form in also_explain], round_evaluate),
        dict(evaluator.declined),
        converged,
    )


def _explained_parts(judged: list[tuple[str, Cell | None, str | None]], evaluate: Evaluate) -> dict[str, list[dict[str, Any]]]:
    """The parts of every condition the last round judged, each judged with the callable, cell and form the whole condition had. A text
    judged in several places (instances of a repeating form) keeps its plain judgement; with none, only if every instance agrees."""
    plain: dict[str, list[dict[str, Any]]] = {}
    in_cells: dict[str, list[list[dict[str, Any]]]] = {}
    seen: set[tuple[str, Cell | None, str | None]] = set()
    for text, cell, form in judged:
        if (text, cell, form) in seen or (cell is None and text in plain):
            continue
        seen.add((text, cell, form))
        explained: list[dict[str, Any]] = []
        for joiner, operand in split_logic_parts(text):
            try:
                result = evaluate(operand, cell, form).result
            except (PhpError, ValueError):  # expected errors in individual parts do not break the evaluation
                result = None
            explained.append({"joiner": joiner, "text": operand, "result": result})
        if cell is None:
            plain[text] = explained
        else:
            in_cells.setdefault(text, []).append(explained)
    for text, variants in in_cells.items():
        if text not in plain and all(variant == variants[0] for variant in variants):
            plain[text] = variants[0]
    return plain
