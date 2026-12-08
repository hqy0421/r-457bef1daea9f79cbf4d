from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from leafprofile.catalog import Store
from leafprofile.desk import Desk
from leafprofile.web import handler_for


class HTTPTests(unittest.TestCase):
    def test_static_and_case_workflow(self):
        with tempfile.TemporaryDirectory() as temp:
            desk = Desk(Store(Path(temp) / "test.sqlite3"))
            with ThreadingHTTPServer(("127.0.0.1", 0), handler_for(desk)) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                origin = f"http://127.0.0.1:{server.server_port}"
                try:
                    self.run_workflow(origin)
                finally:
                    server.shutdown()
                    thread.join()

    def run_workflow(self, origin):
        def request(path, data=None):
            payload = None if data is None else json.dumps(data).encode()
            headers = {} if data is None else {"Content-Type": "application/json"}
            return urlopen(Request(origin + path, data=payload, headers=headers), timeout=5)

        with request("/") as html:
            self.assertIn("叶形辨识台", html.read().decode())
        with request("/api/bootstrap") as response:
            bootstrap = json.load(response)
        with self.assertRaises(HTTPError) as invalid:
            request("/api/cases", {"sketch": {}})
        with invalid.exception as error:
            self.assertEqual(error.code, 422)
        with request("/api/cases", {"sketch": bootstrap["trials"][3]["sketch"]}) as response:
            self.assertEqual(response.status, 201)
            case = json.load(response)
        path = "/api/cases/" + case["id"]
        with request(path + "/enroll", {"taxon": "fan"}) as response:
            self.assertTrue(json.load(response)["added"])
        with request(path + "/rerun", {}) as response:
            self.assertEqual(len(json.load(response)["verdicts"]), 2)
        with request(path) as response:
            self.assertEqual(json.load(response)["enrolled"]["taxon"], "fan")

    def test_cabinet_scope_workflow_over_http(self):
        with tempfile.TemporaryDirectory() as temp:
            desk = Desk(Store(Path(temp) / "test.sqlite3"))
            with ThreadingHTTPServer(("127.0.0.1", 0), handler_for(desk)) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                origin = f"http://127.0.0.1:{server.server_port}"
                try:
                    self.run_cabinet_workflow(origin)
                finally:
                    server.shutdown()
                    thread.join()

    def run_cabinet_workflow(self, origin):
        def request(path, data=None, method=None):
            payload = None if data is None else json.dumps(data).encode()
            headers = {} if data is None else {"Content-Type": "application/json"}
            req = Request(origin + path, data=payload, headers=headers,
                          method=method or ("POST" if data is not None else "GET"))
            return urlopen(req, timeout=5)

        with request("/api/bootstrap") as response:
            bootstrap = json.load(response)
        cabinet_id = bootstrap["cabinets"][0]["id"]
        cabinet_refs = {ref["id"] for ref in bootstrap["cabinets"][0]["refs"]}
        with request("/api/cases", {"sketch": bootstrap["trials"][0]["sketch"],
                                    "scope": [cabinet_id]}) as response:
            self.assertEqual(response.status, 201)
            case = json.load(response)
        verdict = case["verdicts"][0]
        self.assertEqual(cabinet_refs, set(verdict["reference_ids"]))
        self.assertEqual(cabinet_id, verdict["scope"]["cabinets"][0]["id"])
        # Roster management endpoints.
        with request("/api/cabinets", {"title": "临展厅柜"}) as response:
            new_cabinet = json.load(response)["cabinet"]
        self.assertEqual("临展厅柜", new_cabinet["title"])
        with request("/api/cabinets/" + new_cabinet["id"], {"title": "临展厅改名单柜"}) as response:
            self.assertEqual("临展厅改名单柜", json.load(response)["cabinet"]["title"])
        target = bootstrap["references"][0]["id"]
        with request("/api/cabinets/" + new_cabinet["id"] + "/membership",
                     {"reference_id": target, "joined": True}) as response:
            members = {ref["id"] for ref in json.load(response)["cabinet"]["refs"]}
            self.assertIn(target, members)
        with request("/api/cases/" + case["id"] + "/rerun",
                     {"scope": [new_cabinet["id"]]}) as response:
            rerun = json.load(response)["verdicts"][0]
            self.assertEqual([target], rerun["reference_ids"])
        request_obj = Request(origin + "/api/cabinets/" + new_cabinet["id"], method="DELETE")
        with urlopen(request_obj, timeout=5) as response:
            self.assertEqual(new_cabinet["id"], json.load(response)["removed"])
        # A stale scope after cabinet removal is refused rather than silently widened.
        with self.assertRaises(HTTPError) as stale:
            request("/api/cases/" + case["id"] + "/rerun", {"scope": [new_cabinet["id"]]})
        with stale.exception as error:
            self.assertEqual(error.code, 404)
        with self.assertRaises(HTTPError) as bad_membership:
            request("/api/cabinets/" + cabinet_id + "/membership",
                    {"reference_id": target, "joined": "yes"})
        with bad_membership.exception as error:
            self.assertEqual(error.code, 400)
