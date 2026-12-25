"""Offline constructor checks. This fixture needs no credentials or external services."""
import unittest
from anthropic import Anthropic
from starlette.applications import Starlette
from starlette.testclient import TestClient


class Compatibility(unittest.TestCase):
    def test_sdk(self):
        with Anthropic(api_key="unused") as sdk:
            self.assertFalse(sdk.is_closed())

    def test_asgi(self):
        with TestClient(Starlette()) as browser:
            self.assertEqual(browser.get("/missing").status_code, 404)
