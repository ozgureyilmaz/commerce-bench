"""No-network checks for provider selection, synthetic actions and failure accounting."""

import json
import os
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

import httpx

if not find_spec("dotenv"):
    raise unittest.SkipTest("Install optional Muse dependencies using make esim-tools")

from experiments.esim.meta_config import Settings, BASE, load_settings
from experiments.esim.muse import conversation, trial

CFG = Settings("muse-spark-1.3", BASE, "low", "synthetic-key")


def assistant(tool_name=None, args=None, model=CFG.model):
    message = {"role": "assistant", "content": None if tool_name else "Done"}
    if tool_name:
        message["tool_calls"] = [{"id": "call-1", "type": "function",
                                  "function": {"name": tool_name, "arguments": json.dumps(args)}}]
    return httpx.Response(200, json={"model": model, "choices": [{"message": message, "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": 100, "completion_tokens": 5,
                                               "prompt_tokens_details": {"cached_tokens": 10}}})


class MuseBuyerTests(unittest.TestCase):
    def test_read_only_requested_key_and_pin_the_destination(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            src = Path(tmp) / "secrets"
            src.write_text("MODEL_API_KEY=synthetic-key\nOTHER=unneeded\n")
            file = Path(tmp) / ".env"
            file.write_text("MODEL_API_KEY_FILE=secrets\n")
            loaded = load_settings(file)
            self.assertEqual(loaded, CFG)
            self.assertNotIn("OTHER", os.environ)
            self.assertNotIn(CFG.api_key, repr(loaded))
            os.environ["MODEL_API_KEY"] = "override"
            self.assertEqual(load_settings(file).api_key, "override")
            for field, value in [("MODEL_API_BASE_URL", BASE+".invalid"), ("ESIM_PROVIDER", "other"),
                                 ("ESIM_MODEL", "muse-spark-1.3-contributor")]:
                with patch.dict(os.environ, {field: value}):
                    with self.assertRaises(ValueError):
                        load_settings(file)

    def test_chat_tool_result_and_actual_model(self):
        calls = []
        def handler(request):
            payload = json.loads(request.content)
            self.assertEqual(str(request.url), BASE + "/chat/completions")
            self.assertNotIn(CFG.api_key, request.content.decode())
            self.assertEqual(payload["model"], CFG.model)
            calls.append(payload)
            if len(calls) == 1:
                return assistant("shop", {"action": "catalog"})
            self.assertEqual(payload["messages"][-1], {"role": "tool", "tool_call_id": "call-1",
                                                        "content": "visible catalog"})
            return assistant()
        row = {"tools": [], "usage": dict(input_tokens=0, cached_input_tokens=0, output_tokens=0)}
        with httpx.Client(base_url=BASE + "/", transport=httpx.MockTransport(handler)) as client:
            conversation(client, CFG, "Test request", {"shop": lambda action: "visible " + action}, row)
        self.assertEqual(row["returned_model"], CFG.model)
        self.assertEqual(row["usage"]["input_tokens"], 200)
        self.assertEqual(row["usage"]["cached_input_tokens"], 20)
        self.assertEqual(row["tools"], ["shop"])

    def test_no_fallback_or_fabricated_score(self):
        cls = httpx.Client
        for response in [httpx.Response(401, text=CFG.api_key), httpx.Response(429),
                         assistant(model="unexpected"), httpx.Response(302, headers={"location": "https://example.invalid/"})]:
            def make_client(**kwargs):
                self.assertFalse(kwargs["follow_redirects"])
                self.assertFalse(kwargs["trust_env"])
                return cls(transport=httpx.MockTransport(lambda _: response), **kwargs)
            with tempfile.TemporaryDirectory() as tmp, patch("experiments.esim.muse.httpx.Client", make_client):
                row = trial(CFG, "buy-japan-esim", 1, "A", Path(tmp))
                self.assertFalse(row["valid"])
                self.assertNotIn("grade", row)
                self.assertNotIn(CFG.api_key, json.dumps(row))
