"""REDCap ODM / project-metadata XML -> the full ``ParsedODM`` as plain dicts, a port of ``src/lib/parser.ts``.

Standard library only. The JSON shape is that of the TypeScript types in ``src/lib/types.ts`` (an ``undefined`` property is
left out, as ``JSON.stringify`` would). ``parser.ts`` leans on DOM behaviour that ``xml.etree`` does not have, so the XML is read
into a small DOM of its own (built on ``xml.parsers.expat``, the parser ``xml.etree`` uses) that keeps:

* parent pointers (ancestor walks, ``contains``) and document order of ``getElementsByTagNameNS('*', name)``;
* ``textContent`` (all descendant text and CDATA, no comments), and the separate text / CDATA nodes of ``childNodes`` (a comment or a
  CDATA section splits text into several nodes, each its own value in the logic-source scan);
* the xmlns declarations as attributes (``xmlns:redcap`` has local name ``redcap``), which the tolerant lookups can see;
* namespace well-formedness, so an unbound prefix is a "Not valid XML" error as it is for ``DOMParser``.

Differences from the TypeScript parser, by design: the error text of invalid XML differs (both say "Not valid XML: ...");
``String.trim``, ``\\s`` and ``Number()`` are reproduced with the JavaScript character sets (see ``references.JS_WHITESPACE``).
"""

import re
import xml.parsers.expat as expat
from typing import Any, cast
from collections.abc import Iterator

from .references import JS_WHITESPACE, extract_refs, js_trim
from .wire import ParsedOdmJson

_WS_RUN = re.compile("[" + JS_WHITESPACE + "]+")
_TAG = re.compile(r"<[^>]*>")
_ENTITY = re.compile(r"&(?:#([0-9]+)|#[xX]([0-9a-fA-F]+)|([A-Za-z]+));")
_ASCII_IGNORE_CASE = re.ASCII | re.IGNORECASE

_ENTITIES = {
    "nbsp": " ", "amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'", "ndash": "–", "mdash": "—", "hellip": "…",
    "lsquo": "‘", "rsquo": "’", "ldquo": "“", "rdquo": "”", "copy": "©", "reg": "®", "trade": "™",
    "middot": "·", "bull": "•",
}


# ---------------------------------------------------------------- a minimal DOM


class Element:
    """An element: local name, attributes (local name, value) in document order, element children, and all child nodes."""

    __slots__ = ("name", "attributes", "parent", "children", "content")

    def __init__(self, name: str, attributes: list[tuple[str, str]], parent: Element | None) -> None:
        self.name = name
        self.attributes = attributes
        self.parent = parent
        self.children: list[Element] = []
        #: child nodes in order: an Element, or a str (one text or CDATA node)
        self.content: list[Any] = []

    def text_nodes(self) -> list[str]:
        """The values of the direct text and CDATA child nodes (``childNodes`` of node type 3 and 4)."""
        return [node for node in self.content if isinstance(node, str)]

    def text_content(self) -> str:
        """``textContent``: all descendant text and CDATA, in order."""
        pieces: list[str] = []
        stack: list[Any] = [self]
        while stack:
            node = stack.pop()
            if isinstance(node, str):
                pieces.append(node)
            else:
                stack.extend(reversed(node.content))
        return "".join(pieces)

    def descendants(self) -> Iterator[Element]:
        """Every element below this one, in document order."""
        stack = list(reversed(self.children))
        while stack:
            node = stack.pop()
            yield node
            stack.extend(reversed(node.children))

    def contains(self, other: Element) -> bool:
        """``Node.contains``: this element is ``other`` or one of its ancestors."""
        node: Element | None = other
        while node is not None:
            if node is self:
                return True
            node = node.parent
        return False


class _Document(Element):
    """The document node: its only child is the root element, and the root has no ``parentElement``."""


def _split_name(qualified: str) -> tuple[str, str]:
    prefix, separator, local = qualified.rpartition(":")
    return (prefix, local) if separator else ("", qualified)


def _parse_document(text: str) -> _Document:
    """Read XML into the small DOM; raise ``ValueError('Not valid XML: ...')`` when it is not well formed."""
    document = _Document("#document", [], None)
    state: dict[str, Any] = {"current": document, "scopes": [{"xml": True}], "open_text": False, "cdata": False}
    parser = expat.ParserCreate()
    parser.ordered_attributes = True

    def fail(message: str) -> None:
        raise ValueError("Not valid XML: " + message)

    def start_element(name: str, flat: list[str]) -> None:
        pairs = [(flat[index], flat[index + 1]) for index in range(0, len(flat), 2)]
        scope = dict(state["scopes"][-1])
        for key, _value in pairs:
            if key == "xmlns":
                scope[""] = True
            elif key.startswith("xmlns:"):
                scope[key[6:]] = True
        for qualified, is_attribute in [(name, False)] + [(key, True) for key, _ in pairs]:
            if qualified.count(":") > 1 or qualified.startswith(":") or qualified.endswith(":"):
                fail("invalid name " + qualified)
            prefix, _local = _split_name(qualified)
            if prefix and prefix not in ("xmlns",) and prefix not in scope:
                fail("unbound prefix " + prefix)
            if prefix == "xmlns" and not is_attribute:
                fail("invalid prefix xmlns")
        state["scopes"].append(scope)
        attributes = [(_split_name(key)[1], value) for key, value in pairs]
        element = Element(_split_name(name)[1], attributes, state["current"])
        state["current"].children.append(element)
        state["current"].content.append(element)
        state["current"] = element
        state["open_text"] = False

    def end_element(_name: str) -> None:
        state["scopes"].pop()
        state["current"] = state["current"].parent
        state["open_text"] = False

    def character_data(data: str) -> None:
        current = state["current"]
        if current is document:
            return
        if state["open_text"] and isinstance(current.content[-1], str):
            current.content[-1] += data
        else:
            current.content.append(data)
        state["open_text"] = True

    def start_cdata() -> None:
        state["open_text"] = False

    def end_cdata() -> None:
        state["open_text"] = False

    def split_text() -> None:  # a comment or processing instruction separates two text nodes
        state["open_text"] = False

    parser.StartElementHandler = start_element
    parser.EndElementHandler = end_element
    parser.CharacterDataHandler = character_data
    parser.StartCdataSectionHandler = start_cdata
    parser.EndCdataSectionHandler = end_cdata
    parser.CommentHandler = lambda _data: split_text()
    parser.ProcessingInstructionHandler = lambda _target, _data: split_text()
    try:
        parser.Parse(text, True)
    except expat.ExpatError as error:
        fail(str(error))
    if not document.children:
        fail("no root element")
    # the root's parent is the document node; ancestor walks stop there (``parentElement`` is null)
    return document


# ---------------------------------------------------------------- helpers named as in parser.ts


def _number_or_none(text: str) -> Any | None:
    """A finite number from an attribute string (``Number()`` semantics), or None when empty or not numeric."""
    trimmed = js_trim(text)
    if trimmed == "":
        return None
    value: float
    try:
        if re.fullmatch(r"0[xX][0-9a-fA-F]+", trimmed):
            value = float(int(trimmed, 16))
        elif re.fullmatch(r"0[oO][0-7]+", trimmed):
            value = float(int(trimmed[2:], 8))
        elif re.fullmatch(r"0[bB][01]+", trimmed):
            value = float(int(trimmed[2:], 2))
        elif re.fullmatch(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?", trimmed):
            value = float(trimmed)
        else:
            return None
    except (ValueError, OverflowError):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return int(value) if value == int(value) and abs(value) < 1e21 else value


def _attribute(element: Element, name: str) -> str:
    lowered = name.lower()
    for local, value in element.attributes:
        if local.lower() == lowered:
            return value
    return ""


def _media_value(element: Element, word: str) -> str:
    """Tolerant lookup: attribute or child element whose local name equals (preferred) or contains ``word``."""
    wanted = word.lower()
    hit: tuple[bool, str] | None = None
    candidates = list(element.attributes) + [(child.name, child.text_content()) for child in element.children]
    for name, value in candidates:
        lowered = name.lower()
        if wanted not in lowered or not js_trim(value or ""):
            continue
        if hit is None or (lowered == wanted and not hit[0]):
            hit = (lowered == wanted, js_trim(value))
    return hit[1] if hit else ""


def _kids(element: Element, name: str) -> list[Element]:
    lowered = name.lower()
    return [child for child in element.children if child.name.lower() == lowered]


def _all(root: Element, name: str) -> list[Element]:
    """``getElementsByTagNameNS('*', name)``: on the document the root element is included, on an element only its descendants."""
    return [element for element in root.descendants() if name == "*" or element.name == name]


def _strip_html(text: str | None) -> str:
    return js_trim(_WS_RUN.sub(" ", _TAG.sub(" ", text or "")))


def _decode_entity(match: re.Match[str]) -> str:
    decimal, hexadecimal, named = match.group(1), match.group(2), match.group(3)
    if named:
        return _ENTITIES.get(named, match.group(0))
    code_point = int(decimal, 10) if decimal else int(hexadecimal, 16)
    if 0 < code_point <= 0x10FFFF and not 0xD800 <= code_point <= 0xDFFF:
        return chr(code_point)
    return match.group(0)


def _clean_label(text: str | None) -> str:
    """``stripHtml`` + single-pass decode of numeric and common named entities (labels only, never logic)."""
    return js_trim(_WS_RUN.sub(" ", _ENTITY.sub(_decode_entity, _strip_html(text))))


def _utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


# ---------------------------------------------------------------- form display logic


def _parse_form_display_logic(document: _Document, forms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    direct: list[dict[str, Any]] = []
    known = {form["id"] for form in forms}
    for element in _all(document, "FormDisplayLogicConditions"):
        logic = _attribute(element, "control_condition")
        forms_events = _attribute(element, "forms_events")
        if not logic or not forms_events:
            continue
        chosen: dict[str, None] = {}
        pairs: list[dict[str, str]] = []
        for piece in forms_events.split(","):
            parts = js_trim(piece).split(":")
            form_id = parts.pop()
            if form_id in known:
                chosen[form_id] = None
                if parts:
                    pairs.append({"event": ":".join(parts), "form": form_id})
        if chosen:
            direct.append({"logic": logic, "forms": list(chosen), "formEvents": pairs})
    if direct:
        return direct

    identifiers: dict[str, str] = {}
    for form in forms:
        identifiers[form["id"]] = form["id"]
        identifiers[form["label"]] = form["id"]
    candidates = [element for element in _all(document, "*") if re.search("FormDisplayLogic", element.name, _ASCII_IGNORE_CASE)]

    def texts(element: Element) -> list[str]:
        found: list[str] = [value for _name, value in element.attributes]
        for child in element.descendants():
            found.extend(value for _name, value in child.attributes)
            if not child.children:
                found.append(child.text_content())
        if not element.children:
            found.append(element.text_content())
        trimmed = [js_trim(item) for item in found]
        return [item for item in trimmed if item]

    def rule(element: Element) -> dict[str, Any] | None:
        values = texts(element)
        with_brackets = [item for item in values if re.search(r"\[[^\]]+\]", item)]
        ordered = sorted(with_brackets, key=lambda item: -_utf16_length(item))
        logic = ordered[0] if ordered else None
        chosen: dict[str, None] = {}
        for item in values:
            for piece in re.split(r"[,;|]", item):
                form_id = identifiers.get(js_trim(piece))
                if form_id is not None:
                    chosen[form_id] = None
        return {"logic": logic, "forms": list(chosen)} if logic and chosen else None

    found = []
    for element in candidates:
        result = rule(element)
        if result is not None:
            found.append((element, result))
    deepest = [pair for pair in found if not any(other[0] is not pair[0] and pair[0].contains(other[0]) for other in found)]
    seen = set()
    rules: list[dict[str, Any]] = []
    for _element, result in deepest:
        key = result["logic"] + "|" + ",".join(result["forms"])
        if key in seen:
            continue
        seen.add(key)
        rules.append(result)
    return rules


# ---------------------------------------------------------------- logic outside fields

_LOGIC_KINDS = [
    ("survey-queue", re.compile("SurveyQueue", _ASCII_IGNORE_CASE)), ("alert", re.compile("Alert", _ASCII_IGNORE_CASE)),
    ("scheduler", re.compile("Scheduler", _ASCII_IGNORE_CASE)), ("report", re.compile("Report", _ASCII_IGNORE_CASE)),
    ("dashboard", re.compile("Dashboard", _ASCII_IGNORE_CASE)), ("econsent", re.compile("EConsent", _ASCII_IGNORE_CASE)),
    ("pdf-snapshot", re.compile("PdfSnapshot", _ASCII_IGNORE_CASE)),
]
_LOGIC_MATCH = re.compile("Alert|SurveyQueue|Scheduler|Report|Dashboard|EConsent|PdfSnapshot", _ASCII_IGNORE_CASE)
_FORM_DISPLAY_LOGIC = re.compile("FormDisplayLogic", _ASCII_IGNORE_CASE)
_LABEL_NAME = re.compile("(name|title|label)$", _ASCII_IGNORE_CASE)
_FORM_WORD = re.compile("form", _ASCII_IGNORE_CASE)


def _is_logic_element(local_name: str) -> bool:
    return bool(_LOGIC_MATCH.search(local_name)) and not _FORM_DISPLAY_LOGIC.search(local_name)


def _parse_logic_sources(document: _Document) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    counts: dict[str, int] = {}

    def process(element: Element) -> None:
        local_name = element.name
        if not _is_logic_element(local_name):
            return
        label = ""
        values: list[str] = []
        for name, value in element.attributes:
            if not label and _LABEL_NAME.search(name) and not _FORM_WORD.search(name) and js_trim(value):
                label = js_trim(value)
            else:
                values.append(value)
        values.extend(element.text_nodes())

        def walk(parent: Element) -> None:
            for child in parent.children:
                if _is_logic_element(child.name):
                    process(child)
                    continue
                values.extend(value for _name, value in child.attributes)
                if not child.children:
                    values.append(child.text_content())
                else:
                    values.extend(child.text_nodes())
                    walk(child)

        walk(element)
        logics = [js_trim(value) for value in values]
        logics = [value for value in logics if value and extract_refs(value)]
        if not logics:
            return
        logic = "\n".join(logics)
        references = list(dict.fromkeys(token.name for token in extract_refs(logic)))
        kind = "other"
        for candidate, pattern in _LOGIC_KINDS:
            if pattern.search(local_name):
                kind = candidate
                break
        counts[kind] = counts.get(kind, 0) + 1
        out.append({"id": kind + "-" + str(counts[kind]), "kind": kind, "label": label or local_name, "logic": logic, "refs": references})

    for element in _all(document, "*"):
        if not _is_logic_element(element.name):
            continue
        ancestor = element.parent
        nested = False
        while ancestor is not None and not isinstance(ancestor, _Document):
            if _is_logic_element(ancestor.name):
                nested = True
                break
            ancestor = ancestor.parent
        if not nested:
            process(element)
    return out


# ---------------------------------------------------------------- missing data codes


def _missing_data_entries(document: _Document) -> list[tuple[str, str | None]]:
    elements = _all(document, "MissingDataCodes")
    text = elements[0].text_content() if elements else ""
    entries: list[tuple[str, str | None]] = []
    for entry in re.split(r"\r?\n|\\n", text):
        comma = entry.find(",")
        entries.append((js_trim(entry), None) if comma < 0 else (js_trim(entry[:comma]), js_trim(entry[comma + 1:])))
    return entries


# ---------------------------------------------------------------- the parser


def _parse_checkbox_choices(raw: str) -> list[dict[str, str]]:
    if not raw:
        return []
    choices = []
    for piece in raw.split("|"):
        index = piece.find(",")
        choices.append({"code": js_trim(piece[:index]), "label": js_trim(piece[index + 1:])})
    return choices


def parse_odm(text: str) -> ParsedOdmJson:
    """Parse an ODM / REDCap project XML string into a ``ParsedODM`` dict; raise ``ValueError`` when it is not usable."""
    document = _parse_document(text)
    root = document.children[0]
    if not _all(document, "ItemDef"):
        raise ValueError("No <ItemDef> elements found – is this a REDCap project XML / ODM metadata export?")

    studies = _all(document, "Study")
    project_name = ""
    if studies:
        study = studies[0]
        named = (_all(study, "ProtocolName") or _all(study, "StudyName") or [None])[0]
        project_name = js_trim(named.text_content()) if named is not None else ""
        if not project_name:
            project_name = _attribute(study, "OID")
    redcap_version = _attribute(root, "RedcapVersion") or _attribute(root, "SourceSystemVersion")

    code_lists: dict[str, list[dict[str, str]]] = {}
    for code_list in _all(document, "CodeList"):
        checkbox = _parse_checkbox_choices(_attribute(code_list, "CheckboxChoices"))
        if checkbox:
            code_lists[_attribute(code_list, "OID")] = checkbox
            continue
        items = []
        for item in _all(code_list, "CodeListItem"):
            translated = _all(item, "TranslatedText")
            items.append({"code": _attribute(item, "CodedValue"), "label": js_trim(translated[0].text_content()) if translated else ""})
        code_lists[_attribute(code_list, "OID")] = items

    group_items: dict[str, list[str]] = {}
    for group in _all(document, "ItemGroupDef"):
        group_items[_attribute(group, "OID")] = [_attribute(reference, "ItemOID") for reference in _kids(group, "ItemRef")]
    forms: list[dict[str, Any]] = []
    item_form: dict[str, dict[str, Any]] = {}
    form_definitions = _all(document, "FormDef")
    for definition in form_definitions:
        oid = _attribute(definition, "OID")
        form_id = _attribute(definition, "FormName") or (oid[5:] if oid.startswith("Form.") else oid)
        form = {
            "id": form_id, "label": _attribute(definition, "Name") or form_id,
            "repeating": bool(re.match("y", _attribute(definition, "Repeating"), _ASCII_IGNORE_CASE)), "fields": [],
        }
        for reference in _kids(definition, "ItemGroupRef"):
            for item_oid in group_items.get(_attribute(reference, "ItemGroupOID"), []):
                if item_oid not in item_form:
                    item_form[item_oid] = form
        forms.append(form)
    no_form: dict[str, Any] = {"id": "(no form)", "label": "(no form)", "repeating": False, "fields": []}
    repeating_instruments = [
        {
            "form": _attribute(element, "RepeatInstrument") or _attribute(element, "FormName"),
            "event": _attribute(element, "UniqueEventName"), "label": _attribute(element, "CustomLabel"),
        }
        for element in _all(document, "RepeatingInstrument")
    ]

    fields: list[dict[str, Any]] = []
    seen_variables = set()
    for item in _all(document, "ItemDef"):
        oid = _attribute(item, "OID")
        variable = _attribute(item, "Variable") or _attribute(item, "Name") or oid
        plain_elements = _all(item, "TranslatedText")
        plain_text = _strip_html(plain_elements[0].text_content()) if plain_elements else ""
        formatted = None
        if not plain_text:
            for candidate in _all(item, "FormattedTranslatedText"):
                if _clean_label(candidate.text_content()):
                    formatted = candidate
                    break
        calc = _attribute(item, "Calculation")
        if not calc:
            for name, value in item.attributes:
                if re.search("calc", name, _ASCII_IGNORE_CASE) and not re.search("type", name, _ASCII_IGNORE_CASE):
                    calc = value
            for child in item.children:
                if re.search("calc", child.name, _ASCII_IGNORE_CASE) and not child.children:
                    calc = calc or child.text_content()
        references = _kids(item, "CodeListRef")
        choices = (code_lists.get(_attribute(references[0], "CodeListOID")) or []) if references else []
        media = {
            "inlineImage": _media_value(item, "InlineImage"),
            "videoUrl": _media_value(item, "VideoUrl"),
            "videoInline": bool(re.fullmatch("y|yes|true|1", _media_value(item, "VideoDisplayInline"), _ASCII_IGNORE_CASE)),
        }
        field: dict[str, Any] = {
            "variable": variable,
            "oid": oid,
            "type": _attribute(item, "FieldType") or _attribute(item, "DataType"),
            "label": plain_text or _clean_label(formatted.text_content() if formatted is not None else ""),
            "section": _strip_html(_attribute(item, "SectionHeader")),
            "note": _strip_html(_attribute(item, "FieldNote")),
            "branching": _attribute(item, "BranchingLogic"),
            "calc": calc or "",
            "annotation": _attribute(item, "FieldAnnotation"),
            "validation": _attribute(item, "TextValidationType"),
            "required": bool(re.match("y", _attribute(item, "RequiredField"), _ASCII_IGNORE_CASE)),
            "choices": [dict(choice) for choice in choices],
            "media": media,
            "form": "",
        }
        # checkbox fields are exported as one ItemDef per option: merge by variable
        if variable in seen_variables:
            continue
        seen_variables.add(variable)
        checkbox_raw = _attribute(item, "CheckboxChoices")
        if checkbox_raw and not field["choices"]:
            field["choices"] = _parse_checkbox_choices(checkbox_raw)
        form = item_form.get(oid) or no_form
        field["form"] = form["id"]
        form["fields"].append(variable)
        fields.append(field)
    if no_form["fields"]:
        forms.append(no_form)
    form_logic = _parse_form_display_logic(document, forms)

    form_by_oid: dict[str, str | None] = {}
    for index, definition in enumerate(form_definitions):
        form_by_oid[_attribute(definition, "OID")] = forms[index]["id"] if index < len(forms) else None
    events: list[dict[str, Any]] = []
    for definition in _all(document, "StudyEventDef"):
        oid = _attribute(definition, "OID")
        event: dict[str, Any] = {
            "id": _attribute(definition, "UniqueEventName") or (oid[6:] if oid.startswith("Event.") else oid),
            "label": _attribute(definition, "Name") or oid,
            "arm": _attribute(definition, "ArmNum"),
            "armName": _attribute(definition, "ArmName"),
            "repeating": bool(re.match("y", _attribute(definition, "Repeating"), _ASCII_IGNORE_CASE)),
        }
        for key, attribute in (("dayOffset", "DayOffset"), ("offsetMin", "OffsetMin"), ("offsetMax", "OffsetMax")):
            number = _number_or_none(_attribute(definition, attribute))
            if number is not None:
                event[key] = number
        event["forms"] = [
            form_id for form_id in (form_by_oid.get(_attribute(reference, "FormOID")) for reference in _all(definition, "FormRef")) if form_id
        ]
        events.append(event)
    arms: list[dict[str, str]] = []
    for event in events:
        if event["arm"] and not any(arm["num"] == event["arm"] for arm in arms):
            arms.append({"num": event["arm"], "name": event["armName"] or "Arm " + event["arm"]})

    entries = _missing_data_entries(document)
    return cast(ParsedOdmJson, {
        "projectName": project_name or "REDCap project",
        "redcapVersion": redcap_version,
        "forms": forms,
        "fields": fields,
        "formLogic": form_logic,
        "logicSources": _parse_logic_sources(document),
        "events": events,
        "arms": arms,
        "repeatingInstruments": repeating_instruments,
        "missingDataCodes": [code for code, _label in entries if code != ""],
        "missingDataLabels": {code: label for code, label in entries if code != "" and label is not None},
    })
