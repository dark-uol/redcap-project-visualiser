"""Questions asked of the dependency model: views, focus chains, neighbours, what-if structure, table rows and CSV.

A port of the rest of the model logic of ``src/lib/graph.ts`` (``buildView``, ``focusReach``, ``neighbors``), of ``src/lib/detail.ts``
(``linkedFieldsOf``, ``crossFormEdges``, ``eventEdges``, ``formLink``), ``src/lib/tableFilters.ts`` (``edgeSearchText``), the
structural part of ``src/lib/whatIf.ts`` (``dependentsOf``, ``controllersOf``, ``calculationChainOf``, ``eventsToEvaluate``) and
``toCsv`` of ``src/lib/exporters.ts``. TypeScript is the golden source until it is deleted, so its quirks are kept on purpose
(``test/queriesParity.test.ts`` compares the two). The ones worth knowing:

* A TypeScript ``Set`` is truthy even when empty, so ``if (ex)`` is true for an empty explore set. Here that is ``is not None``.
* ``focusReach`` shares one ``reached`` set between its upward and downward walks, so a node reached upwards is never walked
  through downwards.
* The Instances view groups by ``groupBy`` alone (``group`` is not consulted), the field-level view by ``group`` first.
* The view's edges carry no expression; only ``node`` / ``edges`` / ``link`` rows do, and those carry a stable numeric ``id``
  (the edge's position in the model), which the table keeps its rows by.

All algorithms are iterative (Pyodide caps recursion), and every ordered ``Set`` of the TypeScript is an insertion-ordered ``dict``
here, so ids come out in the order TypeScript would give them.
"""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from typing import Any, TypeGuard, cast

from .graph import UNKNOWN_FORM, DependencyModel, Edge, FieldNode, FormNode, GhostNode, LogicNode, Node, build_model
from .odm import parse_odm
from .references import extract_refs, js_trim
from .visibility import top_level_default
from .wire import DepType, EdgeRowJson, FocusDir, GroupBy, Level, ParsedOdmJson, TableRowJson, ViewOptionsJson

#: Largest focus depth the UI allows; also used to measure how much a smaller depth hides.
MAX_FOCUS_DEPTH = 50

#: Smart variables that follow from the viewed event, so the What if chooser does not offer them (``DERIVED_SMART`` in ``src/lib/whatIfRows.ts``).
_DERIVED_SMART = frozenset(["event-name", "event-label", "arm-number", "arm-label"])

ALL_TYPES: tuple[DepType, ...] = ("branching", "calc", "piping", "embedding", "actiontag", "formlogic", "logicsrc")
_VISIBILITY_EDGES: frozenset[DepType] = frozenset(["branching", "actiontag", "formlogic"])
_VISIBILITY_AND_CALCULATION_EDGES: frozenset[DepType] = _VISIBILITY_EDGES | frozenset[DepType](["calc"])
_RELATIVE_SMART = ("previous-", "next-")
_GROUP_PREFIX = "@form:"
_INSTANCE_SEPARATOR = "@@"
_INSTANCE_EVENT_SEPARATOR = "@"

Pair = tuple[str, str]
JSON = dict[str, Any]


# ---------- ids (src/lib/selection.ts) ----------

def group_id_for(form_id: str) -> str:
    return _GROUP_PREFIX + form_id


def instance_id_for(form_id: str, event_id: str) -> str:
    """The id of an instance node: one form as collected in one event."""
    return form_id + _INSTANCE_EVENT_SEPARATOR + event_id


def instance_field_id_for(variable: str, instance_id: str) -> str:
    """The id of a field node drawn inside an expanded instance node in the Instances view."""
    return variable + _INSTANCE_SEPARATOR + instance_id


def group_form_id_of(node_id: str) -> str | None:
    """The form id when ``node_id`` is a form box id, else None."""
    return node_id[len(_GROUP_PREFIX):] if node_id.startswith(_GROUP_PREFIX) else None


# ---------- the view's filter (ViewOptions) ----------

@dataclass(frozen=True, slots=True, kw_only=True)
class ViewOptions:
    """The filter and presentation options ``buildView`` reads, from the JSON the browser sends (sets as lists, absent = default).

    ``event_set`` / ``forms`` / ``expanded`` / ``expanded_events`` are None when absent; an empty set is kept apart from None, as in TypeScript
    (an empty ``eventSet`` shows no event, an empty ``forms`` selects nothing in particular).
    """

    level: Level = "field"
    event_set: frozenset[str] | None = None
    types: frozenset[DepType] = frozenset(ALL_TYPES)
    forms: frozenset[str] | None = None
    cross_only: bool = False
    inst_only: bool = False
    instances: bool = False
    expanded: frozenset[str] | None = None
    expanded_events: tuple[str, ...] | None = None
    explore_level: Level | None = None
    explore_inst: bool = False
    explore_set: frozenset[str] | None = None
    pair: Pair | None = None
    focus: str = ""
    focus_dir: FocusDir = "both"
    focus_depth: int = MAX_FOCUS_DEPTH
    show_missing: bool = False
    hide_isolated: bool = False
    hide_isolated_nodes: bool = False
    forms_none: bool = False
    group: bool = False
    group_by: GroupBy = "none"

    @classmethod
    def from_json(cls, data: ViewOptionsJson | None = None) -> ViewOptions:
        data = data or {}

        def optional_set(value: list[str] | None) -> frozenset[str] | None:
            return None if value is None else frozenset(value)

        # kept in the order given: the event view walks it in that order, as TypeScript walks its Set
        explore = data.get("explore")
        pair = data.get("pair")
        types = data.get("types")
        expanded_events = data.get("expandedEvents")
        return cls(
            level=data.get("level", "field"),
            event_set=optional_set(data.get("eventSet")),
            types=frozenset(types) if types is not None else frozenset(ALL_TYPES),
            forms=optional_set(data.get("forms")),
            cross_only=bool(data.get("crossOnly", False)),
            inst_only=bool(data.get("instOnly", False)),
            instances=bool(data.get("instances", False)),
            expanded=optional_set(data.get("expanded")),
            expanded_events=tuple(dict.fromkeys(expanded_events)) if expanded_events is not None else None,
            explore_level=explore["level"] if explore else None,
            explore_inst=bool(explore.get("inst", False)) if explore else False,
            explore_set=frozenset(explore.get("set") or []) if explore else None,
            pair=(pair["from"], pair["to"]) if pair else None,
            focus=data.get("focus") or "",
            focus_dir=data.get("focusDir", "both"),
            focus_depth=int(data.get("focusDepth", MAX_FOCUS_DEPTH)),
            show_missing=bool(data.get("showMissing", False)),
            hide_isolated=bool(data.get("hideIsolated", False)),
            hide_isolated_nodes=bool(data.get("hideIsolatedNodes", False)),
            forms_none=bool(data.get("formsNone", False)),
            group=bool(data.get("group", False)),
            group_by=data.get("groupBy", "none"),
        )


# ---------- per-model lookups ----------

class _Index:
    """Lookups over a model's edges that the queries share. Built once per model and kept on it."""

    def __init__(self, model: DependencyModel) -> None:
        self.edge_ids: dict[int, int] = {id(edge): position for position, edge in enumerate(model.edges)}
        self.edges_from: dict[str, list[Edge]] = {}
        self.edges_to: dict[str, list[Edge]] = {}
        for edge in model.edges:
            self.edges_from.setdefault(edge.from_, []).append(edge)
            self.edges_to.setdefault(edge.to, []).append(edge)
        self.derivation_inputs: dict[str, list[str]] = {}
        self.search_text: dict[int, str] = {}


def _index(model: DependencyModel) -> _Index:
    found = model.__dict__.get("_query_index")
    if found is None:
        found = _Index(model)
        model.__dict__["_query_index"] = found
    return found


def edge_id(model: DependencyModel, edge: Edge) -> int:
    """The stable id of an edge: its position in the model's edge list."""
    return _index(model).edge_ids[id(edge)]


def edge_row(model: DependencyModel, edge: Edge) -> EdgeRowJson:
    """An edge as JSON, with its stable id and its logic text."""
    return {"id": edge_id(model, edge), **edge.to_dict()}


def table_row(model: DependencyModel, edge: Edge, form_of: Callable[[str], str]) -> TableRowJson:
    """A row of the dependencies table: the edge's stable id, ends, type, logic text and flags, and the forms of both ends (no event or smart detail)."""
    return {"id": edge_id(model, edge), "from": edge.from_, "to": edge.to, "type": edge.type, "expr": edge.expr, "cross": edge.cross,
            "missing": bool(edge.missing), "fromForm": form_of(edge.from_), "toForm": form_of(edge.to)}


def _events(model: DependencyModel) -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], list(model.parsed.get("events") or []))


def _form_of(model: DependencyModel) -> Callable[[str], str]:
    def form_of(variable: str) -> str:
        return model.node_info(variable).form
    return form_of


def _unique(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(values))


# ---------- node kinds ----------

def is_form_node(info: Node) -> TypeGuard[FormNode]:
    return isinstance(info, FormNode)


def is_logic_node(info: Node) -> TypeGuard[LogicNode]:
    return isinstance(info, LogicNode)


def is_ghost(info: Node) -> TypeGuard[GhostNode]:
    return isinstance(info, GhostNode)


def _field_kind(info: Node) -> str:
    """The kind of a field-like node: status for the implicit ``_complete`` fields, calc, else field (a ghost counts as a field here)."""
    return "status" if isinstance(info, FieldNode) and info.synthetic else "calc" if isinstance(info, FieldNode) and info.type == "calc" else "field"


def is_repeating_instance(parsed: Mapping[str, Any], form: Mapping[str, Any], event_id: str) -> bool:
    """Is this form repeating in this event? If the form has any RepeatingInstrument entries the (form, event) pair decides; else its own flag."""
    instruments = [entry for entry in (parsed.get("repeatingInstruments") or []) if entry["form"] == form["id"]]
    return any(entry["event"] == event_id for entry in instruments) if instruments else bool(form.get("repeating"))


def form_is_repeating(parsed: Mapping[str, Any], form: Mapping[str, Any]) -> bool:
    """Repeating in at least one event: the form's own flag, or any RepeatingInstrument names it."""
    return bool(form.get("repeating")) or any(entry["form"] == form["id"] for entry in (parsed.get("repeatingInstruments") or []))


# ---------- accumulated (aggregated) edges ----------

class _Acc:
    """An aggregated (form / event / instance) edge before its counts are finalised."""

    def __init__(self, from_: str, to: str) -> None:
        self.from_ = from_
        self.to = to
        self.types: list[str] = []
        self.count = 0
        self.by_type: dict[str, int] = {}
        self.deps: dict[str, None] = {}
        self.type_deps: dict[str, dict[str, None]] = {}
        self.field_level: bool | None = None
        self.cross: bool | None = None
        self.mismatch: bool | None = None
        self.relative: bool | None = None
        self.cross_arm: bool | None = None

    def add_dependency(self, type_: str, dependent: str) -> None:
        """Record one underlying dependency (``dependent`` = the dependent field) on this edge."""
        self.deps[dependent] = None
        self.type_deps.setdefault(type_, {})[dependent] = None
        if type_ not in self.types:
            self.types.append(type_)

    def finish(self) -> None:
        """count = distinct dependent fields, by_type = per type."""
        self.count = len(self.deps)
        for type_, dependents in self.type_deps.items():
            self.by_type[type_] = len(dependents)

    def to_dict(self) -> JSON:
        out: JSON = {"from": self.from_, "to": self.to, "types": list(self.types), "count": self.count, "byType": dict(self.by_type)}
        for key, value in (("fieldLevel", self.field_level), ("cross", self.cross), ("mismatch", self.mismatch),
                           ("relative", self.relative), ("crossArm", self.cross_arm)):
            if value is not None:
                out[key] = value
        return out


def _finished(accumulators: Iterable[_Acc]) -> list[_Acc]:
    result = list(accumulators)
    for accumulator in result:
        accumulator.finish()
    return result


def _edges_json(accumulators: Iterable[_Acc]) -> list[JSON]:
    return [accumulator.to_dict() for accumulator in accumulators]


# ---------- focus ----------

def focus_kind(model: DependencyModel, focus: str) -> str | None:
    """What a focus names: a field, a form, or an event. A field wins over a form, and a form over an event."""
    if not focus:
        return None
    if focus in model.by_var:
        return "field"
    if focus in model.forms_by_id:
        return "form"
    if any(event["id"] == focus for event in _events(model)):
        return "event"
    return None


def focus_starts(model: DependencyModel, edges: Sequence[Edge], focus: str) -> list[str]:
    """The fields a focus starts from: the field itself, or, for a form or event, those of its fields (and its display-logic node) that take part in an edge."""
    kind = focus_kind(model, focus)
    if kind is None:
        return []
    if kind == "field":
        return [focus]
    if kind == "form":  # noqa: SIM108
        form_ids = [focus]
    else:
        form_ids = next((list(event.get("forms") or []) for event in _events(model) if event["id"] == focus), [])
    linked: set[str] = set()
    for edge in edges:
        linked.add(edge.from_)
        linked.add(edge.to)
    # a form's display logic hangs off its own 'form:<id>' node, which is not among its fields
    fields: list[str] = []
    for form_id in form_ids:
        form = model.forms_by_id.get(form_id)
        fields.extend(list(form.get("fields") or []) if form else [])
        fields.append("form:" + form_id)
    return [variable for variable in _unique(fields) if variable in linked]


def _pair_of(edge: Edge | Pair) -> Pair:
    return edge if isinstance(edge, tuple) else (edge.from_, edge.to)


def focus_reach(edges: Iterable[Edge | Pair], start: str | Sequence[str], direction: str, depth: int) -> set[str]:
    """Fields reachable from ``start`` along ``edges`` (``Edge`` or ``(from, to)``) within ``depth`` hops, upstream and/or downstream, including ``start``.

    The upward and downward walks share one reached set, as in TypeScript: a node found by the first walk is not walked through by the second.
    """
    starts = [start] if isinstance(start, str) else list(start)
    upstream: dict[str, list[str]] = {}
    downstream: dict[str, list[str]] = {}
    for edge in edges:
        source, target = _pair_of(edge)
        upstream.setdefault(target, []).append(source)
        downstream.setdefault(source, []).append(target)
    reached: dict[str, None] = dict.fromkeys(starts)

    def walk(adjacent: Mapping[str, list[str]]) -> None:
        frontier = starts
        hop = 0
        while hop < depth and frontier:
            following: list[str] = []
            for near in frontier:
                for far in adjacent.get(near, ()):
                    if far not in reached:
                        reached[far] = None
                        following.append(far)
            frontier = following
            hop += 1

    if direction != "down":
        walk(upstream)
    if direction != "up":
        walk(downstream)
    return set(reached)


# ---------- edges a filter lets through ----------

def _base_edges(model: DependencyModel, o: ViewOptions) -> list[Edge]:
    """Model edges that pass the type / missing / cross-event / instance-logic filters."""
    edges = [edge for edge in model.edges
             if edge.type in o.types and (o.show_missing or not edge.missing) and (edge.type != "logicsrc" or o.level == "field")]
    if o.cross_only:
        edges = [edge for edge in edges if edge.events]
    if o.inst_only:
        edges = [edge for edge in edges if any(name.endswith("-instance") for name in (edge.smart or []))]
    return edges


# ---------- build_view ----------

def build_view(model: DependencyModel, o: ViewOptions) -> JSON:
    """Build the view (nodes / edges / groups) that the exporters and renderers consume."""
    edges = _base_edges(model, o)
    form_of = _form_of(model)
    if o.level == "event":
        kind = focus_kind(model, o.focus)
        # "show chain" keeps the event graph: only the links between the fields of the chain are drawn
        if kind == "event":
            return _event_focus_view(model, edges, o, form_of)
        if kind is None:
            return _event_view(model, edges, o, form_of)
        starts = focus_starts(model, edges, o.focus)
        reach = focus_reach(edges, starts, o.focus_dir, o.focus_depth)
        full_reach = focus_reach(edges, starts, o.focus_dir, MAX_FOCUS_DEPTH)
        view = _event_view(model, [edge for edge in edges if edge.from_ in reach and edge.to in reach], o, form_of)
        return {**view, "focusHidden": len(full_reach) - len(reach)} if len(full_reach) > len(reach) else view
    instance_mode = o.instances and o.level == "form" and bool(_events(model))
    # the interactively expanded node set (an empty set still counts: it is not "no exploration")
    ex = o.explore_set if (not instance_mode and o.explore_level is not None and o.explore_level == o.level and not o.explore_inst) else None
    ex_instances = o.explore_set if (instance_mode and o.explore_level == "form" and o.explore_inst) else None
    pair = o.pair if (ex is None and o.level == "field") else None  # edges of one form -> form link (from form-level click)
    if ex is not None:
        def level_key(variable: str) -> str:
            return form_of(variable) if o.level == "form" else variable
        edges = [edge for edge in edges if level_key(edge.from_) in ex and level_key(edge.to) in ex]
    elif pair is not None:
        edges = [edge for edge in edges if form_of(edge.from_) == pair[0] and form_of(edge.to) == pair[1]]
    elif ex_instances is None and o.forms:
        # a logic node has no form: it stays visible (with its edges) when a field it references is in a selected form
        forms = o.forms

        def visible(variable: str) -> bool:
            return False if variable in model.logic_nodes else form_of(variable) in forms

        def keep(edge: Edge) -> bool:
            if edge.to in model.logic_nodes:
                return visible(edge.from_)
            if edge.from_ in model.logic_nodes:
                return visible(edge.to)
            return visible(edge.from_) and visible(edge.to)
        edges = [edge for edge in edges if keep(edge)]

    # focus: at field level the chain's fields are the nodes; at form level only the links between the chain's fields are kept
    focus_set: set[str] | None = None
    focus_hidden = 0
    starts = [] if ex is not None else focus_starts(model, edges, o.focus)
    if ex is None and focus_kind(model, o.focus) is not None:  # a form or event with no links has an empty chain: nothing is shown
        reach = focus_reach(edges, starts, o.focus_dir, o.focus_depth)
        if o.level == "field":
            focus_set = reach
        full_reach = focus_reach(edges, starts, o.focus_dir, MAX_FOCUS_DEPTH)
        if len(full_reach) > len(reach):
            focus_hidden = len(full_reach) - len(reach)
        edges = [edge for edge in edges if edge.from_ in reach and edge.to in reach]

    def with_focus_hidden(view: JSON) -> JSON:
        return {**view, "focusHidden": focus_hidden} if focus_hidden else view

    if instance_mode:
        return with_focus_hidden(_instances_view(model, edges, o, form_of, ex_instances))
    if o.level == "form":
        return with_focus_hidden(_form_view(model, edges, o))

    merged: dict[Pair, _Acc] = {}
    for edge in edges:
        key = (edge.from_, edge.to)
        accumulator = merged.get(key)
        if accumulator is None:
            accumulator = _Acc(edge.from_, edge.to)
            accumulator.count = 1
            merged[key] = accumulator
        if edge.type not in accumulator.types:
            accumulator.types.append(edge.type)
    view_edges = list(merged.values())
    used: dict[str, None] = {}
    for accumulator in view_edges:
        used[accumulator.from_] = None
        used[accumulator.to] = None
    fields = [item["variable"] for item in (model.parsed.get("fields") or [])]
    names = [variable for variable in fields if ex is not None or pair is not None or not o.forms or form_of(variable) in o.forms]
    if ex is not None:
        names = [variable for variable in names if variable in ex]
    elif focus_set is not None:
        names = [variable for variable in names if variable in focus_set]
    elif o.hide_isolated or pair is not None:
        names = [variable for variable in names
                 if variable in used or (pair is None and len(_smart_tokens_for(model, variable, o.types)) > 0)]
    named = set(names)
    for variable in used:
        field = model.by_var.get(variable)
        if ((o.show_missing and variable in model.ghosts) or variable in model.form_nodes or variable in model.logic_nodes  # noqa: SIM102
                or (field is not None and field.synthetic)):
            if variable not in named:
                names.append(variable)
                named.add(variable)
    nodes: list[JSON] = []
    for variable in names:
        info = model.node_info(variable)
        if is_form_node(info):
            nodes.append({"id": variable, "label": "Form: " + info.label, "sub": "display logic", "form": info.form, "kind": "form", "focus": False})
            continue
        if is_logic_node(info):
            nodes.append({"id": variable, "label": info.label, "sub": info.kind, "form": info.form, "kind": "logic", "focus": False})
            continue
        smart = _smart_tokens_for(model, variable, o.types)
        node: JSON = {
            "id": variable,
            "label": variable,
            "sub": _with_smart(info.label, smart),
            "form": info.form,
            "kind": "missing" if is_ghost(info) else _field_kind(info),
            "focus": variable == o.focus,
        }
        if smart:
            node["smart"] = smart
        nodes.append(node)
    groups: list[JSON] = []
    events = _events(model)
    if o.group and o.group_by in ("event", "arm") and events:
        # a field sits in the first (selected) event / arm whose schedule includes its form
        shown = [event for event in events if o.event_set is None or event["id"] in o.event_set]

        def group_key(form: str) -> tuple[str, str] | None:
            event = next((candidate for candidate in shown if form in candidate["forms"]), None)
            if event is None:
                return None
            if o.group_by == "arm":
                return "arm:" + event["arm"], "Arm " + event["arm"] + (": " + event["armName"] if event.get("armName") else "")
            return "event:" + event["id"], event["label"]

        by_key: dict[str, JSON] = {}
        for node in nodes:
            key_id, key_label = group_key(node["form"]) or ("event:(none)", "(not in an event)")
            if key_id not in by_key:
                by_key[key_id] = {"id": key_id, "label": key_label, "nodes": [], "noSelect": True}
            by_key[key_id]["nodes"].append(node["id"])
        groups.extend(by_key.values())
    elif o.group:
        by_form: dict[str, list[str]] = {}
        for node in nodes:
            by_form.setdefault(node["form"], []).append(node["id"])
        for form, ids in by_form.items():
            form_definition = model.forms_by_id.get(form)
            groups.append({"id": form, "label": form_definition["label"] if form_definition else form, "nodes": ids})
    view: JSON = {"level": "field", "nodes": nodes, "edges": _edges_json(view_edges), "groups": groups}
    if focus_hidden:
        view["focusHidden"] = focus_hidden
    return view


def _smart_tokens_for(model: DependencyModel, field: str, types: Set[DepType]) -> list[str]:
    """The context smart variables a field's logic uses, restricted to the enabled dependency types (first-seen order, no duplicates)."""
    found: list[str] = []
    for dependency in model.smart_deps.get(field, []):
        if dependency["type"] in types:
            for name in dependency["smart"]:
                if name not in found:
                    found.append(name)
    return found


def _with_smart(sub: str, smart: list[str]) -> str:
    """Node detail text with the smart variables appended, e.g. ``Label · [event-name]``."""
    if not smart:
        return sub
    tokens = "[" + ", ".join(smart) + "]"
    return sub + " · " + tokens if sub else tokens


def _undefined_fields_node(names: list[str], with_event: bool) -> JSON:
    extra = ["[" + name + "]" for name in names[:6]]
    if len(names) > 6:
        extra.append(f"+{len(names) - 6} more")
    node: JSON = {"id": UNKNOWN_FORM, "label": "Undefined fields", "sub": "", "extra": extra, "form": UNKNOWN_FORM}
    if with_event:
        node["event"] = None
    node["kind"] = "missing"
    return node


def _field_node(model: DependencyModel, variable: str, form: str, event: str | None, field_id: str | None, focus: str,
                with_event: bool, with_focus: bool = True) -> JSON:
    """A field drawn inside an expanded form or instance: a display-logic node reads ``Form: <label>``."""
    info = model.node_info(variable)
    node: JSON = {"id": field_id if field_id is not None else variable}
    if is_form_node(info):
        node.update({"label": "Form: " + info.label, "sub": "display logic", "form": form})
        if with_event:
            node["event"] = event
        if field_id is not None:
            node["field"] = variable
        node["kind"] = "form"
        return node
    node.update({"label": variable, "sub": info.label, "form": form})
    if with_event:
        node["event"] = event
    if field_id is not None:
        node["field"] = variable
    node["kind"] = _field_kind(info)
    node["focus"] = variable == focus
    return node


# ---------- the event level ----------

def _event_focus_view(model: DependencyModel, edges: list[Edge], o: ViewOptions, form_of: Callable[[str], str]) -> JSON:
    """Event-level view focused on one event: the chain is walked over event-to-event links (up = the events this one reads from, down = those that read from it)."""
    events = [event for event in _events(model) if o.event_set is None or event["id"] in o.event_set]

    def links_of(edge: Edge) -> list[Pair]:
        if not edge.events:
            return []
        host_ids = [event["id"] for event in events if form_of(edge.to) in event["forms"]]
        return [(source, host) for source in edge.events for host in host_ids if host != source]

    links: list[Pair] = []
    for edge in edges:
        links.extend(links_of(edge))
    reach = focus_reach(links, o.focus, o.focus_dir, o.focus_depth)
    full_reach = focus_reach(links, o.focus, o.focus_dir, MAX_FOCUS_DEPTH)
    expanded_events = o.expanded_events if o.expanded_events is not None else ()

    def keep(edge: Edge) -> bool:
        own = links_of(edge)
        if own:
            return any(source in reach and target in reach for source, target in own)
        # a plain reference is drawn only inside an expanded event that collects both forms
        return any(
            event_id in reach and any(event["id"] == event_id and form_of(edge.from_) in event["forms"] and form_of(edge.to) in event["forms"] for event in events)
            for event_id in expanded_events
        )

    view = _event_view(model, [edge for edge in edges if keep(edge)], o, form_of, lambda source, target: source in reach and target in reach)
    return {**view, "focusHidden": len(full_reach) - len(reach)} if len(full_reach) > len(reach) else view


class _Inst:
    """An instance of a form: a node id plus the event it is collected in (None when not in a shown event)."""

    __slots__ = ("id", "ev")

    def __init__(self, id_: str, ev: dict[str, Any] | None) -> None:
        self.id = id_
        self.ev = ev


class _InstPair:
    __slots__ = ("s", "t", "cross", "mismatch")

    def __init__(self, s: _Inst, t: _Inst, cross: bool = False, mismatch: bool = False) -> None:
        self.s = s
        self.t = t
        self.cross = cross
        self.mismatch = mismatch


class _InstanceContext:
    """Instance context shared by the Instances view and its neighbours: which shown events host each form, and ``pairs(edge)`` =
    the (source instance, target instance) pairs one model edge draws. Edges follow the event qualifier (``[event][var]``) when
    present, otherwise stay within the same event."""

    def __init__(self, model: DependencyModel, o: ViewOptions, form_of: Callable[[str], str]) -> None:
        self.form_of = form_of
        self.events = [event for event in _events(model) if o.event_set is None or event["id"] in o.event_set]
        self.hosts_of: dict[str, list[dict[str, Any]]] = {}  # form -> shown events collecting it
        for event in self.events:
            for form in event["forms"]:
                hosts = self.hosts_of.setdefault(form, [])
                if not any(host is event for host in hosts):
                    hosts.append(event)

    def id_of(self, form: str, event: Mapping[str, Any]) -> str:
        return instance_id_for(form, event["id"]) if len(self.hosts_of.get(form, [])) >= 2 else form

    def instances(self, form: str) -> list[_Inst]:
        return [_Inst(self.id_of(form, event), event) for event in self.hosts_of.get(form, [])]

    def pairs(self, edge: Edge) -> list[_InstPair]:
        form_a, form_b = self.form_of(edge.from_), self.form_of(edge.to)
        result: list[_InstPair] = []
        qualified = bool(edge.events)
        targets = self.instances(form_b)
        sources_all = self.instances(form_a)
        if edge.target_events is not None and not edge.target_all_events:  # form display logic: only the instances in the rule's events
            kept = [t for t in targets if t.ev is not None and t.ev["id"] in edge.target_events]
            if not kept:
                return result  # those events are hidden (or the form is in none of them): nothing to draw
            targets = kept
        if qualified:
            # only the named event's instance of the source form; a hidden event or one not collecting the form draws nothing
            sources: list[_Inst] = []
            for event_id in edge.events or []:
                sources.extend(i for i in sources_all if i.ev is not None and i.ev["id"] == event_id)
            first: dict[str, _Inst] = {}
            for source in sources:
                first.setdefault(source.id, source)
            sources = list(first.values())
            if not sources:
                if sources_all:
                    return result
                sources = [_Inst(form_a, None)]  # source form is in no shown event: keep its plain node
            for source in sources:
                for target in (targets if targets else [_Inst(form_b, None)]):
                    result.append(_InstPair(source, target, cross=True))
        else:
            shared = [s for s in sources_all if any(t.ev is s.ev for t in targets)]
            if shared:
                for source in shared:
                    result.append(_InstPair(source, next(t for t in targets if t.ev is source.ev)))
            else:
                for source in (sources_all if sources_all else [_Inst(form_a, None)]):
                    for target in (targets if targets else [_Inst(form_b, None)]):
                        result.append(_InstPair(source, target, mismatch=True))
        return result


def _event_view(model: DependencyModel, edges: list[Edge], o: ViewOptions, form_of: Callable[[str], str],
                keep_link: Callable[[str, str], bool] | None = None) -> JSON:
    """Event-level view: only explicit cross-event references (``[event][var]``) produce edges.

    Edge = source event (the prefix) -> every event that collects the form of the field holding the logic. References without a prefix
    stay inside one event and are not drawn (as same-form links are not at form level).
    """
    events = _events(model)
    context = _InstanceContext(model, o, form_of)

    def shown(event: Mapping[str, Any]) -> bool:
        return o.event_set is None or event["id"] in o.event_set

    def hosts(form: str) -> list[dict[str, Any]]:
        return context.hosts_of.get(form, [])

    expanded_events = o.expanded_events if o.expanded_events else None
    expanded_forms = o.expanded if o.expanded else None
    merged: dict[Pair, _Acc] = {}
    used_events: dict[str, None] = {}
    used_forms: dict[str, dict[str, None]] = {}  # expanded event id -> form node ids an edge ends on
    used_fields: dict[str, dict[str, None]] = {}  # expanded form node id -> variables an edge ends on

    def endpoint(event: Mapping[str, Any], form: str, variable: str) -> tuple[str, bool] | None:
        """Where an edge touches ``event``: the event node, or, when it is expanded, its form node or that form's field."""
        if not expanded_events or event["id"] not in expanded_events:
            return event["id"], False
        # an event that does not collect the form reads blank in REDCap: nothing to draw inside the box
        if form not in event["forms"]:
            return None
        form_node_id = context.id_of(form, event)
        used_forms.setdefault(event["id"], {})[form_node_id] = None
        if not expanded_forms or form_node_id not in expanded_forms:
            return form_node_id, False
        used_fields.setdefault(form_node_id, {})[variable] = None
        return instance_field_id_for(variable, form_node_id), True

    def draw(edge: Edge, source: Mapping[str, Any], target: Mapping[str, Any]) -> None:
        start, end = endpoint(source, form_of(edge.from_), edge.from_), endpoint(target, form_of(edge.to), edge.to)
        if start is None or end is None or start[0] == end[0]:
            return
        key = (start[0], end[0])
        if key not in merged:
            accumulator = _Acc(start[0], end[0])
            accumulator.field_level = start[1] and end[1]
            merged[key] = accumulator
        merged[key].add_dependency(edge.type, edge.to)

    def forms_allowed(edge: Edge) -> bool:
        return not o.forms or (form_of(edge.from_) in o.forms and form_of(edge.to) in o.forms)

    for edge in edges:
        if not edge.events or not forms_allowed(edge):
            continue
        targets = hosts(form_of(edge.to))
        for source_id in edge.events:
            source = next((candidate for candidate in events if candidate["id"] == source_id and shown(candidate)), None)
            if source is None:
                continue
            for target in targets:
                # a collapsed event has no link to itself; an expanded one can link its own forms and fields (`[own_event][field]`)
                if keep_link is not None and not keep_link(source["id"], target["id"]):
                    continue
                within_event = target["id"] == source["id"]
                if within_event and not (expanded_events and source["id"] in expanded_events):
                    continue
                used_events[source["id"]] = None
                used_events[target["id"]] = None
                draw(edge, source, target)
    # plain references ([field], no event) read the same event, so they are only drawn inside an expanded event that collects both forms
    if expanded_events:
        for edge in edges:
            if edge.events or not forms_allowed(edge):
                continue
            source_form, target_form = form_of(edge.from_), form_of(edge.to)
            for event_id in expanded_events:
                event = next((candidate for candidate in events if candidate["id"] == event_id and shown(candidate)), None)
                if event is None or source_form not in event["forms"] or target_form not in event["forms"]:
                    continue
                if edge.target_events is not None and not edge.target_all_events and event["id"] not in edge.target_events:
                    continue  # form display logic: only the rule's events
                used_events[event["id"]] = None
                draw(edge, event, event)
    view_edges = _finished(merged.values())
    event_nodes: list[JSON] = [
        {
            "id": event["id"],
            "label": event["label"] + (" (arm " + event["arm"] + ")" if event.get("arm") else ""),
            "sub": f"{len(event['forms'])} forms" + (" · repeating" if event.get("repeating") else ""),
            "form": event["id"],
            "kind": "form",
        }
        for event in events if shown(event) and (not o.hide_isolated_nodes or event["id"] in used_events)
    ]
    if not expanded_events or not any(node["id"] in expanded_events for node in event_nodes):
        return {"level": "event", "nodes": event_nodes, "edges": _edges_json(view_edges), "groups": []}

    nodes: list[JSON] = []
    groups: list[JSON] = []
    expanded_nodes: list[JSON] = []
    for event_node in event_nodes:
        event = next((candidate for candidate in events if candidate["id"] == event_node["id"]), None)
        if event is None or event["id"] not in expanded_events:
            nodes.append(event_node)
            continue
        # with "hide nodes with no dependencies" off, an expanded event lists every form it collects, linked or not
        form_ids = [form_id for form_id in event["forms"] if form_id in model.forms_by_id and (not o.forms or form_id in o.forms)]
        form_ids = [form_id for form_id in form_ids if not o.hide_isolated_nodes or context.id_of(form_id, event) in used_forms.get(event["id"], {})]
        if not form_ids:
            nodes.append(event_node)
            continue
        group_form_ids: list[str] = []
        field_clusters: list[JSON] = []
        for form_id in form_ids:
            form = model.forms_by_id[form_id]
            node_id = context.id_of(form_id, event)
            form_node: JSON = {
                "id": node_id, "label": form["label"] + (" ↻" if is_repeating_instance(model.parsed, form, event["id"]) else ""),
                "sub": f"{len(form['fields'])} fields", "form": form_id, "event": event["id"], "kind": "form",
            }
            linked = used_fields.get(node_id, {})
            # a form shown here may have no cross-event link at all; zooming into it then lists every field rather than nothing
            own_fields = set(form["fields"])
            if o.hide_isolated and linked:
                variables = [v for v in form["fields"] if v in linked] + [v for v in linked if v not in own_fields]
            else:
                variables = list(form["fields"]) + [v for v in linked if v not in own_fields]
            if not expanded_forms or node_id not in expanded_forms or not variables:
                nodes.append(form_node)
                group_form_ids.append(node_id)
                continue
            field_ids: list[str] = []
            for variable in variables:
                field_id = instance_field_id_for(variable, node_id)
                nodes.append(_field_node(model, variable, form_id, event["id"], field_id, o.focus, True))
                field_ids.append(field_id)
            expanded_nodes.append(form_node)
            field_clusters.append({"id": node_id, "label": form_node["label"], "nodes": field_ids, "parent": event["id"]})
        groups.append({"id": event["id"], "label": event_node["label"], "nodes": group_form_ids})
        groups.extend(field_clusters)
    view: JSON = {"level": "event", "mixed": True, "nodes": nodes, "edges": _edges_json(view_edges), "groups": groups}
    if expanded_nodes:
        view["expandedNodes"] = expanded_nodes
    return view


# ---------- the form level ----------

def _instances_view(model: DependencyModel, edges: list[Edge], o: ViewOptions, form_of: Callable[[str], str], ex: Set[str] | None) -> JSON:
    """Form-level "Instances" view: a form collected in several shown events becomes one node per (form, event).

    ``ex`` (explore set of instance ids) restricts the nodes; ``o.expanded`` instances open into their linked fields.
    """
    context = _InstanceContext(model, o, form_of)
    expanded = o.expanded if o.expanded else None
    merged: dict[Pair, _Acc] = {}
    instance_merged: dict[Pair, _Acc] = {}
    used_fields: dict[str, dict[str, None]] = {}  # expanded instance id -> variables

    def link(accumulators: dict[Pair, _Acc], edge: Edge, a: str, b: str, source: _Inst, target: _Inst, pair: _InstPair, field_level: bool) -> None:
        key = (a, b)
        if key not in accumulators:
            accumulators[key] = _Acc(a, b)
        accumulator = accumulators[key]
        if field_level:
            accumulator.field_level = True
        accumulator.add_dependency(edge.type, edge.to)
        if pair.cross:
            accumulator.cross = True
        if pair.mismatch:
            accumulator.mismatch = True
        if any(name.startswith(_RELATIVE_SMART) for name in (edge.smart or [])):
            accumulator.relative = True
        if source.ev is not None and target.ev is not None and source.ev["arm"] != target.ev["arm"]:
            accumulator.cross_arm = True

    def mark_used(instance: str, variable: str) -> None:
        used_fields.setdefault(instance, {})[variable] = None

    for edge in edges:
        form_a, form_b = form_of(edge.from_), form_of(edge.to)
        if ex is None and o.forms and not (form_a in o.forms and form_b in o.forms):
            continue
        for pair in context.pairs(edge):
            source, target = pair.s, pair.t
            if ex is not None and not (source.id in ex and target.id in ex):
                continue
            if source.id == target.id:  # inside one instance: only drawn between fields of an expanded instance  # noqa: SIM102
                if not (expanded and source.id in expanded):
                    continue
            source_open = bool(expanded) and source.id in expanded
            target_open = bool(expanded) and target.id in expanded
            a = instance_field_id_for(edge.from_, source.id) if source_open else source.id
            b = instance_field_id_for(edge.to, target.id) if target_open else target.id
            if a == b:
                continue
            if source_open:
                mark_used(source.id, edge.from_)
            if target_open:
                mark_used(target.id, edge.to)
            link(merged, edge, a, b, source, target, pair, source_open and target_open)
            if source.id != target.id:
                link(instance_merged, edge, source.id, target.id, source, target, pair, False)
    view_edges = _finished(merged.values())
    instance_edges = _finished(instance_merged.values())
    used: dict[str, None] = {}
    for accumulator in instance_edges:
        used[accumulator.from_] = None
        used[accumulator.to] = None
    for instance in used_fields:
        used[instance] = None

    nodes: list[JSON] = []
    event_of_node: dict[str, dict[str, Any] | None] = {}
    for form in model.parsed.get("forms") or []:
        if ex is None and o.forms and form["id"] not in o.forms:
            continue
        hosts = context.hosts_of.get(form["id"], [])
        for event in (hosts if hosts else [None]):
            node_id = context.id_of(form["id"], event) if event else form["id"]
            if (node_id not in ex) if ex is not None else (o.hide_isolated_nodes and node_id not in used):
                continue
            if event:
                sub = event["label"] + (" ↻" if event.get("repeating") else "") + (" (arm " + event["arm"] + ")" if o.group_by == "arm" and event.get("arm") else "")
            else:
                sub = f"{len(form['fields'])} fields"
            repeating = is_repeating_instance(model.parsed, form, event["id"]) if event else bool(form.get("repeating"))
            nodes.append({"id": node_id, "label": form["label"] + (" ↻" if repeating else ""), "sub": sub, "form": form["id"],
                          "event": event["id"] if event else None, "kind": "form"})
            event_of_node[node_id] = event
    if UNKNOWN_FORM in used or (ex is not None and UNKNOWN_FORM in ex):
        names = _unique(edge.from_ for edge in edges if form_of(edge.from_) == UNKNOWN_FORM)
        nodes.append(_undefined_fields_node(names, True))
    group_map: dict[str, JSON] = {}
    band_of: dict[str, str] = {}
    for node in nodes:
        event = event_of_node.get(node["id"])
        if event is None:
            key_id, key_label = "event:(none)", "(not in an event)"
        elif o.group_by == "arm":
            key_id, key_label = "arm:" + event["arm"], "Arm " + event["arm"] + (": " + event["armName"] if event.get("armName") else "")
        else:
            key_id, key_label = "event:" + event["id"], event["label"]
        if key_id not in group_map:
            group_map[key_id] = {"id": key_id, "label": key_label, "nodes": [], "noSelect": True}
        group_map[key_id]["nodes"].append(node["id"])
        band_of[node["id"]] = key_id
    groups: list[JSON] = [] if o.group_by == "none" else list(group_map.values())
    out_nodes = nodes
    expanded_nodes: list[JSON] = []
    if expanded:
        out_nodes = []
        clusters: list[JSON] = []
        for node in nodes:
            linked = used_fields.get(node["id"], {})
            form_info = model.forms_by_id.get(node["form"])
            order = list(form_info["fields"]) if form_info else []
            order_set = set(order)
            # with "hide fields with no dependencies" off, an expanded instance lists every field, linked or not
            if o.hide_isolated:  # noqa: SIM108
                variables = [v for v in order if v in linked] + [v for v in linked if v not in order_set]
            else:
                variables = order + [v for v in linked if v not in order_set]
            if node["id"] not in expanded or not variables:
                out_nodes.append(node)
                continue
            ids: list[str] = []
            for variable in variables:
                field_id = instance_field_id_for(variable, node["id"])
                ids.append(field_id)
                out_nodes.append(_field_node(model, variable, node["form"], node["event"], field_id, o.focus, True))
            expanded_nodes.append(node)
            band = next((group for group in groups if group["id"] == band_of.get(node["id"])), None)
            if band is not None:
                band["nodes"] = [member for member in band["nodes"] if member != node["id"]]
            cluster: JSON = {"id": node["id"], "label": node["label"] + (" @ " + node["sub"] if node["event"] else ""), "nodes": ids}
            if band is not None:
                cluster["parent"] = band["id"]
            clusters.append(cluster)
        groups.extend(clusters)
    view: JSON = {"level": "form", "instances": True, "nodes": out_nodes, "edges": _edges_json(view_edges), "groups": groups,
                  "instEdges": _edges_json(instance_edges)}
    if expanded_nodes:
        view["mixed"] = True
        view["expandedNodes"] = expanded_nodes
    return view


def _form_view(model: DependencyModel, edges: list[Edge], o: ViewOptions) -> JSON:
    merged: dict[Pair, _Acc] = {}
    for edge in edges:
        a, b = model.node_info(edge.from_).form, model.node_info(edge.to).form
        if a == b:
            continue
        key = (a, b)
        if key not in merged:
            merged[key] = _Acc(a, b)
        merged[key].add_dependency(edge.type, edge.to)
    # thickness/labels = number of distinct dependent fields on the target side
    view_edges = _finished(merged.values())
    used: dict[str, None] = {}
    for accumulator in view_edges:
        used[accumulator.from_] = None
        used[accumulator.to] = None
    nodes: list[JSON] = []
    ex = o.explore_set if (o.explore_level == "form") else None
    for form in model.parsed.get("forms") or []:
        if ex is not None:
            if form["id"] not in ex:
                continue
        else:
            if o.forms and form["id"] not in o.forms:
                continue
            if o.hide_isolated_nodes and form["id"] not in used:
                continue
        nodes.append({"id": form["id"], "label": form["label"] + (" ↻" if form_is_repeating(model.parsed, form) else ""),
                      "sub": f"{len(form['fields'])} fields", "form": form["id"], "kind": "form"})
    if UNKNOWN_FORM in used or (ex is not None and UNKNOWN_FORM in ex):
        names = _unique(edge.from_ for edge in edges if model.node_info(edge.from_).form == UNKNOWN_FORM)
        nodes.append(_undefined_fields_node(names, False))
    expanded = o.expanded if o.expanded else None
    if expanded and any(node["id"] in expanded for node in nodes):
        return _mixed_view(model, edges, o, nodes, expanded)
    return {"level": "form", "nodes": nodes, "edges": _edges_json(view_edges), "groups": []}


def _mixed_view(model: DependencyModel, edges: list[Edge], o: ViewOptions, form_nodes: list[JSON], expanded: Set[str]) -> JSON:
    """Form-level view where some forms are expanded in place into their linked fields (semantic zoom)."""
    visible = {node["id"] for node in form_nodes}
    form_of = _form_of(model)

    def endpoint(variable: str) -> str:
        return variable if form_of(variable) in expanded else form_of(variable)

    merged: dict[Pair, _Acc] = {}
    for edge in edges:
        form_a, form_b = form_of(edge.from_), form_of(edge.to)
        if form_a not in visible or form_b not in visible:
            continue
        a, b = endpoint(edge.from_), endpoint(edge.to)
        if a == b:
            continue
        key = (a, b)
        if key not in merged:
            accumulator = _Acc(a, b)
            accumulator.field_level = form_a in expanded and form_b in expanded
            merged[key] = accumulator
        merged[key].add_dependency(edge.type, edge.to)
    view_edges = _finished(merged.values())
    used: dict[str, None] = {}
    for accumulator in view_edges:
        used[accumulator.from_] = None
        used[accumulator.to] = None
    nodes: list[JSON] = []
    groups: list[JSON] = []
    for form_node in form_nodes:
        if form_node["id"] not in expanded:
            nodes.append(form_node)
            continue
        form = model.forms_by_id.get(form_node["id"])
        order = list(form["fields"]) if form else []
        order_set = set(order)
        extra = [v for v in used if model.find_node(v) is not None and v not in order_set and form_of(v) == form_node["id"]]
        # with "hide fields with no dependencies" off, an expanded form lists every field, linked or not
        ids = [*([v for v in order if v in used] if o.hide_isolated else order), *extra]
        if not ids:
            nodes.append(form_node)
            continue
        for variable in ids:
            nodes.append(_field_node(model, variable, form_node["id"], None, None, o.focus, False))
        groups.append({"id": form_node["id"], "label": form_node["label"], "nodes": ids})
    return {"level": "form", "mixed": True, "nodes": nodes, "edges": _edges_json(view_edges), "groups": groups}


# ---------- neighbours ----------

def neighbors(model: DependencyModel, o: ViewOptions, node_id: str, direction: str) -> list[str]:
    """Ids reachable in one step from ``node_id`` ('up' = what it depends on, 'down' = what depends on it) at the view's level.

    'fup' / 'fdown' are whole-form references. ``node_id`` may be an instance id (``form@event``) or a form box id (``@form:f``), which
    are in no catalogue: for 'fup' / 'fdown' the form is read from the id itself (TypeScript throws for an unknown id).
    """
    form_of = _form_of(model)
    found: dict[str, None] = {}
    if o.instances and o.level == "form" and direction in ("up", "down"):  # Instances: adjacent instance nodes
        context = _InstanceContext(model, o, form_of)
        for edge in _base_edges(model, o):
            for pair in context.pairs(edge):
                if pair.s.id == pair.t.id:
                    continue
                if direction == "up" and pair.t.id == node_id:
                    found[pair.s.id] = None
                if direction == "down" and pair.s.id == node_id:
                    found[pair.t.id] = None
        return list(found)
    if direction in ("fup", "fdown"):  # field level: every cross-form link into / out of this node's form (both endpoints)
        form_id = _form_id_of_node(model, node_id)
        if form_id is None:
            return []
        for edge in model.edges:
            if edge.type not in o.types or (not o.show_missing and edge.missing) or edge.type == "logicsrc":
                continue
            form_a, form_b = form_of(edge.from_), form_of(edge.to)
            if form_a == form_b:
                continue
            if (direction == "fup" and form_b == form_id) or (direction == "fdown" and form_a == form_id):
                found[edge.from_] = None
                found[edge.to] = None
        found.pop(node_id, None)
        return list(found)
    for edge in model.edges:
        if edge.type not in o.types or (not o.show_missing and edge.missing) or (edge.type == "logicsrc" and o.level != "field"):
            continue
        a = form_of(edge.from_) if o.level == "form" else edge.from_
        b = form_of(edge.to) if o.level == "form" else edge.to
        if a == b:
            continue
        if direction == "up" and b == node_id:
            found[a] = None
        if direction == "down" and a == node_id:
            found[b] = None
    return list(found)


def _form_id_of_node(model: DependencyModel, node_id: str) -> str | None:
    """The form a node id belongs to: a form box id, a catalogue node's form, a form id, or the form part of an instance id (``form@event``)."""
    group = group_form_id_of(node_id)
    if group is not None:
        return group
    info = model.find_node(node_id)
    if info is not None:
        return info.form
    if node_id in model.forms_by_id:
        return node_id
    head = node_id.split(_INSTANCE_EVENT_SEPARATOR, 1)[0]
    return head if _INSTANCE_EVENT_SEPARATOR in node_id and head in model.forms_by_id else None


# ---------- detail (src/lib/detail.ts) ----------

def _edge_passes(o: ViewOptions, edge: Edge) -> bool:
    return edge.type in o.types and (o.show_missing or not edge.missing)


def linked_fields_of(model: DependencyModel, o: ViewOptions, form_id: str) -> list[str]:
    """The fields of a form that have a visible dependency in either direction (none when the form is unknown)."""
    form = model.forms_by_id.get(form_id)
    if form is None:
        return []
    linked: set[str] = set()
    for edge in model.edges:
        if _edge_passes(o, edge):
            linked.add(edge.from_)
            linked.add(edge.to)
    return [variable for variable in form["fields"] if variable in linked]


def cross_form_edges(model: DependencyModel, form_id: str) -> list[Edge]:
    """Edges with exactly one end in the form (the other end is in another form or is undefined), logic-source edges excluded."""
    form_of = _form_of(model)
    return [edge for edge in model.edges
            if not edge.missing and edge.type != "logicsrc" and (form_of(edge.from_) == form_id) != (form_of(edge.to) == form_id)]


def event_edges(model: DependencyModel, event_id: str) -> tuple[list[Edge], list[Edge]]:
    """The edges whose logic runs in the event (``readFromEvent``), and the edges into the event's forms that read from other events (``readsOtherEvents``)."""
    form_of = _form_of(model)
    read_from = [edge for edge in model.edges if event_id in (edge.events or [])]
    reads_other = [
        edge for edge in model.edges
        if any(form_of(edge.to) in event["forms"] and event["id"] == event_id for event in _events(model))
        and any(other != event_id for other in (edge.events or []))
    ]
    return read_from, reads_other


def form_link(model: DependencyModel, o: ViewOptions, from_form: str, to_form: str) -> JSON:
    """The edges from fields of form ``from_form`` to fields of form ``to_form`` that the options show, grouped by dependent field."""
    form_of = _form_of(model)
    edges = [edge for edge in model.edges if _edge_passes(o, edge) and form_of(edge.from_) == from_form and form_of(edge.to) == to_form]
    by_dependent: dict[str, list[Edge]] = {}
    for edge in edges:
        by_dependent.setdefault(edge.to, []).append(edge)
    return {
        "sourceCount": len({edge.from_ for edge in edges}),
        "dependents": [{"dependent": dependent, "edges": [edge_row(model, edge) for edge in group]} for dependent, group in by_dependent.items()],
        "dependencyCount": len(edges),
    }


def node_detail(model: DependencyModel, node_id: str, o: ViewOptions) -> JSON:
    """Everything the detail panel and the explore buttons read about one node, in one reply.

    ``incoming`` / ``outgoing`` are the node's edges unfiltered (every type, undefined references and logic sources too, with their logic text).
    ``linkedFields`` follows the filter. ``crossFormEdges`` and ``eventEdges`` are unfiltered. ``neighbors`` holds the ids one step away
    in all four directions at the filter's level (``explore`` / ``focus`` / ``pair`` do not change them). ``node_id`` may be an instance id
    (``form@event``) or a form box id (``@form:f``), which no catalogue holds.
    """
    form_id = _form_id_of_node(model, node_id)
    is_event = any(event["id"] == node_id for event in _events(model))
    reply: JSON = {
        "id": node_id,
        "incoming": [edge_row(model, edge) for edge in model.inn.get(node_id, [])],
        "outgoing": [edge_row(model, edge) for edge in model.out.get(node_id, [])],
        "linkedFields": [],
        "crossFormEdges": [],
        "eventEdges": {"readFromEvent": [], "readsOtherEvents": []},
        "neighbors": {direction: neighbors(model, o, node_id, direction) for direction in ("up", "down", "fup", "fdown")},
    }
    if form_id is not None and form_id in model.forms_by_id and node_id in model.forms_by_id:
        reply["linkedFields"] = linked_fields_of(model, o, form_id)
        reply["crossFormEdges"] = [edge_row(model, edge) for edge in cross_form_edges(model, form_id)]
    if is_event:
        read_from, reads_other = event_edges(model, node_id)
        reply["eventEdges"] = {"readFromEvent": [edge_row(model, edge) for edge in read_from],
                               "readsOtherEvents": [edge_row(model, edge) for edge in reads_other]}
    return reply


# ---------- the dependencies table (src/lib/tableFilters.ts) ----------

def edge_search_text(model: DependencyModel, edge: Edge) -> str:
    """The lowercase text an edge's query is matched against: both ends, their forms, the type and the expression."""
    cache = _index(model).search_text
    key = id(edge)
    text = cache.get(key)
    if text is None:
        form_of = _form_of(model)
        text = " ".join([edge.from_, edge.to, edge.type, form_of(edge.from_), form_of(edge.to), edge.expr]).lower()
        cache[key] = text
    return text


def filter_edges(model: DependencyModel, o: ViewOptions, query: str) -> list[Edge]:
    """The edges the filter lets through and the query matches, in model order."""
    normalised = js_trim(query.lower())
    return [edge for edge in model.edges if _edge_passes(o, edge) and (not normalised or normalised in edge_search_text(model, edge))]


def edges_page(model: DependencyModel, query: str, o: ViewOptions, limit: int) -> JSON:
    """The first ``limit`` rows of the dependencies table and how many rows match in all."""
    matching = filter_edges(model, o, query)
    form_of = _form_of(model)
    rows = [table_row(model, edge, form_of) for edge in matching[:max(0, limit)]]
    return {"rows": rows, "total": len(matching)}


# ---------- CSV (toCsv in src/lib/exporters.ts) ----------

def to_csv(model: DependencyModel, edges: Iterable[Edge]) -> str:
    """The dependency list as CSV (CRLF line ends, every cell quoted)."""
    def quote(value: Any) -> str:
        return '"' + ("" if value is None else str(value)).replace('"', '""') + '"'

    rows: list[list[str]] = [["source_field", "source_form", "dependent_field", "dependent_form", "dependency_type", "expression"]]
    for edge in edges:
        target = model.node_info(edge.to)
        logic = target if is_logic_node(target) else None
        rows.append([
            edge.from_, model.node_info(edge.from_).form,
            (logic.label or edge.to) if logic else edge.to, "" if logic else target.form,
            "logic source" + (": " + logic.kind if logic.kind else "") if logic else edge.type, edge.expr,
        ])
    return "".join(",".join(quote(cell) for cell in row) + "\r\n" for row in rows)


# ---------- what-if structure (src/lib/whatIf.ts) ----------

def is_derivable(field: FieldNode | None) -> bool:
    """True for a calculated field, and for a field with a top-level ``@DEFAULT``: the fields whose value can be worked out from other fields."""
    if not field:
        return False
    return js_trim(field.calc) != "" or top_level_default(field.annotation) is not None


def _derivation_inputs(model: DependencyModel, field: FieldNode) -> list[str]:
    """The fields a derivable field's value is worked out from: those its calculation, or its ``@DEFAULT`` text, refers to (defined fields only)."""
    cache = _index(model).derivation_inputs
    variable = field.variable
    found = cache.get(variable)
    if found is None:
        text = field.calc if js_trim(field.calc) else (top_level_default(field.annotation) or "")
        found = _unique(
            token.name for token in extract_refs(text)
            if not (token.adjacent_next and token.name not in model.by_var) and token.name in model.by_var
        )
        cache[variable] = found
    return found


def _visibility_targets_of(model: DependencyModel, variable: str) -> list[str]:
    """What ``variable`` directly decides the visibility of: the fields and form nodes with branching, action-tag or form display logic that names it."""
    return _unique(edge.to for edge in _index(model).edges_from.get(variable, []) if edge.type in _VISIBILITY_EDGES)


def _derived_from(model: DependencyModel, variable: str) -> list[str]:
    """The derivable fields whose value is worked out from ``variable``: those whose calculation, or top-level ``@DEFAULT`` text, names it."""
    found: list[str] = []
    for edge in _index(model).edges_from.get(variable, []):
        if edge.type not in ("calc", "actiontag"):
            continue
        field = model.by_var.get(edge.to)
        if field is not None and is_derivable(field) and variable in _derivation_inputs(model, field):
            found.append(edge.to)
    return _unique(found)


def dependents_of(model: DependencyModel, variable: str, calculations: bool = False) -> list[str]:
    """The fields and form nodes whose visibility depends on ``variable``: directly, via branching / actiontag / formlogic edges.

    With ``calculations`` also those that depend on it through a chain of calculations and defaults, which only compute a value and so cost
    no step. A cycle of calculations is followed once.
    """
    direct = _visibility_targets_of(model, variable)
    if not calculations:
        return direct
    via_calculations: list[str] = []
    reached = {variable}
    queue = deque([variable])
    while queue:
        for derived in _derived_from(model, queue.popleft()):
            if derived in reached:
                continue
            reached.add(derived)
            queue.append(derived)
            via_calculations.extend(_visibility_targets_of(model, derived))
    # a chain that loops back to the field does not make it depend on itself
    return _unique([*direct, *(target for target in via_calculations if target != variable)])


def _direct_controllers_of(model: DependencyModel, node_id: str, calculations: bool) -> list[str]:
    """The variables that directly decide whether a field or form node is shown: its branching logic and action tags, and for a field the
    display logic of its form. With ``calculations``, the inputs of a calculated field too."""
    field = model.by_var.get(node_id)
    index = _index(model)
    targets = [node_id] + (["form:" + field.form] if field is not None and field.form and "form:" + field.form != node_id else [])
    kinds = _VISIBILITY_AND_CALCULATION_EDGES if calculations else _VISIBILITY_EDGES
    chosen = [edge for target in targets for edge in index.edges_to.get(target, []) if edge.type in kinds]
    chosen.sort(key=lambda edge: index.edge_ids[id(edge)])  # model order, as TypeScript filters the whole list
    return _unique(edge.from_ for edge in chosen)


def controllers_of(model: DependencyModel, node_id: str, calculations: bool = False) -> list[dict[str, Any]]:
    """Working backwards: every variable that can decide whether ``node_id`` is shown, nearest first, each listed once at its smallest depth.

    Calculations are not followed unless ``calculations`` is set. The node itself is never listed, even in a cycle.
    """
    found: dict[str, int] = {node_id: 0}
    frontier = [node_id]
    depth = 1
    while frontier:
        following: list[str] = []
        for current in frontier:
            # with `calculations`, a calculated controller is followed into its inputs, though the node itself is not
            for variable in _direct_controllers_of(model, current, calculations and current != node_id):
                if variable in found:
                    continue
                found[variable] = depth
                following.append(variable)
        frontier = following
        depth += 1
    del found[node_id]
    return [{"variable": variable, "depth": depth} for variable, depth in found.items()]


def _downstream_calculations_of(model: DependencyModel, variable: str) -> list[str]:
    """The calculated and defaulted fields ``variable`` feeds, whose results go on to decide something."""
    reached = {variable}
    found: list[str] = []
    queue = deque([variable])
    while queue:
        for derived in _derived_from(model, queue.popleft()):
            if derived in reached:
                continue
            reached.add(derived)
            found.append(derived)
            queue.append(derived)

    def decides_something(start: str) -> bool:
        visited = {start}
        pending = deque([start])
        while pending:
            current = pending.popleft()
            if any(target != variable for target in _visibility_targets_of(model, current)):
                return True
            for following in _derived_from(model, current):
                if following in reached and following not in visited:
                    visited.add(following)
                    pending.append(following)
        return False

    return [derived for derived in found if decides_something(derived)]


def calculation_chain_of(model: DependencyModel, node_id: str) -> list[str]:
    """The calculations and defaults connected to a field, inputs first: every calculated or defaulted field that can decide whether
    ``node_id`` is shown, or whose value ``node_id`` feeds and goes on to decide something, or that is ``node_id``; each after the fields it
    is worked out from, listed once, in project order where that does not matter."""
    position = {variable: index for index, variable in enumerate(model.by_var)}
    roots = _unique([
        *(controller["variable"] for controller in controllers_of(model, node_id, True)),
        *_downstream_calculations_of(model, node_id),
        node_id,
    ])
    roots = [variable for variable in roots if is_derivable(model.by_var.get(variable))]
    roots.sort(key=lambda variable: position.get(variable, 0))
    seen: set[str] = set()
    ordered: list[str] = []

    def inputs_of(variable: str) -> list[str]:
        field = model.by_var.get(variable)
        return _derivation_inputs(model, field) if field is not None and is_derivable(field) else []

    for root in roots:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(inputs_of(root)))]
        while stack:
            variable, pending = stack[-1]
            for following in pending:
                if following not in seen:
                    seen.add(following)
                    stack.append((following, iter(inputs_of(following))))
                    break
            else:
                stack.pop()
                ordered.append(variable)
    return ordered


def _form_used_in_event(model: DependencyModel, form_id: str, event: str | None) -> bool:
    """False when an event is chosen and the form is not designated in it (unknown event ids are not held against the form)."""
    if event is None:
        return True
    definition = next((candidate for candidate in _events(model) if candidate["id"] == event), None)
    return definition is None or form_id in definition["forms"]


def events_to_evaluate(model: DependencyModel, node_id: str, selected_event: str | None) -> list[str | None]:
    """The events in which to judge a field or form node (``form:<id>``): the selected event when its form is used there (or no event is
    selected), otherwise every event its form is used in, in project order."""
    field = model.by_var.get(node_id)
    form_node = model.form_nodes.get(node_id)
    form_id = field.form if field is not None else form_node.form if form_node is not None else None
    if selected_event is None or form_id is None or _form_used_in_event(model, form_id, selected_event):
        return [selected_event]
    events = [event["id"] for event in _events(model) if form_id in event["forms"]]
    return list(events) if events else [selected_event]


def events_for_field(model: DependencyModel, variable: str) -> list[str]:
    """The events whose forms include the field's form, in project order (empty for a non-longitudinal project)."""
    field = model.by_var.get(variable)
    form_id = field.form if field is not None else None
    return [event["id"] for event in _events(model) if form_id is not None and form_id in event["forms"]]


# ---------- a loaded project ----------

class Project:
    """A loaded project: its parsed metadata and dependency model, kept in memory, with the answers that are worth caching."""

    def __init__(self, parsed: ParsedOdmJson) -> None:
        self.parsed = parsed
        self.model: DependencyModel = build_model(parsed)
        self._analysis: JSON | None = None
        self._structure: dict[tuple[str, bool], JSON] = {}

    @classmethod
    def from_xml(cls, text: str, progress: Callable[[str], None] | None = None) -> Project:
        """Load from the text of a REDCap CDISC ODM metadata file. ``progress`` is told which stage has begun (``"parsing"``, ``"building"``)."""
        if progress is not None:
            progress("parsing")
        parsed = parse_odm(text)
        if progress is not None:
            progress("building")
        return cls(parsed)

    def summary(self) -> JSON:
        """Counts for the load report."""
        model = self.model
        return {"projectName": self.parsed.get("projectName", ""), "fields": len(self.parsed.get("fields") or []), "forms": len(self.parsed.get("forms") or []),
                "events": len(_events(model)), "edges": len(model.edges), "ghosts": len(model.ghosts)}

    def catalogue(self) -> JSON:
        """What the main thread keeps about the project: the whole parsed project (no edges), every other kind of node (undefined references,
        display-logic nodes, logic-source nodes: the model's own dicts), the ``<form>_complete`` status fields the project does not define itself,
        cheap counts, which fields carry logic, and the smart variable names the
        project's logic uses (the What if chooser's). Fields are in ``parsed.fields``; the edges and the analysis stay here."""
        model = self.model
        fields = self.parsed.get("fields") or []
        by_defined = {item["variable"]: item for item in fields}
        smart_names: dict[str, None] = {}
        for dependencies in model.smart_deps.values():
            for dependency in dependencies:
                for name in dependency["smart"]:
                    if name not in _DERIVED_SMART:
                        smart_names[name] = None
        return {
            "parsed": self.parsed,
            "syntheticFields": [info.source for info in model.by_var.values() if info.synthetic and info.source is not by_defined.get(info.variable)],
            "ghosts": [node.to_json() for node in model.ghosts.values()],
            "formNodes": [node.to_json() for node in model.form_nodes.values()],
            "logicNodes": [node.to_json() for node in model.logic_nodes.values()],
            "counts": {"fields": len(fields), "dependencies": len(model.edges)},
            "flags": {item["variable"]: {"branching": bool(item.get("branching")), "calc": bool(item.get("calc"))} for item in fields},
            "smartNames": list(smart_names),
        }

    def analysis(self) -> JSON:
        """The analysis (cycles, depth, hubs, ...), worked out on the first request (loading does not do it), as the project service's ``AnalysisSummary``: edge lists as ``{from, to, type}``
        triples (no logic text), the number of cross-form edges, and ``pending`` (nothing is: the one request does all of it)."""
        if self._analysis is None:
            analysis = self.model.analysis

            def triples(edges: Iterable[Edge]) -> list[JSON]:
                return [{"from": edge.from_, "to": edge.to, "type": edge.type} for edge in edges]

            self._analysis = {
                "pending": {"degrees": False, "structure": False, "references": False},
                "degree": {variable: {"in": pair[0], "out": pair[1]} for variable, pair in analysis.degree.items()},
                "chainLength": analysis.chain_length,
                "isolated": analysis.isolated,
                "hubs": [list(pair) for pair in analysis.hubs],
                "heavy": [list(pair) for pair in analysis.heavy],
                "cycles": analysis.cycles,
                "maxChain": analysis.max_chain,
                "longestChain": analysis.longest_chain,
                "missing": triples(analysis.missing),
                "forward": triples(analysis.forward),
                "crossFormCount": len(analysis.cross_form),
                "selfRefs": [{"field": item["field"], "type": item["type"]} for item in self.model.self_refs],
            }
        return self._analysis

    def view(self, filter_: ViewOptionsJson | None) -> JSON:
        options = ViewOptions.from_json(filter_)
        if options.forms_none:
            return {"level": options.level, "nodes": [], "edges": [], "groups": []}
        return build_view(self.model, options)

    def neighbors(self, node_id: str, direction: str, filter_: ViewOptionsJson | None) -> list[str]:
        return neighbors(self.model, ViewOptions.from_json(filter_), node_id, direction)

    def node(self, node_id: str, filter_: ViewOptionsJson | None) -> JSON:
        return node_detail(self.model, node_id, ViewOptions.from_json(filter_))

    def link(self, from_form: str, to_form: str, filter_: ViewOptionsJson | None) -> JSON:
        return form_link(self.model, ViewOptions.from_json(filter_), from_form, to_form)

    def edges(self, query: str, filter_: ViewOptionsJson | None, limit: int) -> JSON:
        return edges_page(self.model, query, ViewOptions.from_json(filter_), limit)

    def csv(self, types: Sequence[str] | None = None) -> str:
        """Every dependency, or only those of the given types, as CSV."""
        chosen = self.model.edges if types is None else [edge for edge in self.model.edges if edge.type in set(types)]
        return to_csv(self.model, chosen)

    def field_structure(self, variable: str, derive: bool, event: str | None = None) -> JSON:
        """What the What if tab reads about one field's place in the logic, cached per field and ``derive``: what it affects, what controls it,
        its calculation chain, its events, and the events to judge each connected node in (for the selected ``event``)."""
        key = (variable, derive)
        found: JSON | None = self._structure.get(key)
        if found is None:
            model = self.model
            affects = dependents_of(model, variable, derive)
            controllers = controllers_of(model, variable)
            chain = calculation_chain_of(model, variable)
            found = {
                "affects": affects,
                "controllers": controllers,
                "calculationControllers": controllers_of(model, variable, True),
                "chain": chain,
                "events": events_for_field(model, variable),
            }
            self._structure[key] = found
        connected = _unique([variable, *found["affects"], *(item["variable"] for item in found["controllers"]), *found["chain"]])
        return {**found, "eventsToEvaluate": {node: events_to_evaluate(self.model, node, event) for node in connected}}

    def handle(self, request: str | Mapping[str, Any]) -> Any:
        """One request about the model, as plain JSON-serialisable data. ``request["kind"]`` is one of:

        * ``catalogue`` / ``summary`` / ``analysis``: the project and its nodes, load counts, and the analysis (worked out once).
        * ``view`` (``filter``): the nodes, edges and groups of the graph for that filter.
        * ``node`` (``id``, ``filter``): one node's unfiltered edges, linked fields, cross-form and event edges, and neighbour ids in all four directions.
        * ``neighbors`` (``id``, ``direction``, ``filter``), ``link`` (``from``, ``to``, ``filter``): one direction's ids; one form-to-form link.
        * ``edges`` (``query``, ``filter``, ``limit``): the first ``limit`` rows of the dependencies table with their stable ids, and the total.
        * ``csv`` (optional ``types``): the dependency list as CSV text.
        * ``fieldStructure`` (``id``, ``derive``, optional ``event``): what a field affects, its controllers, calculation chain and events.
        """
        data = json.loads(request) if isinstance(request, str) else request
        kind = data.get("kind")
        if kind == "catalogue":
            return self.catalogue()
        if kind == "summary":
            return self.summary()
        if kind == "analysis":
            return self.analysis()
        if kind == "view":
            return self.view(data.get("filter"))
        if kind == "node":
            return self.node(data["id"], data.get("filter"))
        if kind == "neighbors":
            return self.neighbors(data["id"], data["direction"], data.get("filter"))
        if kind == "link":
            return self.link(data["from"], data["to"], data.get("filter"))
        if kind == "edges":
            return self.edges(data.get("query", ""), data.get("filter"), int(data.get("limit", 1000)))
        if kind == "csv":
            return self.csv(data.get("types"))
        if kind == "fieldStructure":
            return self.field_structure(data["id"], bool(data.get("derive", False)), data.get("event"))
        raise ValueError(f"unknown request kind {kind!r}")
