"""Offline tests for api.py: redirect headers and the call formats (needs aiohttp, skipped without it)."""
from __future__ import annotations

import asyncio
import importlib
import pathlib
import sys
import types
import unittest

try:
    import aiohttp  # noqa: F401
    from yarl import URL
except ImportError:  # pragma: no cover - aiohttp is not installed
    URL = None

api = None
if URL is not None:
    # load custom_components/zse_energia as a package without its __init__.py (Home Assistant imports)
    PKG_DIR = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "zse_energia"
    pkg = types.ModuleType("zse_energia")
    pkg.__path__ = [str(PKG_DIR)]
    sys.modules.setdefault("zse_energia", pkg)
    api = importlib.import_module("zse_energia.api")

HEADERS = {"Authorization": "Bearer t", "X-CSRF-TOKEN": "c", "Accept": "application/json"}


@unittest.skipIf(api is None, "aiohttp is not installed")
class RedirectHeaderTests(unittest.TestCase):
    def test_same_https_origin_keeps_everything(self) -> None:
        kept = api._redirect_headers(HEADERS, URL("https://www.zse.sk/a"), URL("https://www.zse.sk/b"))
        self.assertEqual(kept, HEADERS)

    def test_other_host_drops_credentials(self) -> None:
        kept = api._redirect_headers(HEADERS, URL("https://www.zse.sk/a"), URL("https://evil.example/b"))
        self.assertEqual(kept, {"Accept": "application/json"})

    def test_plain_http_drops_credentials(self) -> None:
        kept = api._redirect_headers(HEADERS, URL("https://www.zse.sk/a"), URL("http://www.zse.sk/b"))
        self.assertEqual(kept, {"Accept": "application/json"})

    def test_cookies_only_over_https(self) -> None:
        client = api.ZseClient(None, "e", "p")  # type: ignore[arg-type]
        client._cookies["www.zse.sk"] = {"s": "1"}
        self.assertEqual(client._cookie_header(URL("https://www.zse.sk/")), "s=1")
        self.assertIsNone(client._cookie_header(URL("http://www.zse.sk/")))


class FakeClient:
    """Answers like the portal since 2026-12-07; records every call."""

    partner = "1000000000"

    def __init__(self, invoices=None, balance_form="new") -> None:
        self.calls: list[tuple[str, list]] = []
        self.invoices = invoices or (lambda query: [{"id": 1}, {"id": 2}] if query["page"] == 1 else [])
        self.balance_form = balance_form

    def group(self, data, **extra):
        return [{"opCislo": self.partner, "data": data, **extra}]

    async def async_call(self, service, method, args):
        self.calls.append((method, args))
        if method == "getStavUctuFaktury":
            answer = self.invoices(args[0][0])
            return self.group(*answer) if isinstance(answer, tuple) else self.group(answer)
        if method == "getPohladavkyZostatok":
            new = isinstance(args[0], dict)
            if new != (self.balance_form == "new"):
                raise api.ZseApiError(400, "bad arguments")
            record = {"sumaNedoplatky": 5}
            return self.group(record) if new else record
        if method == "getZmluvneVztahy":
            return self.group([{"zmluvnyUcetCislo": "6300000001", "odberneMiestoCislo": "1"}])
        if method in ("getZmluvneUcty", "getRozpisyZaloh"):
            return self.group([{"cislo": "6300000001"}])
        return None

    def args(self, method):
        return [a for m, a in self.calls if m == method]


@unittest.skipIf(api is None, "aiohttp is not installed")
class FetchTests(unittest.TestCase):
    def fetch(self, client):
        return asyncio.run(api.async_fetch_raw(client))

    def test_list_methods_send_and_read_partner_groups(self) -> None:
        client = FakeClient()
        raw = self.fetch(client)
        for method in ("getZmluvneUcty", "getZmluvneVztahy", "getRozpisyZaloh"):
            self.assertEqual(client.args(method), [[{"opCislo": ["1000000000"]}]])
        self.assertEqual(raw["zucty"], [{"cislo": "6300000001"}])
        self.assertEqual(raw["vztahy"][0]["odberneMiestoCislo"], "1")
        self.assertEqual(raw["zostatok"], {"sumaNedoplatky": 5})
        self.assertEqual(client.args("getOdberneMiestoDetail"), [["1000000000", "1"]])

    def test_invoices_stop_when_a_page_brings_nothing_new(self) -> None:
        client = FakeClient(invoices=lambda query: [{"id": 1}, {"id": 2}])  # page is ignored
        self.assertEqual([f["id"] for f in self.fetch(client)["faktury"]], [1, 2])
        self.assertEqual(len(client.args("getStavUctuFaktury")), 2)
        self.assertEqual(
            client.args("getStavUctuFaktury")[0], [[{"opCislo": "1000000000", "pageSize": 1000, "page": 1}]]
        )

    def test_older_invoices_are_read_when_the_answer_is_partial(self) -> None:
        def answer(query):
            if query["page"] > 1:
                return []
            end = query.get("splatnostDatumDo")
            if end is None:
                return [{"id": 3}], "2025-01-01"
            if end == "2024-12-31":
                return [{"id": 2}], "2024-01-02"
            return [{"id": 1}], None

        class Partial(FakeClient):
            def group(self, data, since=None):
                return [{"opCislo": self.partner, "data": data, "nacitaneOd": since}]

        client = Partial(invoices=answer)
        self.assertEqual([f["id"] for f in self.fetch(client)["faktury"]], [3, 2, 1])

    def test_balance_falls_back_to_the_old_arguments(self) -> None:
        self.assertEqual(self.fetch(FakeClient(balance_form="old"))["zostatok"], {"sumaNedoplatky": 5})

    def test_plain_lists_still_work_and_other_answers_are_errors(self) -> None:
        self.assertEqual(api._rows([{"cislo": "1"}], "m"), [{"cislo": "1"}])
        self.assertEqual(api._rows(None, "m"), [])
        with self.assertRaises(api.ZseError):
            api._rows({"error": "x"}, "m")


if __name__ == "__main__":
    unittest.main()
