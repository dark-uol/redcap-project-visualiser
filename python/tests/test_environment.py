import unittest

from redcap_display.environment import environment_from_api
from tests.redcap_replay import load


class FromTheApi(unittest.TestCase):
    def test_reads_the_installation_values(self):
        answers = {
            "project": {"project_id": 12, "project_title": "Trial"},
            "user": [{"username": "alice", "firstname": "Alice", "lastname": "Smith", "email": "a@example.com"}],
            "version": "16.0.56",
            "event": [{"unique_event_name": "baseline_arm_1", "event_id": 101}, {"unique_event_name": "followup_arm_1", "event_id": 102}],
        }
        result = environment_from_api("https://redcap.example/api/", "TOKEN", post=lambda url, fields: answers[fields["content"]])
        self.assertEqual(result["environment"], {"project-id": "12", "project-title": "Trial", "user-name": "alice", "user-fullname": "Alice Smith",
                                                 "user-email": "a@example.com", "redcap-version": "16.0.56",
                                                 "redcap-base-url": "https://redcap.example/"})
        self.assertEqual(result["event_ids"], {"baseline_arm_1": "101", "followup_arm_1": "102"})


class AgainstRedcapItself(unittest.TestCase):
    """The event export as REDCap's own API code builds it (``Project::getEventRecords``) and the values REDCap pipes for the same project and record
    (``php-oracle/envprobe.php``): the adapter's output equals what REDCap pipes."""

    def test_event_ids_and_user_values_equal_what_redcap_pipes(self):
        piped = load("redcap_env_vectors.json")
        events = load("redcap_api_events.json")
        answers = {
            "event": events,
            "project": {"project_id": int(piped["project-id"]), "project_title": piped["project-title"].strip("'")},
            "user": [{"username": piped["user-name"].strip("'"), "firstname": "John", "lastname": "Doe", "email": piped["user-email"].strip("'")}],
            "version": piped["redcap-version"].strip("'"),
        }
        result = environment_from_api("https://example/api/", "T", post=lambda url, fields: answers[fields["content"]])
        self.assertEqual(result["event_ids"]["baseline_arm_1"], piped["event-id"])   # [event-id] of the first event
        environment = result["environment"]
        self.assertEqual(environment["project-id"], piped["project-id"])
        self.assertEqual("'" + environment["project-title"] + "'", piped["project-title"])
        self.assertEqual("'" + environment["user-fullname"] + "'", piped["user-fullname"])
        self.assertEqual("'" + environment["user-email"] + "'", piped["user-email"])
        self.assertEqual("'" + environment["redcap-version"] + "'", piped["redcap-version"])


class FormUrl(unittest.TestCase):
    def test_form_url_is_built_as_redcap_writes_it(self):
        from redcap_display.browser_page import BrowserProject, piped_smart
        from redcap_display.visibility import build_model

        piped = load("redcap_env_vectors.json")
        project = BrowserProject(build_model(load("redcap_vectors.json")["project"]))
        environment = {key: piped[key] for key in ("redcap-base-url", "redcap-version", "project-id", "event-id")}
        smart = piped_smart(project, "r1", "baseline_arm_1", "demo", None, {}, environment)
        self.assertEqual(smart["form-url:demo"], piped["form-url:demo"])
        self.assertNotIn("form-url:demo", piped_smart(project, "r1", "baseline_arm_1", "demo", None, {}, {}))   # without the base url and ids it is unknown


    def test_server_mode_builds_it_too(self):
        from redcap_display import Engine

        piped = load("redcap_env_vectors.json")
        project = {
            "forms": [{"id": "demo"}], "formLogic": [], "missingDataCodes": [],
            "events": [{"id": "baseline_arm_1", "label": "Baseline", "arm": "1", "armName": "Arm 1", "forms": ["demo"]}],
            "fields": [
                {"variable": "id", "type": "text", "form": "demo", "validation": "", "choices": []},
                {"variable": "f", "type": "text", "form": "demo", "validation": "", "choices": [], "branching": "[form-url:demo] <> ''"},
            ],
        }
        strip = lambda key: piped[key].strip("'")  # noqa: E731
        values = {"": {"[redcap-base-url]": strip("redcap-base-url"), "[redcap-version]": strip("redcap-version"), "[project-id]": piped["project-id"]},
                  "baseline_arm_1": {"[event-id]": piped["event-id"], "id": "r1"}}   # the stored record id: a calculation is made only in an event that holds data
        shown = Engine(project).evaluate({"event": "baseline_arm_1", "record": "r1", "values": values, "complete": True})["f"]["state"]
        self.assertEqual(shown, "shown")
        project["fields"].append({"variable": "u", "type": "text", "form": "demo", "validation": "", "choices": [], "annotation": "@CALCTEXT([form-url:demo])"})
        derived = Engine(project).evaluate_full({"event": "baseline_arm_1", "record": "r1", "values": values, "complete": True, "derive": True})["derived"]
        self.assertEqual(derived["u"], strip("form-url:demo"))   # the exact string REDCap pipes
        self.assertEqual(Engine(project).evaluate({"event": "baseline_arm_1", "record": "r1", "values": {"baseline_arm_1": {}}, "complete": True})["f"]["state"], "unknown")


class FromTheApiUser(unittest.TestCase):
    def test_the_token_user_is_named_not_guessed(self):
        users = [{"username": "a", "firstname": "A", "lastname": "X", "email": "a@x"}, {"username": "b", "firstname": "B", "lastname": "Y", "email": "b@y"}]
        answers = {"project": {}, "user": users, "version": "16.0.56", "event": []}
        post = lambda url, fields: answers[fields["content"]]  # noqa: E731
        self.assertNotIn("user-name", environment_from_api("https://x/api/", "T", post=post)["environment"])   # two users, none named: not guessed
        self.assertEqual(environment_from_api("https://x/api/", "T", post=post, username="b")["environment"]["user-name"], "b")
        self.assertEqual(environment_from_api("https://x/api/", "T", post=lambda u, f: {**answers, "user": users[:1]}[f["content"]])["environment"]["user-name"], "a")


@unittest.skipIf(__import__("sys").platform == "emscripten", "no sockets in the browser's Python")
class OverRealHttp(unittest.TestCase):
    """The default transport (urllib) against a local HTTP server that answers as REDCap's API does: form-encoded POST in, JSON out, the version as plain text."""

    def test_default_transport(self):
        import http.server
        import json
        import threading
        import urllib.parse

        seen = []
        answers = {
            "project": json.dumps({"project_id": 7, "project_title": "T"}), "user": json.dumps([{"username": "u", "firstname": "F", "lastname": "L", "email": "e@x"}]),
            "version": "16.0.56", "event": json.dumps([{"event_name": "Baseline", "arm_num": 1, "unique_event_name": "baseline_arm_1", "custom_event_label": "", "event_id": 41}]),
        }

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                fields = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
                seen.append(fields)
                body = answers[fields["content"]].encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain" if fields["content"] == "version" else "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = environment_from_api(f"http://127.0.0.1:{server.server_port}/api/", "SECRET")
        finally:
            server.shutdown()
        self.assertEqual({fields["token"] for fields in seen}, {"SECRET"})
        self.assertEqual(sorted(fields["content"] for fields in seen), ["event", "project", "user", "version"])
        self.assertEqual(result["environment"]["project-id"], "7")
        self.assertEqual(result["environment"]["redcap-version"], "16.0.56")
        self.assertEqual(result["environment"]["user-name"], "u")
        self.assertEqual(result["event_ids"], {"baseline_arm_1": "41"})

if __name__ == "__main__":
    unittest.main()
