"""固定版接口摘要可离线运行。本机提供完整 OpenAPI 时，再逐项校对。"""

from pathlib import Path
import json
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from core.api import HolaApi, close_connection, not_submitted, page_info
from ui.wallet import WalletPage


class ApiContractTests(TestCase):
    def test_contract(self):
        contract = json.loads(Path(__file__).with_name("hola_api_contract.json").read_text(encoding="utf8"))
        self.assertEqual(contract["version"], "2026-12-20")
        routes = contract["routes"]
        self.assertEqual(routes["GET /api/checkin/requests/{operationId}"][0], "cookie")
        self.assertEqual(routes["GET /api/checkin/history"][0], "checkin")
        self.assertIn("followingOnly", contract["farmFilters"]["/api/farm/neighbors"])
        self.assertIn("category", contract["farmFilters"]["/api/farm/logs"])
        claim = "PUT /api/messaging/conversations/{id}/messages/{messageId}/red-packet/claim"
        self.assertEqual(routes[claim], ["cookie", "200:RedPacketClaimReceipt", "-"])
        self.assertEqual(routes["GET /api/session"][0], "cookie")
        self.assertEqual(set(contract["required"]["ChatReceipt"]),
                         {"messageId", "conversationId", "operationId", "sequence"})
        for key in ("SendMessageBody", "SendCardBody", "ForwardTextBody", "SkinShopOrder", "MakeUpBatchRequest"):
            self.assertIn("operationId", contract["required"][key])
        spec = Path(__file__).resolve().parents[1] / "openapi.json"
        if not spec.exists():
            return
        document = json.loads(spec.read_text(encoding="utf-8-sig"))
        self.assertEqual(document["info"]["version"], contract["version"])

        def schema(item):
            model = item.get("content", {}).get("application/json", {}).get("schema", {})
            return model.get("$ref", "-").split("/")[-1]

        for key, (auth, result, request) in routes.items():
            with self.subTest(route=key):
                verb, path = key.split()
                op = document["paths"][path][verb.lower()]
                if auth == "cookie":
                    self.assertEqual(op["security"], [{"cookieAuth": []}])
                    self.assertNotIn("x-token-module", op)
                else:
                    self.assertEqual(op["x-token-module"], auth)
                self.assertEqual(schema(op.get("requestBody", {})), request)
                self.assertEqual("|".join(code+":"+schema(reply) for code, reply in op["responses"].items()
                                          if code.startswith("2")), result)
        for name, expected in contract["required"].items():
            self.assertCountEqual(document["components"]["schemas"][name]["required"], expected)
        for path, expected in contract["farmFilters"].items():
            params = document["paths"][path]["get"]["parameters"]
            self.assertCountEqual([p["name"] for p in params if p["in"] == "query" and not p["required"]], expected)

    def test_page_info(self):
        self.assertEqual(page_info(dict(totalCount="53", pageSize="10", page="6", totalPages="6"), 20, 19),
                         (6, 6, 53))
        self.assertEqual(page_info(dict(totalCount=0, page=1, totalPages="0"), 24), (1, 1, 0))
        self.assertEqual(page_info(dict(total=42, page=2), 20), (2, 3, 42))
        self.assertEqual(page_info(dict(totalCount=42, total=99, page=2, pageSize=25), 20), (2, 2, 42))

    def test_wallet_passes_snapshot_until_new_query(self):
        snapshot = "90071992547409930000"
        api = HolaApi.__new__(HolaApi)
        api.fruit_data = Mock(return_value=dict(items=[], income=0, expense=0, snapshot=snapshot))
        filters = ("2026-12-10", "2026-12-12", "all")
        api.statement(*filters, after="cursor", snapshot=snapshot)
        self.assertEqual(api.fruit_data.call_args.args[-1]["snapshot"], snapshot)
        wallet = Mock(ledger_page=0, ledger_snapshot=snapshot, ledger_next="cursor",
                      ledger_query=filters, ledger_cursors=[None])
        wallet.ledger_filters.return_value = filters
        WalletPage.query_ledger(wallet, 1)
        self.assertEqual(wallet.invoke.call_args.kwargs["snapshot"], snapshot)
        self.assertEqual(wallet.invoke.call_args.kwargs["after"], "cursor")
        WalletPage.query_ledger(wallet, 0)
        self.assertIsNone(wallet.invoke.call_args.kwargs["snapshot"])
        self.assertIsNone(wallet.invoke.call_args.kwargs["after"])

    def test_rate_headers_request_id_and_safe_deployment_failure(self):
        api = HolaApi.__new__(HolaApi)
        api.origin = "https://example.invalid"
        api.url = urlsplit(api.origin)
        api.token = "sensitive-test"
        response = Mock(status=429)
        response.read.return_value = b'{"message":"sensitive-test","code":"limited","errorField":"id"}'
        response.getheader.side_effect = {"Retry-After":"840","X-Request-Id":"trace"}.get
        close_connection()
        self.addCleanup(close_connection)
        with patch("core.api.http.client.HTTPSConnection") as conn:
            conn.return_value.getresponse.return_value = response
            status, data = api.request("GET", "/api/farm")
        self.assertEqual(api.retry_after, 840)
        message = api.reason(status, data)
        for field in ("trace", "840", "limited", "id"):
            self.assertIn(field, message)
        self.assertNotIn(api.token, message)
        self.assertTrue(not_submitted(503, dict(code="deployment_maintenance", submitted=False)))
        self.assertFalse(not_submitted(503, dict(code="deployment_draining")))
        self.assertFalse(not_submitted(503, dict(code="other",submitted=False)))
        self.assertFalse(not_submitted(500, dict(code="deployment_draining",submitted=False)))
