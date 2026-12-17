"""模拟个人令牌和服务器回执。所有测试只使用内存数据。"""

import json
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from core import messaging as m
from core.api import HolaApi
from core.settings import CheckinError, identity_key

SPEC = Path(__file__).resolve().parents[1] / "openapi.json"


class MessagingTests(TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.origin = "https://example.invalid/hola"
        self.api.token = "test-token"
        self.api.reason.return_value = "模拟站点拒绝"

    def test_token_response_formats_and_false_acknowledgement(self):
        for op, response in (("unread", 0), ("unread", "5"), ("search", []), ("notices", []),
                             ("messages", [{"id": "m"}]), ("private", "abc"), ("group", "c"),
                             ("read", True), ("claim", 7), ("chat", {"id": "c"})):
            self.api.request_json.return_value = (200, response)
            self.assertEqual(m.perform(self.api, op, {"c":"c", "m":"m"}), 5 if response == "5" else response)
        for value in (False, 1, "true", {}, None, {"succeeded": False}):
            self.api.request_json.return_value = (200, value)
            with self.assertRaises(CheckinError):
                m.perform(self.api, "send", {"c": "c", "body": {"body": "你好"}})

    def test_original_http_clients_still_require_objects(self):
        api = HolaApi.__new__(HolaApi)
        for value in (0, 1, True, "abc", [], {"succeeded":True}):
            with patch.object(api, "request_json", return_value=(200, value)):
                self.assertEqual(api.request("GET", "/api/fruit/wallet"), (200, value if type(value) is dict else None))

    def test_packet_details_are_read_only_and_preserve_ties(self):
        args = {"c":"room", "m":"message"}
        for rows in ([], [dict(name=name, amount="8", avatarKey="bear", mine=i==0, bestLuck=True)
                          for i, name in enumerate(("小满", "小禾"))]):
            self.api.request_json.return_value = (200, rows)
            result = m.perform(self.api, "claims", args)
            self.assertEqual(result, [dict(row, amount=8) for row in rows])
            self.api.request_json.assert_called_with(
                "GET", "/api/messaging/conversations/room/messages/message/red-packet/claims", query=None, body=None)
        for status, value in ((403, None), (200, 7), (200, [{"name":"甲","amount":0}])):
            self.api.request_json.return_value = status, value
            with self.assertRaises(CheckinError):
                m.perform(self.api, "claims", args)
        self.assertTrue(all(c.args[0]=="GET" for c in self.api.request_json.call_args_list))

    def test_send_and_replay_have_identical_utf8_payload(self):
        body = {"body": "@林小满 试试这个 🌱", "nonce": "e"*32, "replyToMessageId":"msg1"}
        self.api.request_json.side_effect = [CheckinError("网络错误"), (200, True)]
        with self.assertRaises(CheckinError):
            m.perform(self.api, "send", {"c":"room", "body":body})
        self.assertTrue(m.perform(self.api, "send", {"c":"room", "body":body}))
        first, retry = self.api.request_json.call_args_list
        self.assertEqual(first, retry)
        self.assertEqual(first.args, ("POST", "/api/messaging/conversations/room/messages"))
        self.assertEqual(json.loads(first.kwargs["body"]), body)

    def test_profile_account_and_no_cookie_routes_on_token_client(self):
        self.api.request_json.return_value = (200, {"isSelf":True, "userId":"u", "phoneNumber":"example",
                                                    "email":"example", "avatarKey":"cat", "pendingEmail":"other"})
        profile = m.perform(self.api, "me", {})
        self.assertEqual(profile["userId"], "u")
        self.assertFalse(profile.keys() & {"email", "phoneNumber", "pendingEmail"})
        for op in (*m.PROFILES, "signin", "signout"):
            self.assertNotIn(op, m.ROUTES)
        self.assertEqual(m.profile_path("badges", {"u":"abc?#"}), "/api/profiles/abc%3F%23/badges")
        self.assertEqual(m.profile_path("directory", {"query":{"page":2,"search":"a b&c","token":"ignore"}}),
                         "/api/profiles/?page=2&search=a+b%26c")
        for value in ("", ".", "..", "a/../../x", "a\\b", "x%2fy", None):
            with self.assertRaises(CheckinError):
                m.profile_path("profile", {"u":value})
            with self.assertRaises(CheckinError):
                m.perform(self.api, "chat", {"c":value})

    def test_site_and_credential_change_stop_queued_writes(self):
        key = identity_key(self.api.origin, self.api.token)
        with patch.object(m, "HolaApi", return_value=self.api), patch.object(m, "origin_setting", return_value=self.api.origin):
            self.api.token = "another"
            with self.assertRaises(CheckinError):
                m.request(key, "card", {"c":"room"})
            self.api.request_json.assert_not_called()

    def test_permission_errors_and_order_mismatch(self):
        self.api.request_json.return_value = (403, None)
        for op, mod in (("inbox","chat"),("me","profile"),("checkout","shop"),("readAll","notice")):
            with self.assertRaisesRegex(CheckinError,mod):
                m.perform(self.api, op, {})
        self.api.request_json.return_value = (200, {"operationId":"other"})
        with self.assertRaisesRegex(CheckinError,"回执"):
            m.perform(self.api, "checkout", {"body":{"operationId":"order1"}})

    @skipUnless(SPEC.is_file(), "本机没有站点的接口文档")
    def test_site_api_coverage(self):
        document = json.loads(SPEC.read_text(encoding="utf-8-sig"))
        spec = document["paths"]
        endpoints = {}
        for path, methods in spec.items():
            if not path.startswith("/api/messaging/") or "/admin/" in path:
                continue
            for method, op in methods.items():
                key = path.replace("{messageId}", "{m}").replace("{id}", "{c}")
                if key.startswith(("/api/messaging/notifications/", "/api/messaging/messages/")):
                    key = key.replace("{c}", "{m}")
                endpoints[method.upper(),key] = op["x-token-module"]
        actual = {(verb,"/api/messaging/"+path):m.module_for(op)
                  for op,(verb,path,_) in m.ROUTES.items() if not path.startswith("/")}
        # 12 月 13 日的本地文档早于群红包明细。新版的合并转发和撤回尚未接入。
        if document["info"]["version"] == "2026-12-13":
            endpoints["GET", "/api/messaging/conversations/{c}/messages/{m}/red-packet/claims"] = "chat"
        for verb, path in (("POST","forward-bundles"), ("GET","recalls"), ("PUT","messages/{m}/recall")):
            endpoints.pop((verb, "/api/messaging/conversations/{c}/" + path), None)
        self.assertEqual(actual,endpoints)
        for resource in m.PROFILES.values():
            path = "/api/profiles/"+resource.replace("{u}", "{userId}")
            self.assertEqual(spec[path]["get"]["security"], [{"cookieAuth": []}])
