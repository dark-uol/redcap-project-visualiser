"""The queries over the dependency model (queries.py) and the engine's request handlers. The TypeScript parity is in test/queriesParity.test.ts;
these pin behaviour on small projects that can be read, and that the answers are plain JSON."""

import json
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

from redcap_display.engine import Engine
from redcap_display.graph import build_model
from redcap_display.queries import (
    MAX_FOCUS_DEPTH, Project, ViewOptions, build_view, calculation_chain_of, controllers_of, dependents_of, events_to_evaluate, focus_reach, neighbors,
    to_csv,
)

SAMPLE = Path(__file__).resolve().parents[2] / "public" / "sample" / "sample.xml"


def field(variable, form="f1", **extra):
    base = {"variable": variable, "oid": variable, "type": "text", "label": "", "section": "", "note": "", "branching": "", "calc": "",
            "annotation": "", "required": False, "choices": [], "validation": "", "form": form}
    base.update(extra)
    return base


def project(fields, **extra):
    forms = [{"id": "f1", "label": "Form one", "repeating": False, "fields": []}, {"id": "f2", "label": "Form two", "repeating": False, "fields": []}]
    for item in fields:
        for form in forms:
            if form["id"] == item["form"]:
                form["fields"].append(item["variable"])
    parsed = {"projectName": "t", "redcapVersion": "", "forms": forms, "fields": fields, "formLogic": [], "logicSources": [], "events": [],
              "arms": [], "repeatingInstruments": [], "missingDataCodes": []}
    parsed.update(extra)
    return parsed


def event(name, forms=("f1", "f2"), arm="1"):
    return {"id": name, "label": name, "arm": arm, "armName": "", "repeating": False, "forms": list(forms)}


class FocusReach(unittest.TestCase):
    def test_depth_and_direction(self):
        edges = [("a", "b"), ("b", "c"), ("c", "d")]
        self.assertEqual(focus_reach(edges, "b", "both", 1), {"a", "b", "c"})
        self.assertEqual(focus_reach(edges, "b", "up", 5), {"a", "b"})
        self.assertEqual(focus_reach(edges, ["a"], "down", 2), {"a", "b", "c"})

    def test_the_upward_and_downward_walks_share_one_reached_set(self):
        # x is found going up (x -> s), so going down it is not walked through, and y behind it is never reached: the TypeScript's quirk
        edges = [("s", "x"), ("x", "s"), ("x", "y")]
        self.assertEqual(focus_reach(edges, "s", "both", 5), {"s", "x"})
        self.assertEqual(focus_reach(edges, "s", "down", 5), {"s", "x", "y"})

    def test_a_long_chain_does_not_recurse(self):
        edges = [(f"n{i}", f"n{i + 1}") for i in range(20000)]
        self.assertEqual(len(focus_reach(edges, "n0", "down", 50000)), 20001)


class Views(unittest.TestCase):
    def setUp(self):
        self.model = build_model(project([
            field("a"), field("b", branching="[a] = 1"), field("c", "f2", branching="[b] = 1 and [ghost] = 2"), field("d", "f2", calc="[a] + [c]"),
        ]))

    def view(self, **filter_):
        return build_view(self.model, ViewOptions.from_json(filter_))

    def test_field_view_is_plain_json_with_every_field(self):
        view = self.view(level="field")
        self.assertEqual([node["id"] for node in view["nodes"]], ["a", "b", "c", "d"])
        json.dumps(view)

    def test_edges_carry_no_expression_and_no_accumulators(self):
        for level in ("field", "form"):
            for edge in self.view(level=level)["edges"]:
                self.assertLessEqual(set(edge), {"from", "to", "types", "count", "byType", "fieldLevel"})

    def test_form_view_counts_distinct_dependent_fields(self):
        edges = self.view(level="form")["edges"]
        self.assertEqual([(edge["from"], edge["to"], edge["count"]) for edge in edges], [("f1", "f2", 2)])

    def test_an_empty_explore_set_is_an_exploration_that_shows_nothing(self):
        view = self.view(level="field", explore={"level": "field", "inst": False, "set": []})
        self.assertEqual((view["nodes"], view["edges"]), ([], []))

    def test_ghost_nodes_only_with_show_missing(self):
        self.assertNotIn("ghost", [node["id"] for node in self.view(level="field")["nodes"]])
        shown = self.view(level="field", showMissing=True)
        self.assertEqual([node["kind"] for node in shown["nodes"] if node["id"] == "ghost"], ["missing"])

    def test_focus_hides_what_lies_beyond_the_depth(self):
        view = self.view(level="field", focus="b", focusDir="down", focusDepth=1)
        self.assertEqual(sorted(node["id"] for node in view["nodes"]), ["b", "c"])
        self.assertEqual(view["focusHidden"], 1)  # d is two hops away

    def test_forms_none_is_an_empty_view(self):
        self.assertEqual(Project(project([field("a")])).view({"level": "form", "formsNone": True}), {"level": "form", "nodes": [], "edges": [], "groups": []})


class Instances(unittest.TestCase):
    def setUp(self):
        self.parsed = project([field("a"), field("b", "f2", branching="[a] = 1")], events=[event("e1"), event("e2", ("f1",))])

    def test_a_form_in_two_events_becomes_two_instance_nodes(self):
        view = Project(self.parsed).view({"level": "form", "instances": True, "types": ["branching"]})
        self.assertTrue(view["instances"])
        self.assertEqual(sorted(node["id"] for node in view["nodes"]), ["f1@e1", "f1@e2", "f2"])
        self.assertEqual([(edge["from"], edge["to"]) for edge in view["instEdges"]], [("f1@e1", "f2")])

    def test_neighbours_accept_instance_ids(self):
        model = build_model(self.parsed)
        options = ViewOptions.from_json({"level": "form", "instances": True})
        self.assertEqual(neighbors(model, options, "f2", "up"), ["f1@e1"])
        self.assertEqual(neighbors(model, options, "f1@e1", "down"), ["f2"])
        self.assertEqual(neighbors(model, options, "f1@e2", "fdown"), neighbors(model, options, "f1", "fdown"))  # the form part of the id
        self.assertEqual(neighbors(model, options, "nothing@here", "fup"), [])


class Structure(unittest.TestCase):
    def setUp(self):
        self.model = build_model(project([
            field("a"), field("p", calc="[a] * 2"), field("q", calc="[p] + 1"), field("r", branching="[q] > 3"), field("s", branching="[a] = 1"),
            field("loop1", calc="[loop2]"), field("loop2", calc="[loop1]"),
        ]))

    def test_dependents_follow_calculations_only_when_asked(self):
        self.assertEqual(dependents_of(self.model, "a"), ["s"])
        self.assertEqual(dependents_of(self.model, "a", True), ["s", "r"])

    def test_controllers_are_listed_with_their_depth(self):
        self.assertEqual(controllers_of(self.model, "r"), [{"variable": "q", "depth": 1}])
        self.assertEqual(controllers_of(self.model, "r", True), [{"variable": "q", "depth": 1}, {"variable": "p", "depth": 2}, {"variable": "a", "depth": 3}])

    def test_the_chain_lists_inputs_first_and_survives_a_cycle(self):
        self.assertEqual(calculation_chain_of(self.model, "r"), ["a", "p", "q"])
        self.assertEqual(sorted(calculation_chain_of(self.model, "loop1")), ["loop1", "loop2"])

    def test_a_long_calculation_chain_does_not_recurse(self):
        fields = [field("v0")] + [field(f"v{i}", calc=f"[v{i - 1}] + 1") for i in range(1, 6000)] + [field("last", branching="[v5999] = 1")]
        model = build_model(project(fields))
        chain = calculation_chain_of(model, "last")
        self.assertEqual((len(chain), chain[0], chain[-1]), (6000, "v0", "v5999"))

    def test_events_to_evaluate(self):
        model = build_model(project([field("a"), field("b", "f2")], events=[event("e1", ("f1",)), event("e2", ("f2",))]))
        self.assertEqual(events_to_evaluate(model, "b", None), [None])
        self.assertEqual(events_to_evaluate(model, "b", "e1"), ["e2"])
        self.assertEqual(events_to_evaluate(model, "a", "e1"), ["e1"])
        self.assertEqual(events_to_evaluate(model, "ghost", "e1"), ["e1"])


class TableAndCsv(unittest.TestCase):
    def setUp(self):
        self.project = Project(project([field("a"), field("b", branching='[a] = "x"'), field("c", "f2", branching="[b] = 1")]))

    def test_rows_have_stable_ids_and_the_total_counts_all_matches(self):
        everything = self.project.edges("", {"types": ["branching"]}, 1)
        self.assertEqual((everything["total"], len(everything["rows"]), everything["rows"][0]["id"]), (2, 1, 0))
        found = self.project.edges("F2", {"types": ["branching"]}, 10)
        self.assertEqual([(row["id"], row["from"], row["to"], row["fromForm"], row["toForm"]) for row in found["rows"]], [(1, "b", "c", "f1", "f2")])

    def test_the_search_covers_the_logic_text_and_ignores_surrounding_space(self):
        self.assertEqual(self.project.edges('  = "X"  ', {}, 10)["total"], 1)

    def test_csv_quotes_every_cell_with_crlf_line_ends(self):
        text = self.project.csv(["branching"])
        self.assertEqual(text.split("\r\n")[0], '"source_field","source_form","dependent_field","dependent_form","dependency_type","expression"')
        self.assertIn('"a","f1","b","f1","branching","[a] = ""x"""', text)
        self.assertTrue(text.endswith("\r\n"))

    def test_csv_names_a_logic_source_by_its_label(self):
        model = build_model(project([field("a")], logicSources=[{"id": "1", "kind": "alert", "label": "Alert", "logic": "[a] = 1", "refs": []}]))
        self.assertIn('"a","f1","Alert","","logic source: alert","[a] = 1"', to_csv(model, model.edges))


class Detail(unittest.TestCase):
    def test_node_reply_is_unfiltered_but_linked_fields_follow_the_filter(self):
        parsed = project([field("a"), field("b", branching="[a] = 1 and [ghost] = 1"), field("c", "f2", label="[a]")])
        reply = Project(parsed).node("a", {"types": ["branching"]})
        self.assertEqual(sorted(edge["type"] for edge in reply["outgoing"]), ["branching", "piping"])
        self.assertEqual((reply["neighbors"]["down"], reply["neighbors"]["up"]), (["b"], []))
        form_reply = Project(parsed).node("f1", {"types": ["branching"]})
        self.assertEqual(form_reply["linkedFields"], ["a", "b"])
        self.assertEqual((reply["linkedFields"], reply["crossFormEdges"], reply["eventEdges"]), ([], [], {"readFromEvent": [], "readsOtherEvents": []}))
        self.assertEqual([edge["type"] for edge in form_reply["crossFormEdges"]], ["piping"])
        self.assertTrue(all("expr" in edge and "id" in edge for edge in reply["outgoing"]))

    def test_link_groups_edges_by_dependent(self):
        link = Project(project([field("a"), field("b"), field("c", "f2", branching="[a] = 1 and [b] = 1")])).link("f1", "f2", {})
        self.assertEqual((link["sourceCount"], link["dependencyCount"], [group["dependent"] for group in link["dependents"]]), (2, 2, ["c"]))


class EngineHandlers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = Engine(project([field("a"), field("b", branching="[a] = 1"), field("c", "f2", branching="[b] = 1", calc="[a] + 1"), field("d", "f2")]))

    def test_every_request_kind_answers_in_plain_json(self):
        engine = self.engine
        field_id = engine.handle({"kind": "edges", "limit": 1})["rows"][0]["from"]
        forms = [form["id"] for form in engine.handle({"kind": "catalogue"})["parsed"]["forms"]]
        requests = [
            {"kind": "summary"}, {"kind": "catalogue"}, {"kind": "analysis"}, {"kind": "view", "filter": {"level": "form"}},
            {"kind": "view", "filter": {"level": "field", "focus": field_id}}, {"kind": "node", "id": field_id, "filter": {}},
            {"kind": "neighbors", "id": field_id, "direction": "down"}, {"kind": "link", "from": forms[0], "to": forms[1], "filter": {}},
            {"kind": "edges", "query": "branching", "filter": {}, "limit": 5}, {"kind": "csv"},
            {"kind": "fieldStructure", "id": field_id, "derive": True, "event": None},
        ]
        for request in requests:
            with self.subTest(kind=request["kind"]):
                self.assertEqual(json.loads(engine.handle_json(request)), json.loads(json.dumps(engine.handle(request))))

    def test_the_same_engine_answers_evaluation_and_queries(self):
        self.assertEqual(self.engine.handle({"kind": "summary"})["edges"], 3)
        self.assertEqual(self.engine.evaluate({"values": {"": {"a": "1"}}})["b"]["state"], "shown")
        self.assertIsInstance(self.engine.evaluate({"values": {}}), dict)

    def test_the_analysis_is_worked_out_once(self):
        self.assertIs(self.engine.project.analysis(), self.engine.project.analysis())

    @unittest.skipUnless(SAMPLE.exists(), "the sample project is not next to the tests (Pyodide)")
    def test_a_project_loads_from_xml_text(self):
        engine = Engine.from_xml(SAMPLE.read_text(encoding="utf-8"))
        self.assertGreater(engine.handle({"kind": "summary"})["edges"], 10)
        self.assertIsInstance(engine.evaluate({"values": {}}), dict)

    def test_an_unknown_request_kind_is_refused(self):
        with self.assertRaises(ValueError):
            self.engine.handle({"kind": "nonsense"})

    def test_the_default_depth_is_the_maximum(self):
        self.assertEqual(ViewOptions.from_json({}).focus_depth, MAX_FOCUS_DEPTH)

    def test_view_options_are_frozen_and_normalize_wire_sets(self):
        options = ViewOptions.from_json({"types": ["calc"], "eventSet": ["e2", "e1"], "expandedEvents": ["e2", "e1", "e2"]})
        self.assertEqual(options.types, frozenset({"calc"}))
        self.assertEqual(options.event_set, frozenset({"e1", "e2"}))
        self.assertEqual(options.expanded_events, ("e2", "e1"))
        with self.assertRaises(FrozenInstanceError):
            options.focus = "a"


if __name__ == "__main__":
    unittest.main()
