"""Replays REDCap's own browser results (tests/redcap_browser_vectors.json, made by php-oracle/) through redcap_display.browser.

For every logic REDCap's page JavaScript ran (branching: shown or hidden; calculation: the value written into the field) it asks the
Python module for the same page and compares. Verdicts: match, MISMATCH, error (the page's JavaScript threw and so does the module),
unknown (the module declines, with the reason), page error (REDCap's JavaScript threw and the module did not).
"""

from collections import Counter

from redcap_display.browser_page import BrowserProject, _page_calcdate, build_page, piped_environment, piped_smart
from redcap_display.visibility import build_model
from redcap_display.browser import BrowserField, BrowserPage, evaluate, shown, stored
from tests.redcap_replay import load as load_vectors

ENVIRONMENT_SMART = ("user-name", "project-id", "redcap-version", "is-form", "is-survey", "record-dag-name", "record-dag-id", "record-dag-label", "event-id")
#: where the recorded REDCap ran; the page vectors do not hold it, the caller supplies it (a plain value, as ``Engine`` takes it)
BASE_URL = "http://localhost/work/"


def plain_environment(smart: dict[str, str]) -> dict[str, str]:
    """The environment smart variables of a recorded page, as plain values (what ``Engine`` and ``piped_environment`` take): the vector file
    holds them as the page does, a text quoted (``'alice'``) and a number bare (``1``); the quotes are taken off the text."""
    plain = {}
    for name in ENVIRONMENT_SMART:
        if name in smart:
            text = smart[name]
            plain[name] = text[1:-1] if len(text) >= 2 and text[0] == text[-1] == "'" else text
    return plain

#: the classic project's pages (no events); the server vectors of the same project hold the model the pages are built from
CLASSIC_VECTORS = "redcap_classic_browser_vectors.json"
SERVER_VECTORS = {"redcap_browser_vectors.json": "redcap_vectors.json", "redcap_classic_browser_vectors.json": "redcap_classic_vectors.json",
                  "redcap_norepeat_browser_vectors.json": "redcap_norepeat_vectors.json", "redcap_crossevent_browser_vectors.json": "redcap_crossevent_vectors.json"}


def load(vectors_file: str = "redcap_browser_vectors.json"):
    return load_vectors(vectors_file)


def project_of(vectors_file: str):
    """The model of the project the browser vectors file were recorded on."""
    return BrowserProject(build_model(load_vectors(SERVER_VECTORS[vectors_file])["project"]))


def noon(data) -> str:
    """The page's clock in the recordings: noon of the recorded day."""
    return data["today"] + " 12:00:00"


def saved_instances(record) -> dict[tuple[str, str], list[int]]:
    """``{(event, form): sorted instance numbers}`` of a recorded record's repeating rows."""
    return {(event, form): sorted(int(number) for number in numbered) for event, forms in record["repeat"].items() for form, numbered in forms.items()}


def replay(data=None, build=False, vectors_file: str = "redcap_browser_vectors.json") -> tuple[Counter, list[dict]]:
    """``build``: give the module pages it builds from the records (``browser_page``), not the inputs REDCap rendered."""
    data = data or load(vectors_file)
    fields = {name: BrowserField(info["form"], info["type"], info["validation"] or "", tuple(info.get("codes", []))) for name, info in data["fields"].items()}
    codes = set(data["missingDataCodes"])
    spec_records = {record["name"]: record for record in data.get("records", [])}
    saved = {name: saved_instances(record) for name, record in spec_records.items()}
    repeating_forms = {tuple(pair) for pair in data["repeatingForms"]}
    repeating_events = set(data["repeatingEvents"])
    events_of_form = {form: set(events) for form, events in data["eventsOfForm"].items()}
    project = project_of(vectors_file)
    records = {name: {"values": record["events"], "instances": record["repeat"]} for name, record in spec_records.items()}
    tally: Counter = Counter()
    rows: list[dict] = []
    for page_data in data["pages"]:
        # One page object per page: evaluation only reads it (``mode`` is set for each result below, nothing is written back into the inputs).
        page = BrowserPage(
            event=page_data["event"], form=page_data["form"], instance=page_data["instance"] or 1, inputs=page_data["inputs"], fields=fields,
            repeating_forms=repeating_forms, repeating_events=repeating_events, events_of_form=events_of_form, missing_codes=codes,
            smart=page_data.get("smart"), today=data["today"], now=noon(data), saved_instances=saved.get(page_data["record"]),
            longitudinal=bool(project.model.events),
        )
        if build:
            page = build_page(
                project, records[page_data["record"]], page_data["event"], page_data["form"], page_data["instance"],
                today=data["today"], now=noon(data), smart=page_data.get("smart"), record_name=page_data["record"],
            )
        for result in page_data["results"]:
            calculation = result["kind"] != "branching"
            page.mode = "calculation" if calculation else "branching"
            logic = result["logic"]
            evaluated = _page_calcdate(project, project.fields[result["field"]], logic) if result["kind"] == "calcdate" else logic   # the vector holds the bare arguments
            outcome = evaluate(evaluated, page)
            browser_threw = result["status"] != "ok"
            if outcome.status == "unknown":
                verdict = "unknown"
            elif browser_threw:
                verdict = "error" if outcome.status == "error" else "MISMATCH"
            elif outcome.status == "error":
                verdict = "MISMATCH"
            elif not calculation:
                verdict = "match" if shown(outcome) == result["shown"] else "MISMATCH"
            else:
                verdict = "match" if stored(outcome, result["kind"] == "calc") == result["value"] else "MISMATCH"
            tally[verdict] += 1
            rows.append(
                {
                    "record": page_data["record"], "form": page_data["form"], "field": result["field"], "verdict": verdict, "logic": logic,
                    "kind": result["kind"], "event": page_data["event"], "instance": page_data["instance"], "reason": outcome.reason,
                    "expected": result.get("shown", result.get("value")), "got": shown(outcome) if not calculation else stored(outcome, result["kind"] == "calc"),
                }
            )
    return tally, rows


if __name__ == "__main__":
    import sys

    counts, details = replay(build="--build" in sys.argv)
    print(dict(counts))
    if "--show" in sys.argv:
        seen = set()
        for row in details:
            if row["verdict"] in ("MISMATCH",) and (row["logic"], row["kind"]) not in seen:
                seen.add((row["logic"], row["kind"]))
                print(row["kind"], "|", row["logic"][:90], "| expected", row["expected"], "got", row["got"], row["reason"])
    if "--unknown" in sys.argv:
        print(Counter(row["reason"] for row in details if row["verdict"] == "unknown").most_common(40))


def replay_pages(data=None, vectors_file: str = "redcap_browser_vectors.json") -> tuple[Counter, list[dict]]:
    """The whole page at once, as the engine does it (calculations chained), against REDCap's results; and the built inputs against REDCap's."""
    from redcap_display.browser_page import evaluate_page

    data = data or load(vectors_file)
    project = project_of(vectors_file)
    spec_records = {record["name"]: record for record in data["records"]}
    records = {name: {"values": record["events"], "instances": record["repeat"]} for name, record in spec_records.items()}
    tally: Counter = Counter()
    rows: list[dict] = []
    for page_data in data["pages"]:
        saved = saved_instances(spec_records[page_data["record"]])
        environment = {**plain_environment(page_data["smart"]), "redcap-base-url": BASE_URL}  # where REDCap runs: the caller's to supply
        smart = piped_smart(project, page_data["record"], page_data["event"], page_data["form"], page_data["instance"], saved, piped_environment(environment))
        for name, text in page_data["smart"].items():
            if name in ENVIRONMENT_SMART:   # copied from the vectors into the environment above: comparing them would always match
                tally["smart supplied"] += 1
                continue
            tally["smart match" if smart.get(name) == text else "smart DIFFER"] += 1
        page = build_page(
            project, records[page_data["record"]], page_data["event"], page_data["form"], page_data["instance"],
            today=data["today"], now=noon(data), smart=smart, record_name=page_data["record"],
        )
        for hf in set(page_data["inputs"]) | set(page.inputs):
            expected, built = page_data["inputs"].get(hf, {}), page.inputs.get(hf, {})
            for name in set(expected) | set(built):
                tally["inputs match" if expected.get(name) == built.get(name) else "inputs DIFFER"] += 1
        by_field = {(r["field"]): r for r in evaluate_page(project, page)}
        for result in page_data["results"]:
            got = by_field.get(result["field"])
            if got is None:
                tally["not run"] += 1
                continue
            if got["status"] == "unknown":
                tally["unknown"] += 1
            elif result["status"] != "ok":
                tally["error" if got["status"] == "error" else "MISMATCH"] += 1
            elif got["status"] == "error":
                tally["MISMATCH"] += 1
            else:
                same = got["shown"] == result["shown"] if result["kind"] in ("branching",) and "shown" in result else got["value"] == result.get("value")
                tally["match" if same else "MISMATCH"] += 1
                if not same:
                    rows.append({"logic": result["logic"], "field": result["field"], "expected": result.get("shown", result.get("value")), "got": got.get("shown", got.get("value"))})
    return tally, rows
