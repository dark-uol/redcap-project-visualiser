"""The specification the TypeScript model and parser left behind.

Until the TypeScript implementation was deleted (docs/python-first-plan.md, step 5), it was compared with Python over the sample project and
synthetic ones. These files are what it answered then, frozen, and the tests replay them against Python:

- ``golden/odm.json``: ODM documents and the ``ParsedODM`` the parser read from each (``xml`` null is the sample project), or the class of failure.
- ``golden/graph.json``: the dependency model and its analysis for four projects (``parsed`` null is the sample project).
- ``golden/scenarios.json``: what the TypeScript answered inside its own unit tests (embedding, section headers, event prefixes, smart variables, focus and
  expansion at every level, repeating instruments, form display logic, the detail panel and the tables), recorded call by call: the projects they built, the
  models, views, neighbours, node and link answers, edge-table searches, what-if structure, parsed documents and extracted references.
- ``golden/queries.json``: requests to ``Project.handle`` (view matrix, neighbours, node detail, form links, the edge table, CSV, what-if structure) and
  the answers. An ``expected`` object for ``node`` and ``fieldStructure`` lists only the keys the TypeScript answered.

Do not regenerate these from Python: a difference is a change of behaviour to decide on, not to record."""

import json
import unittest
from pathlib import Path

from redcap_display.graph import build_model, model_to_dict
from redcap_display.odm import parse_odm
from redcap_display.queries import Project
from redcap_display.references import extract_embeds, extract_refs, extract_smart

HERE = Path(__file__).resolve().parent
SAMPLE = HERE.parents[1] / "public" / "sample" / "sample.xml"
_cache = {}


def golden(name):
    if name not in _cache:
        _cache[name] = json.loads((HERE / "golden" / name).read_text(encoding="utf-8"))
    return _cache[name]


def sample_parsed():
    return parse_odm(SAMPLE.read_text(encoding="utf-8"))


def roundtrip(value):
    return json.loads(json.dumps(value))


class OdmGolden(unittest.TestCase):
    def test_every_document_reads_as_the_typescript_parser_did(self):
        entries = golden("odm.json")
        self.assertGreater(len(entries), 20)
        for entry in entries:
            xml = SAMPLE.read_text(encoding="utf-8") if entry["xml"] is None else entry["xml"]
            with self.subTest(xml=xml[:90]):
                if entry["kind"] == "error":
                    with self.assertRaises(ValueError) as caught:
                        parse_odm(xml)
                    message = str(caught.exception)
                    head = "Not valid XML" if message.startswith("Not valid XML") else message
                    self.assertEqual(head, entry["message"])
                else:
                    self.assertEqual(roundtrip(parse_odm(xml)), entry["parsed"])


class GraphGolden(unittest.TestCase):
    def test_model_and_analysis_match(self):
        entries = golden("graph.json")
        self.assertEqual([entry["name"] for entry in entries], ["sample", "synthetic", "quirks", "sample_with_cross_event_field"])
        for entry in entries:
            parsed = sample_parsed() if entry["parsed"] is None else entry["parsed"]
            actual = roundtrip(model_to_dict(build_model(parsed)))
            expected = entry["model"]
            with self.subTest(project=entry["name"]):
                for key in expected:
                    if key != "analysis":
                        self.assertEqual(actual[key], expected[key], key)
                for key in expected["analysis"]:
                    self.assertEqual(actual["analysis"][key], expected["analysis"][key], "analysis." + key)
                # object key order is part of the result for the maps the app iterates
                self.assertEqual(list(actual["analysis"]["chainLength"]), list(expected["analysis"]["chainLength"]))
                self.assertEqual(list(actual["analysis"]["degree"]), list(expected["analysis"]["degree"]))

    def test_the_quirks_really_occur_in_the_quirks_project(self):
        model = next(item for item in golden("graph.json") if item["name"] == "quirks")["model"]
        branching = [edge for edge in model["edges"] if edge["type"] == "branching"]
        self.assertTrue(any(e["from"] == "a" and e["to"] == "e" and e["cross"] and e["events"] == ["visit_arm_1"] for e in branching))
        self.assertTrue(any(e["from"] == "b" and e["to"] == "e" and e["cross"] for e in branching))
        self.assertTrue({"ghost_one", "nowhere", "ghost_two"} <= {ghost["variable"] for ghost in model["ghosts"]})
        self.assertGreater(len(model["selfRefs"]), 2)
        self.assertGreater(len(model["analysis"]["cycles"]), 0)


def contains(actual, expected):
    """Every key of an ``expected`` object is in ``actual`` with an equal value (lists and scalars compare whole)."""
    if isinstance(expected, dict):
        return all(key in actual and contains(actual[key], value) for key, value in expected.items())
    return actual == expected


class QueriesGolden(unittest.TestCase):
    def check(self, name):
        data = golden("queries.json")[name]
        parsed = sample_parsed() if data["parsed"] is None else data["parsed"]
        project = Project(parsed)
        kinds = {}
        for entry in data["entries"]:
            request, expected = entry["request"], entry["expected"]
            actual = roundtrip(project.handle(request))
            kinds[request["kind"]] = kinds.get(request["kind"], 0) + 1
            label = json.dumps(request)[:300]
            if request["kind"] in ("node", "fieldStructure"):
                self.assertTrue(contains(actual, expected), label)
            else:
                self.assertEqual(actual, expected, label)
        return kinds

    def test_the_sample_project(self):
        kinds = self.check("sample")
        self.assertGreater(kinds["view"], 50)

    def test_the_synthetic_project(self):
        kinds = self.check("synthetic")
        self.assertGreater(kinds["view"], 100)
        for kind in ("neighbors", "node", "link", "edges", "csv", "fieldStructure"):
            self.assertGreater(kinds[kind], 0, kind)

    def test_the_views_reach_the_interesting_branches(self):
        data = golden("queries.json")["synthetic"]
        views = [entry["expected"] for entry in data["entries"] if entry["request"]["kind"] == "view"]
        self.assertGreater(sum(1 for view in views if view["nodes"]), len(views) / 2)
        self.assertGreater(sum(1 for view in views if view.get("instances")), 5)
        for feature in ("mixed", "focusHidden", "expandedNodes"):
            self.assertGreater(sum(1 for view in views if view.get(feature)), 0, feature)
        self.assertGreater(sum(1 for view in views if view["groups"]), 0)
        self.assertGreater(sum(1 for view in views if any(edge.get("fieldLevel") for edge in view["edges"])), 0)

    def test_an_instance_id_and_a_form_box_id_read_as_their_form(self):
        data = golden("queries.json")["synthetic"]
        project = Project(data["parsed"])
        base = data["entries"][0]["request"]["filter"]
        form_filter = dict(base, level="form")
        ask = lambda identifier: project.handle({"kind": "neighbors", "id": identifier, "direction": "fup", "filter": form_filter})
        self.assertEqual(ask("f1@baseline_arm_1"), ask("f1"))
        self.assertEqual(ask("@form:f1"), ask("f1"))

    def test_the_instances_view_has_a_form_in_several_events_and_both_arms(self):
        data = golden("queries.json")["synthetic"]
        project = Project(data["parsed"])
        base = data["entries"][0]["request"]["filter"]
        view = project.handle({"kind": "view", "filter": dict(base, level="form", instances=True, groupBy="arm")})
        self.assertTrue(view["instances"])
        self.assertTrue(any(node["id"] == "f1@baseline_arm_1" for node in view["nodes"]))
        self.assertTrue(any(edge.get("crossArm") for edge in view.get("instEdges", [])))
        self.assertTrue(any(edge.get("mismatch") for edge in view["edges"]))


class ScenarioGolden(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = golden("scenarios.json")
        cls.projects = {}

    def project(self, key):
        if key not in self.projects:
            self.projects[key] = Project(self.data["projects"][key])
        return self.projects[key]

    def test_models_and_analyses(self):
        self.assertGreater(len(self.data["models"]), 40)
        for key, expected in self.data["models"].items():
            actual = roundtrip(model_to_dict(build_model(self.data["projects"][key])))
            with self.subTest(project=key):
                for part in expected:
                    if part != "analysis":
                        self.assertEqual(actual[part], expected[part], part)
                for part in expected["analysis"]:
                    self.assertEqual(actual["analysis"][part], expected["analysis"][part], "analysis." + part)

    def test_calls(self):
        kinds = {}
        for call in self.data["calls"]:
            kind = call["t"]
            kinds[kind] = kinds.get(kind, 0) + 1
            project = self.project(call["key"])
            label = json.dumps({k: v for k, v in call.items() if k not in ("expected",)})[:300]
            with self.subTest(call=label):
                if kind == "view":
                    self.assertEqual(roundtrip(project.handle({"kind": "view", "filter": call["request"]})), call["expected"])
                elif kind == "neighbors":
                    request = {"kind": "neighbors", "id": call["id"], "direction": call["direction"], "filter": call["filter"]}
                    self.assertEqual(roundtrip(project.handle(request)), call["expected"])
                elif kind == "node":
                    actual = roundtrip(project.handle({"kind": "node", "id": call["id"], "filter": call["filter"]}))
                    self.assertTrue(contains(actual, call["expected"]))
                elif kind == "link":
                    actual = roundtrip(project.handle({"kind": "link", "from": call["from"], "to": call["to"], "filter": call["filter"]}))
                    self.assertEqual(actual, call["expected"])
                elif kind == "edges":
                    actual = roundtrip(project.handle({"kind": "edges", "query": call["query"], "filter": call["filter"], "limit": call["limit"]}))
                    self.assertEqual(actual, call["expected"])
                elif kind == "structure":
                    request = {"kind": "fieldStructure", "id": call["id"], "derive": call["derive"], "event": call["event"]}
                    self.assertTrue(contains(roundtrip(project.handle(request)), call["expected"]))
                else:
                    self.fail("unknown call " + kind)
        for kind in ("view", "node", "link", "edges", "structure"):
            self.assertGreater(kinds.get(kind, 0), 0, kind)

    def test_documents(self):
        for entry in self.data["odm"]:
            with self.subTest(xml=entry["xml"][:90]):
                if entry["kind"] == "error":
                    with self.assertRaises(ValueError):
                        parse_odm(entry["xml"])
                else:
                    self.assertEqual(roundtrip(parse_odm(entry["xml"])), entry["parsed"])

    def test_extracted_references(self):
        for text, expected in self.data["refs"].items():
            with self.subTest(text=text[:80]):
                actual = [{"name": t.name, "code": t.code, "mod": t.mod, "adjacent_next": t.adjacent_next} for t in extract_refs(None if text == "\u0000none" else text)]
                self.assertEqual(actual, expected)
        for text, expected in self.data["embeds"].items():
            with self.subTest(embeds=text[:80]):
                self.assertEqual([{"name": t.name, "mod": t.mod} for t in extract_embeds(text)], expected)
        for text, expected in self.data["smart"].items():
            with self.subTest(smart=text[:80]):
                self.assertEqual(extract_smart(text), expected)


if __name__ == "__main__":
    unittest.main()
