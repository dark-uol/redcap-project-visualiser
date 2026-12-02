"""Static types for the JSON exchanged with the TypeScript application."""

from typing import Any, Literal, NotRequired, TypedDict


type DepType = Literal["branching", "calc", "piping", "embedding", "actiontag", "formlogic", "logicsrc"]
type Level = Literal["field", "form", "event"]
type FocusDir = Literal["both", "up", "down"]
type GroupBy = Literal["none", "form", "event", "arm"]
type NodeKind = Literal["field", "calc", "form", "missing", "status", "logic"]
type VisibilityMode = Literal["form", "survey"]


class ChoiceJson(TypedDict):
    code: str
    label: str


class MediaJson(TypedDict):
    inlineImage: str
    videoUrl: str
    videoInline: bool


class FieldJson(TypedDict):
    variable: str
    oid: str
    type: str
    label: str
    section: str
    note: str
    branching: str
    calc: str
    annotation: str
    validation: NotRequired[str]
    required: bool
    choices: list[ChoiceJson]
    media: NotRequired[MediaJson]
    form: str
    synthetic: NotRequired[bool]


class FormJson(TypedDict):
    id: str
    label: str
    repeating: bool
    fields: list[str]


class EventDefJson(TypedDict):
    id: str
    label: str
    arm: str
    armName: str
    repeating: bool
    dayOffset: NotRequired[float]
    offsetMin: NotRequired[float]
    offsetMax: NotRequired[float]
    forms: list[str]


class ArmJson(TypedDict):
    num: str
    name: str


class RepeatingInstrumentJson(TypedDict):
    form: str
    event: str
    label: str


class FormEventRefJson(TypedDict):
    event: str
    form: str


class FormLogicRuleJson(TypedDict):
    logic: str
    forms: list[str]
    formEvents: NotRequired[list[FormEventRefJson]]


class LogicSourceJson(TypedDict):
    id: str
    kind: str
    label: str
    logic: str
    refs: list[str]


class SmartDepJson(TypedDict):
    type: DepType
    smart: list[str]


class SelfRefJson(TypedDict):
    field: str
    type: DepType
    expr: str


class ParsedOdmJson(TypedDict):
    projectName: str
    redcapVersion: str
    forms: list[FormJson]
    fields: list[FieldJson]
    formLogic: list[FormLogicRuleJson]
    logicSources: list[LogicSourceJson]
    events: list[EventDefJson]
    arms: list[ArmJson]
    repeatingInstruments: list[RepeatingInstrumentJson]
    missingDataCodes: NotRequired[list[str]]
    missingDataLabels: NotRequired[dict[str, str]]


EdgeJson = TypedDict("EdgeJson", {
    "from": str,
    "to": str,
    "type": DepType,
    "expr": str,
    "cross": bool,
    "missing": bool,
    "events": NotRequired[list[str]],
    "smart": NotRequired[list[str]],
    "tgtAllEvents": NotRequired[bool],
    "tgtEvents": NotRequired[list[str]],
})


class EdgeRowJson(EdgeJson):
    id: int


TableRowJson = TypedDict("TableRowJson", {
    "id": int,
    "from": str,
    "to": str,
    "type": DepType,
    "expr": str,
    "cross": bool,
    "missing": bool,
    "fromForm": str,
    "toForm": str,
})


class ExploreJson(TypedDict):
    level: Level
    inst: NotRequired[bool]
    set: NotRequired[list[str]]


FormPairJson = TypedDict("FormPairJson", {"from": str, "to": str})


class ViewOptionsJson(TypedDict, total=False):
    level: Level
    eventSet: list[str]
    types: list[DepType]
    forms: list[str]
    formsNone: bool
    crossOnly: bool
    instOnly: bool
    instances: bool
    expanded: list[str]
    expandedEvents: list[str]
    explore: ExploreJson
    pair: FormPairJson
    focus: str
    focusDir: FocusDir
    focusDepth: int
    showMissing: bool
    hideIsolated: bool
    hideIsolatedNodes: bool
    group: bool
    groupBy: GroupBy


class EvaluateRequestJson(TypedDict, total=False):
    values: dict[str, dict[str, Any]]
    instances: dict[str, dict[str, Any]]
    mode: VisibilityMode
    event: str | None
    today: str | None
    now: str | None
    derive: bool
    complete: bool
    record: str | None
    fdl_keep_filled: bool