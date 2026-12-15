"""Check the isolated buyer protocol and public trace format without external requests."""
import json
from importlib.util import find_spec
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout
from io import StringIO

MODULES = Path(__file__).resolve().parents[1] / "examples" / "esim-smol-notte"


class PrivateTests(unittest.TestCase):
    def test_guest_only_sees_buyer_events_and_accepts_one_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def call(event):
                (root / "in.json").write_text(json.dumps(event))
                output = StringIO()
                with patch("pathlib.Path", return_value=root), redirect_stdout(output):
                    runpy.run_path(str(MODULES / "buyer_guest.py"))
                return json.loads(output.getvalue())
            request = call({"kind": "start", "task": "Find a SIM"})
            self.assertEqual(request["messages"][-1], {"role":"user", "content":"Find a SIM"})
            self.assertNotIn("JPFX", json.dumps(request))
            one = {"id":"call1", "type":"function", "function":{
                "name":"browser", "arguments":json.dumps({"action":"catalog"})}}
            self.assertEqual(call({"kind":"model","message":{"tool_calls":[one, one]}})["kind"], "retry")
            choice = call({"kind":"model","message":{"tool_calls":[one]}})
            self.assertEqual(choice["action"],"catalog")
            next_step = call({"kind":"page", "text":"New plan list"})
            self.assertEqual(next_step["messages"][-1]["tool_call_id"], "call1")
            self.assertEqual(next_step["messages"][-1]["content"], "New plan list")

    @unittest.skipUnless(find_spec("harbor"), "Use the Harbor environment")
    def test_public_trace_omits_browser_secrets_and_preserves_usage(self):
        from harbor.models.agent.context import AgentContext
        from harbor.models.trajectories import Trajectory
        writer = runpy.run_path(str(MODULES / "atif.py"))["write_trace"]
        row = dict(action="browser_message", at="2026-12-15T12:01:01+00:00",
                   target="wss://example.invalid/private", outcome="baychat.send",
                   body="DO-NOT-EXPORT", seconds=2.2, input_tokens=217,
                   cache_tokens=93, output_tokens=11)
        with tempfile.TemporaryDirectory() as tmp:
            ctx = AgentContext()
            file = writer(Path(tmp), "Test", "muse-ember-1.1", [row], ctx)
            raw = file.read_text()
            self.assertNotIn("example.invalid", raw)
            self.assertNotIn("DO-NOT-EXPORT", raw)
            trace = Trajectory.model_validate_json(raw)
            self.assertEqual(trace.steps[1].tool_calls[0].function_name, "browser_message")
            self.assertEqual(ctx.n_cache_tokens, 93)
            self.assertEqual(ctx.n_input_tokens, 217)
