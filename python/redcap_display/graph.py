"""The dependency model and its analysis: a port of ``buildModel`` and ``analyse`` from ``src/lib/graph.ts``.

Input is the parsed metadata as plain dicts (the JSON shape of ``ParsedODM`` in ``src/lib/types.ts``). Output is a
``DependencyModel`` (edges, ghosts, self references, smart-variable dependencies and the analysis) that ``model_to_dict``
turns into the JSON the TypeScript model has. The evaluation ``Model`` in ``visibility.py`` is a different, smaller
view of the same metadata (no labels or sections) and is left alone.

All algorithms are iterative: Pyodide caps recursion (4000 here), and a recursive Tarjan would overflow on a long chain.

TS behaviour kept exactly, because TS is the golden source until it is deleted (docs/python-first-plan.md, Risks):

* **Event-prefix skipping.** In a ``[event][var]`` pair the first token is followed directly by another bracket (``adjacent_next``).
  If its name is not a known variable it is taken to be an event prefix and gets no edge; if it is a known variable it
  is a reference like any other (so a field called like an event name still wins). The event is then recorded on the edge of the
  token *after* it, only when the prefix is adjacent and names one of the project's events.
* **crossRef flagging.** A branching/calc/action-tag text with ``]`` ``[`` side by side (white space allowed) marks every
  edge it produces ``cross`` (a cross-event reference), even those for tokens that are not themselves prefixed. Piping is
  never flagged this way. Edges that exist from an earlier source are flagged too (a dedup hit returns the first edge).
* **Ghost creation by ``check_side``.** ``add`` creates a ghost for the end that must exist: the referenced field (``from``) for
  references, the embedded field (``to``) for embeds. A ghost is made even when the edge is a self reference or a duplicate.
  Logic sources never make ghosts: only known fields feed them.
* **Dedup and self references.** One edge per ``(from, to, type)``; the first expression wins. ``from == to`` is not an edge but a
  ``selfRefs`` entry (every time it occurs, not deduplicated).
* **Edge order** is the order of discovery: per field (embeds, then branching, calc, piping, action tags), then form display
  logic, then logic sources.
* **``analyse`` reverses each circular group in place** before the longest-chain pass, so the tie-break between equally long
  chains, ``longestChain`` and the order of ``chainLength`` follow the reversed member order. Ties go to the first
  component in Tarjan's emission order.
"""

from dataclasses import dataclass, field as dataclass_field
from typing import Any, cast
from collections.abc import Mapping, Sequence

from .references import RefToken, extract_embeds, extract_refs, extract_smart, has_bracket_gap, js_trim
from .wire import DepType, EdgeJson, FieldJson, FormJson, ParsedOdmJson, SelfRefJson, SmartDepJson

#: Dependency types whose edges take part in cycle and chain detection.
LOGIC_TYPES: frozenset[DepType] = frozenset(["branching", "calc", "actiontag"])
#: Smart variables that depend on the current event / instance context rather than on another field.
CONTEXT_SMART = frozenset([
    "event-name", "event-label", "event-number", "arm-name", "arm-number", "current-instance", "first-instance",
    "last-instance", "previous-instance", "next-instance", "previous-event-name", "next-event-name", "first-event-name",
    "last-event-name",
])
UNKNOWN_FORM = "(unknown)"
LOGIC_FORM = "(logic sources)"


@dataclass
class Edge:
    from_: str
    to: str
    type: DepType
    expr: str
    cross: bool
    missing: bool
    events: list[str] | None = None
    smart: list[str] | None = None
    target_all_events: bool | None = None
    target_events: list[str] | None = None

    def to_dict(self) -> EdgeJson:
        """The TypeScript ``Edge`` as JSON: unset optional members are left out."""
        out: EdgeJson = {"from": self.from_, "to": self.to, "type": self.type, "expr": self.expr, "cross": self.cross, "missing": self.missing}
        if self.events is not None:
            out["events"] = list(self.events)
        if self.smart is not None:
            out["smart"] = list(self.smart)
        if self.target_all_events is not None:
            out["tgtAllEvents"] = self.target_all_events
        if self.target_events is not None:
            out["tgtEvents"] = list(self.target_events)
        return out


@dataclass
class Analysis:
    degree: dict[str, tuple[int, int]]  # variable -> (in, out), logic sources not counted
    isolated: list[str]
    hubs: list[tuple[str, int]]
    heavy: list[tuple[str, int]]
    cycles: list[list[str]]
    max_chain: int
    #: The longest logic chain, first dependency to last dependant; a step with several fields is a circular group.
    longest_chain: list[list[str]]
    #: Per field: how many steps the longest chain of logic dependants starting at it has.
    chain_length: dict[str, int]
    missing: list[Edge]
    cross_form: list[Edge]
    forward: list[Edge]
    out: dict[str, list[Edge]]
    inn: dict[str, list[Edge]]


@dataclass(frozen=True, slots=True)
class FieldNode:
    variable: str
    form: str
    label: str
    type: str
    synthetic: bool
    calc: str
    annotation: str
    branching: str
    source: FieldJson

    def to_json(self) -> FieldJson:
        return self.source


@dataclass(frozen=True, slots=True)
class GhostNode:
    variable: str
    label: str
    form: str

    def to_json(self) -> dict[str, Any]:
        return {"variable": self.variable, "type": "missing", "label": self.label, "form": self.form, "ghost": True}


@dataclass(slots=True)
class FormNode:
    variable: str
    label: str
    form: str
    logic: list[str]
    logic_events: list[list[str]]

    def to_json(self) -> dict[str, Any]:
        return {"variable": self.variable, "type": "formnode", "label": self.label, "form": self.form, "formNode": True,
                "logic": self.logic, "logicEvents": self.logic_events}


@dataclass(frozen=True, slots=True)
class LogicNode:
    variable: str
    label: str
    form: str
    kind: str
    logic: str

    def to_json(self) -> dict[str, Any]:
        return {"variable": self.variable, "type": "logicnode", "label": self.label, "form": self.form, "logicNode": True,
                "kind": self.kind, "logic": self.logic}


type Node = FieldNode | GhostNode | FormNode | LogicNode


@dataclass
class DependencyModel:
    parsed: ParsedOdmJson
    by_var: dict[str, FieldNode]
    ghosts: dict[str, GhostNode]
    form_nodes: dict[str, FormNode]
    logic_nodes: dict[str, LogicNode]
    edges: list[Edge]
    self_refs: list[SelfRefJson]
    forms_by_id: dict[str, FormJson]
    #: Per field: the event/context smart variables its logic sources use (no ``[field]`` edge is drawn for these).
    smart_deps: dict[str, list[SmartDepJson]]
    #: Edges leaving / entering each node id (every node kind), in edge order. Built at load: they are cheap and detail lookups need them.
    out: dict[str, list[Edge]] = dataclass_field(default_factory=dict)
    inn: dict[str, list[Edge]] = dataclass_field(default_factory=dict)
    _analysis: Analysis | None = dataclass_field(default=None, repr=False)

    @property
    def analysis(self) -> Analysis:
        """Cycles, depth, hubs and the rest: worked out on first use (never at load) and kept."""
        if self._analysis is None:
            self._analysis = analyse(self)
        return self._analysis

    def find_node(self, variable: str) -> Node | None:
        """The node behind an id, if the model knows it."""
        for nodes in (self.by_var, self.ghosts, self.form_nodes, self.logic_nodes):
            if variable in nodes:
                return nodes[variable]
        return None

    def node_info(self, variable: str) -> Node:
        node = self.find_node(variable)
        if node is None:
            raise KeyError(variable)
        return node


def _unique(values: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(values))


def _annotate_reference_edge(edge: Edge | None, tokens: list[RefToken], index: int, event_ids: set[str], smart: list[str]) -> None:
    """Attach the event prefix and smart variables of the reference at ``tokens[index]`` to its edge. An event applies only to the
    token it directly prefixes (``[evt][var]``), so only the token just before ``index`` is checked, and only if adjacent."""
    if edge is None:
        return
    previous = tokens[index - 1] if index > 0 else None
    events = [previous.name] if previous is not None and previous.adjacent_next and previous.name in event_ids else []
    if events:
        edge.events = _unique((edge.events or []) + events)
    if smart:
        edge.smart = _unique((edge.smart or []) + smart)


def build_model(parsed: ParsedOdmJson) -> DependencyModel:
    """``buildModel``: the nodes, edges, self references and smart dependencies of the project, with the analysis."""
    fields = parsed.get("fields") or []
    forms = parsed.get("forms") or []
    by_var: dict[str, FieldNode] = {}
    for item in fields:
        by_var[item["variable"]] = FieldNode(
            variable=item["variable"], form=item["form"], label=item["label"], type=item["type"], synthetic=bool(item.get("synthetic")),
            calc=item.get("calc", ""), annotation=item.get("annotation", ""), branching=item.get("branching", ""), source=item,
        )
    ghosts: dict[str, GhostNode] = {}
    edges: list[Edge] = []
    edge_by_key: dict[tuple[str, str, DepType], Edge] = {}
    self_refs: list[SelfRefJson] = []
    event_ids = {event["id"] for event in (parsed.get("events") or [])}
    smart_deps: dict[str, list[SmartDepJson]] = {}

    # <form>_complete status pseudo-fields are valid references but not ItemDefs
    for form in forms:
        variable = form["id"] + "_complete"
        if variable not in by_var:
            source = cast(FieldJson, {
                "variable": variable, "oid": variable, "type": "form_status", "label": "Form status of “" + str(form.get("label", "")) + "”",
                "section": "", "note": "", "branching": "", "calc": "", "annotation": "", "required": False,
                "choices": [{"code": "0", "label": "Incomplete"}, {"code": "1", "label": "Unverified"}, {"code": "2", "label": "Complete"}],
                "form": form["id"], "synthetic": True,
            })
            by_var[variable] = FieldNode(variable, form["id"], source["label"], source["type"], True, "", "", "", source)

    def add(from_: str, to: str, type_: DepType, expr: str, cross: bool, check_side: str = "from") -> Edge | None:
        """Add a dependency ``from_`` -> ``to``. The end named by ``check_side`` (default ``from``, the referenced field for references)
        must be defined: if it is not, a ghost is created for it and the edge is flagged ``missing``."""
        undefined_end = to if check_side == "to" else from_
        missing = undefined_end not in by_var
        if missing and undefined_end not in ghosts:
            ghosts[undefined_end] = GhostNode(undefined_end, "not defined in this project", UNKNOWN_FORM)
        if from_ == to:
            self_refs.append({"field": from_, "type": type_, "expr": expr})
            return None
        key = (from_, to, type_)
        existing = edge_by_key.get(key)
        if existing is not None:
            return existing
        edge = Edge(from_, to, type_, expr, cross, missing)
        edge_by_key[key] = edge
        edges.append(edge)
        return edge

    for item in fields:
        variable = item["variable"]
        visible_text = " \n ".join(text for text in (item.get("label"), item.get("note"), item.get("section")) if text)
        # {field} embeds: the host (this field) draws the embedded field's input, so the embedded field depends on the host.
        # Answer-choice labels are embed-scanned too (e.g. a radio option "Other: {specify}"), but not piped.
        embedding_text = " \n ".join(text for text in [visible_text] + [choice.get("label") for choice in (item.get("choices") or [])] if text)
        for token in extract_embeds(embedding_text):
            add(variable, token.name, "embedding", "{" + token.name + (":" + token.mod if token.mod else "") + "}", False, "to")
        annotation = item.get("annotation") or ""
        sources: list[tuple[DepType, str]] = [
            ("branching", item.get("branching") or ""),
            ("calc", item.get("calc") or ""),
            ("piping", visible_text),
            ("actiontag", annotation if "@" in annotation else ""),
        ]
        for type_, text in sources:
            if not text:
                continue
            cross_reference = has_bracket_gap(text) and type_ != "piping"
            smart = extract_smart(text)
            context_smart = [name for name in smart if name in CONTEXT_SMART]
            if context_smart:
                smart_deps.setdefault(variable, []).append({"type": type_, "smart": context_smart})
            tokens = extract_refs(text)
            for index, token in enumerate(tokens):
                # [event][var]: an unknown name directly followed by another token is an event prefix
                if token.adjacent_next and token.name not in by_var:
                    continue
                edge = add(token.name, variable, type_, js_trim(text), False)
                if edge is not None and cross_reference:
                    edge.cross = True
                _annotate_reference_edge(edge, tokens, index, event_ids, smart)

    form_nodes: dict[str, FormNode] = {}
    for rule in parsed.get("formLogic") or []:
        for form_id in rule["forms"]:
            node = "form:" + form_id
            form = next((candidate for candidate in forms if candidate["id"] == form_id), None)
            # one node per form, accumulating every display rule that applies to it
            form_node = form_nodes.get(node)
            if form_node is None:
                form_node = FormNode(node, form.get("label", "") if form is not None else form_id, form_id, [], [])
                form_nodes[node] = form_node
            form_node.logic.append(rule["logic"])
            # REDCap unique event names this rule applies the form in (empty = all events)
            events_of_rule = [entry["event"] for entry in (rule.get("formEvents") or []) if entry["form"] == form_id]
            form_node.logic_events.append(events_of_rule)
            tokens = extract_refs(rule["logic"])
            smart = extract_smart(rule["logic"])
            for index, token in enumerate(tokens):
                if token.adjacent_next and token.name not in by_var:
                    continue
                edge = add(token.name, node, "formlogic", js_trim(rule["logic"]), False)
                _annotate_reference_edge(edge, tokens, index, event_ids, smart)
                if edge is not None:  # the rule applies only to the listed events' instances of this form (none listed = every event)
                    if not events_of_rule:
                        edge.target_all_events = True
                    elif not edge.target_all_events:
                        edge.target_events = _unique((edge.target_events or []) + events_of_rule)

    # logic outside fields (alerts, survey queue, ...): one node each, fed by the existing fields it references
    logic_nodes: dict[str, LogicNode] = {}
    for source in parsed.get("logicSources") or []:
        node = "logic:" + source["id"]
        tokens = extract_refs(source["logic"])
        if not any(token.name in by_var for token in tokens):
            continue
        smart = extract_smart(source["logic"])
        logic_nodes[node] = LogicNode(node, source["label"], LOGIC_FORM, source["kind"], source["logic"])
        for index, token in enumerate(tokens):
            # event prefixes are unknown names, so they are skipped here as in the field loop; logic sources feed only from known fields
            if token.name not in by_var:
                continue
            _annotate_reference_edge(add(token.name, node, "logicsrc", js_trim(source["logic"]), False), tokens, index, event_ids, smart)

    out: dict[str, list[Edge]] = {}
    inn: dict[str, list[Edge]] = {}
    for variable in [*by_var, *ghosts, *form_nodes, *logic_nodes]:
        out[variable] = []
        inn[variable] = []
    for edge in edges:
        out[edge.from_].append(edge)
        inn[edge.to].append(edge)
    # the analysis is not done here: ``model.analysis`` works it out when first asked
    return DependencyModel(
        parsed=parsed, by_var=by_var, ghosts=ghosts, form_nodes=form_nodes, logic_nodes=logic_nodes, edges=edges,
        self_refs=self_refs, forms_by_id={form["id"]: form for form in forms}, smart_deps=smart_deps, out=out, inn=inn,
    )


def strongly_connected_components(adjacency: Mapping[str, Sequence[str]]) -> list[list[str]]:
    """Tarjan's algorithm without recursion. Visits roots in the order of ``adjacency`` and neighbours in list order, and emits
    components in the same order (and with the same member order) as the recursive version in ``graph.ts``: a component
    is emitted after every component reachable from it."""
    counter = 0
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    components: list[list[str]] = []
    for root in adjacency:
        if root in index:
            continue
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        work: list[tuple[str, int]] = [(root, 0)]  # (node, position of the next neighbour to look at)
        while work:
            node, position = work.pop()
            neighbours = adjacency.get(node, ())
            if position < len(neighbours):
                work.append((node, position + 1))
                neighbour = neighbours[position]
                if neighbour not in index:
                    index[neighbour] = low[neighbour] = counter
                    counter += 1
                    stack.append(neighbour)
                    on_stack.add(neighbour)
                    work.append((neighbour, 0))
                elif neighbour in on_stack:
                    low[node] = min(low[node], index[neighbour])
                continue
            # every neighbour is done: the parent (next on the work stack) takes this node's low link
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                component: list[str] = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                components.append(component)
    return components


def analyse(model: DependencyModel) -> Analysis:
    """``analyse``: cycles, longest logic chain, degree, hubs, isolated fields and the edge lists the Analysis tab shows."""
    variables = list(model.by_var)
    real_variables = [item["variable"] for item in (model.parsed.get("fields") or [])]
    out, inn = model.out, model.inn

    # strongly connected groups over the logic edges
    adjacency = {variable: [edge.to for edge in edges if edge.type in LOGIC_TYPES] for variable, edges in out.items()}
    components = strongly_connected_components(adjacency)
    cycles: list[list[str]] = []
    for component in components:
        if len(component) > 1:
            component.reverse()  # in place, as TS does: the members are read in this order from here on
            cycles.append(list(component))
    component_of: dict[str, int] = {}
    for number, component in enumerate(components):
        for member in component:
            component_of[member] = number

    # longest dependency chain over the condensed graph. Tarjan emits a component after everything reachable from it, so
    # every successor has a smaller number and one pass in order sees each depth before it is needed.
    depth = [0] * len(components)
    next_component: dict[int, int] = {}
    for number, component in enumerate(components):
        best = 0
        for member in component:
            for neighbour in adjacency[member]:
                other = component_of.get(neighbour)
                if other is not None and other != number and 1 + depth[other] > best:
                    best = 1 + depth[other]
                    next_component[number] = other
        depth[number] = best
    max_chain = 0
    chain_start = -1
    for number, value in enumerate(depth):
        if value > max_chain:
            max_chain = value
            chain_start = number
    chain_length = {member: depth[number] for member, number in component_of.items()}
    # each step is one field, or the members of a circular group that the chain passes through
    longest_chain: list[list[str]] = []
    current: int | None = chain_start
    while current is not None and current >= 0:
        group = components[current]
        longest_chain.append(list(reversed(group)) if len(group) > 1 else list(group))
        current = next_component.get(current)

    degree: dict[str, tuple[int, int]] = {}
    for variable in variables:
        degree[variable] = (
            sum(1 for edge in inn.get(variable, []) if edge.type != "logicsrc"),
            sum(1 for edge in out.get(variable, []) if edge.type != "logicsrc"),
        )
    isolated = [variable for variable in real_variables if not inn.get(variable) and not out.get(variable)]
    hubs = sorted(((variable, degree[variable][1]) for variable in variables if degree[variable][1] > 0), key=lambda pair: -pair[1])[:10]
    heavy = sorted(((variable, degree[variable][0]) for variable in variables if degree[variable][0] > 0), key=lambda pair: -pair[1])[:10]
    missing = [edge for edge in model.edges if edge.missing]
    cross_form = [
        edge for edge in model.edges
        if not edge.missing and edge.type != "logicsrc" and model.node_info(edge.from_).form != model.node_info(edge.to).form
    ]
    # forward references: a field depending on a field in a later position of the instrument order
    order = {variable: position for position, variable in enumerate(variables)}
    forward = []
    for edge in model.edges:
        if edge.missing or edge.type != "branching" or (model.by_var.get(edge.from_) is not None and model.by_var[edge.from_].synthetic):
            continue
        source, target = order.get(edge.from_), order.get(edge.to)
        if source is not None and target is not None and source > target:
            forward.append(edge)
    return Analysis(degree, isolated, hubs, heavy, cycles, max_chain, longest_chain, chain_length, missing, cross_form, forward, out, inn)


def model_to_dict(model: DependencyModel) -> dict[str, Any]:
    """The model as JSON, shaped like the TypeScript ``Model`` with its maps as objects and its edge lists as indexes into ``edges``."""
    position = {id(edge): index for index, edge in enumerate(model.edges)}
    analysis = model.analysis
    return {
        "edges": [edge.to_dict() for edge in model.edges],
        "ghosts": [node.to_json() for node in model.ghosts.values()],
        "formNodes": [node.to_json() for node in model.form_nodes.values()],
        "logicNodes": [node.to_json() for node in model.logic_nodes.values()],
        "selfRefs": model.self_refs,
        "smartDeps": model.smart_deps,
        "variables": list(model.by_var),
        "analysis": {
            "degree": {variable: {"in": pair[0], "out": pair[1]} for variable, pair in analysis.degree.items()},
            "isolated": analysis.isolated,
            "hubs": [list(pair) for pair in analysis.hubs],
            "heavy": [list(pair) for pair in analysis.heavy],
            "cycles": analysis.cycles,
            "maxChain": analysis.max_chain,
            "longestChain": analysis.longest_chain,
            "chainLength": analysis.chain_length,
            "missing": [position[id(edge)] for edge in analysis.missing],
            "crossForm": [position[id(edge)] for edge in analysis.cross_form],
            "forward": [position[id(edge)] for edge in analysis.forward],
            "out": {variable: [position[id(edge)] for edge in edges] for variable, edges in analysis.out.items()},
            "inn": {variable: [position[id(edge)] for edge in edges] for variable, edges in analysis.inn.items()},
        },
    }
