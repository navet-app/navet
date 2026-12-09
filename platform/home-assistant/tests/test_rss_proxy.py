import asyncio
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

_PACKAGE = Path(__file__).parents[1] / "custom_components/navet"
_NAME = "navet_rss_under_test"


class _View:
    requires_auth = True


class _Resolver:
    records = []

    async def resolve(self, _host, _port=0, _family=None):
        return self.records


class _Url:
    def __init__(self, value):
        parsed = urlsplit(value)
        self.scheme, self.raw_host = parsed.scheme, parsed.hostname


class _Response:
    status = 302
    headers = {"Location": "http://192.168.1.1/"}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


class _Session:
    calls = []
    connectors = []

    def __init__(self, connector):
        self.connectors.append(connector)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    def get(self, _url, **kwargs):
        self.calls.append(kwargs)
        return _Response()


def _load():
    aiohttp = MagicMock()
    aiohttp.ClientSession = _Session
    aiohttp.TCPConnector = lambda **kwargs: kwargs
    aiohttp.ThreadedResolver = _Resolver
    aiohttp.web.json_response = lambda data, status, headers: types.SimpleNamespace(
        status=status
    )
    http = MagicMock(HomeAssistantView=_View)
    stubs = {
        "aiohttp": aiohttp,
        "voluptuous": MagicMock(),
        "yarl": MagicMock(URL=_Url),
        "homeassistant": MagicMock(),
        "homeassistant.components": MagicMock(),
        "homeassistant.components.frontend": MagicMock(),
        "homeassistant.components.http": http,
        "homeassistant.config_entries": MagicMock(),
        "homeassistant.const": MagicMock(),
        "homeassistant.core": MagicMock(),
        "homeassistant.exceptions": MagicMock(),
        "homeassistant.helpers": MagicMock(),
        "homeassistant.helpers.aiohttp_client": MagicMock(),
        "homeassistant.helpers.config_validation": MagicMock(),
        "homeassistant.helpers.service": MagicMock(),
        "homeassistant.util": MagicMock(),
        "homeassistant.util.ssl": MagicMock(),
        f"{_NAME}.chore_store": MagicMock(),
    }
    spec = importlib.util.spec_from_file_location(
        _NAME, _PACKAGE / "__init__.py", submodule_search_locations=[str(_PACKAGE)]
    )
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {**stubs, _NAME: module}):
        spec.loader.exec_module(module)
    return module


class RssProxyTests(unittest.TestCase):
    def setUp(self):
        _Session.calls = []
        _Session.connectors = []
        self.module = _load()

    def _get(self, url):
        request = types.SimpleNamespace(query={"url": url})
        return asyncio.run(self.module.NavetRSSProxyView().get(request))

    def test_requires_a_home_assistant_login(self):
        self.assertTrue(self.module.NavetRSSProxyView.requires_auth)

    def test_refuses_private_local_and_shared_network_addresses(self):
        for host in (
            "localhost",
            "localhost.",
            "app.localhost",
            "nas.local",
            "127.0.0.1",
            "127.1",
            "2130706433",
            "0.0.0.0",
            "10.0.0.1",
            "172.16.0.1",
            "192.168.1.1",
            "169.254.169.254",
            "100.64.0.1",
            "224.0.0.1",
            "[::1]",
            "[fe80::1]",
            "[fd00::1]",
            "[fec0::1]",
            "[feff::1]",
            "[::ffff:192.168.1.1]",
        ):
            with self.subTest(host=host):
                self.assertEqual(self._get(f"https://{host}/feed").status, 400)
        self.assertEqual(_Session.calls, [])

    def test_refuses_a_name_with_any_private_address(self):
        self._get("https://feeds.example.com/rss")
        resolver = _Session.connectors[0]["resolver"]
        for private in ("192.168.1.1", "fec0::1"):
            with self.subTest(address=private):
                resolver.records = [{"host": "93.184.215.14"}, {"host": private}]
                with self.assertRaises(OSError):
                    asyncio.run(resolver.resolve("feeds.example.com"))

    def test_resolves_a_name_with_only_public_addresses(self):
        self._get("https://feeds.example.com/rss")
        resolver = _Session.connectors[0]["resolver"]
        resolver.records = [{"host": "93.184.215.14"}, {"host": "2606:4700::1111"}]
        self.assertEqual(
            asyncio.run(resolver.resolve("feeds.example.com")), resolver.records
        )

    def test_does_not_follow_redirects(self):
        response = self._get("https://feeds.example.com/rss")
        self.assertEqual(response.status, 502)
        self.assertEqual([call["allow_redirects"] for call in _Session.calls], [False])


if __name__ == "__main__":
    unittest.main()
