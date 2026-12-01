"""Exports comparison cases for the REDCap oracle: the smoke test against a real project.

    uv run --no-project --python 3.14 python php-oracle/export_cases.py real-projects/x.xml [cases] [seed]

For a sample of (field, event) pairs it writes the field's branching logic (or calculation) and random values for what the logic reads.
The project is read by the Python ODM parser (python/redcap_display/odm.py); evaluation is done by php-oracle/oracle.php (REDCap's own
LogicTester) and by php-oracle/compare.py (the Python engine under test). The output goes to php-oracle/out/ (gitignored): with a real
project it must never be committed.
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))

from redcap_display.odm import parse_odm  # noqa: E402
from redcap_display.references import extract_refs  # noqa: E402

#: The fixed date "today" means for both engines (the PHP side freezes its clock to it).
ORACLE_TODAY = "2024-02-29"
MASK = 0xFFFFFFFF


def random_generator(start):
    """mulberry32, as the TypeScript exporter used, so a seed gives the cases it gave."""
    state = [start & MASK]

    def multiply(a, b):
        return (a * b) & MASK

    def next_value():
        state[0] = (state[0] + 0x6D2B79F5) & MASK
        mixed = multiply(state[0] ^ (state[0] >> 15), 1 | state[0])
        mixed = ((mixed + multiply(mixed ^ (mixed >> 7), 61 | mixed)) & MASK) ^ mixed
        return ((mixed ^ (mixed >> 14)) & MASK) / 4294967296

    return next_value


def validation_types(xml):
    """``redcap:TextValidationType`` per variable."""
    result = {}
    for match in re.finditer(r"<ItemDef\b[^>]*>", xml):
        tag = match.group(0)
        variable = re.search(r'redcap:Variable="([^"]*)"', tag)
        validation = re.search(r'redcap:TextValidationType="([^"]*)"', tag)
        if variable and validation and variable.group(1) and validation.group(1):
            result[variable.group(1)] = validation.group(1)
    return result


def main(arguments):
    if not arguments:
        raise SystemExit(__doc__)
    path, case_count, seed = arguments[0], int(arguments[1]) if len(arguments) > 1 else 2000, int(arguments[2]) if len(arguments) > 2 else 1
    xml = Path(path).read_text(encoding="utf-8")
    parsed = parse_odm(xml)
    validation = validation_types(xml)
    random = random_generator(seed)

    def pick(items):
        return items[int(random() * len(items))]

    field_by_name = {item["variable"]: item for item in parsed["fields"]}
    form_events = {}
    for event in parsed["events"]:
        for form in event["forms"]:
            form_events.setdefault(form, []).append(event["id"])
    event_ids = {event["id"] for event in parsed["events"]}

    def digits(count):
        return str(int(random() * 10 ** count)).zfill(count)

    record_id_field = parsed["fields"][0]["variable"]

    def random_value(item, index):
        if item["variable"] == record_id_field:
            return "c%d" % index
        if item["type"] == "file":
            return ""  # upload fields cannot hold a typed value
        if random() < 0.3:
            return [] if item["type"] == "checkbox" else ""
        if item["type"] == "checkbox":
            return [choice["code"] for choice in item["choices"] if random() < 0.4]
        if item["choices"]:
            return pick(item["choices"])["code"]
        if item["type"] in ("yesno", "truefalse"):
            return pick(["0", "1"])
        kind = validation.get(item["variable"], "")
        year = 1990 + int(random() * 40)
        date = "%d-%02d-%02d" % (year, 1 + int(random() * 12), 1 + int(random() * 28))
        if kind == "email":
            return "person" + digits(2) + "@example.com"
        if kind == "phone":
            return "(615) 322-" + digits(4)
        if kind == "zipcode":
            return digits(5)
        if kind in ("int", "integer"):
            return str(int(random() * 200) - 20)
        if re.match(r"^(number|float)", kind) or item["type"] in ("slider", "calc"):
            return "%.*f" % (int(random() * 3), random() * 100)
        # REDCap stores and imports dates as YYYY-MM-DD whatever the field's display format is
        if kind.startswith("date_"):
            return date
        if kind.startswith("datetime_seconds_"):
            return date + " 10:30:15"
        if kind.startswith("datetime_"):
            return date + " 10:30"
        if kind.startswith("time"):
            return str(10 + int(random() * 12)) + ":30"
        return pick(["yes", "no", "a", "Other", "12", "0", "3.5"])

    # candidate (field, event, logic) triples
    candidates = []
    for item in parsed["fields"]:
        if item.get("synthetic"):
            continue
        for event in form_events.get(item["form"], []):
            if item["branching"].strip():
                candidates.append((item, event, "branching", item["branching"]))
            if item["calc"].strip():
                candidates.append((item, event, "calc", item["calc"]))
    if not candidates:
        raise SystemExit("the project has no branching logic or calculation to compare")
    if len(candidates) >= case_count:
        chosen = [pick(candidates) for _ in range(case_count)]
    else:
        chosen = [candidates[index % len(candidates)] for index in range(case_count)]

    cases = []
    for index, (item, event_id, kind, logic) in enumerate(chosen):
        values = {}
        smart_kinds = []
        for token in extract_refs(logic):
            # `[event][field]`: the first token is the event when it is one and another reference follows
            if token.adjacent_next and token.name in event_ids:
                continue
            target = field_by_name.get(token.name)
            if target is None:
                if token.name not in smart_kinds:
                    smart_kinds.append(token.name)
                continue
            # which event: an immediately preceding event token, else the evaluated event; both are tried (cheap, harmless)
            targets = {event_id}
            for other in event_ids:
                if "[" + other + "][" + token.name in logic:
                    targets.add(other)
            for target_event in sorted(targets):
                if target_event not in form_events.get(target["form"], []):
                    continue
                values.setdefault(target_event, {}).setdefault(target["variable"], random_value(target, index))
        cases.append({"id": index, "kind": kind, "field": item["variable"], "event": event_id, "logic": logic, "values": values, "smart": smart_kinds})

    out_directory = Path(__file__).resolve().parent / "out"
    out_directory.mkdir(parents=True, exist_ok=True)
    (out_directory / "cases.json").write_text(json.dumps({"today": ORACLE_TODAY, "cases": cases}), encoding="utf-8")
    (out_directory / "project.json").write_text(json.dumps(parsed), encoding="utf-8")
    print("oracle cases written:", len(cases), "of", len(candidates), "candidates")


if __name__ == "__main__":
    main(sys.argv[1:])
