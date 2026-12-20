"""模拟个人令牌和服务器回执。所有测试只使用内存数据。"""

import json
from pathlib import Path
from unittest import TestCase
from uuid import UUID
from unittest.mock import Mock, patch
from hola_sdk import HolaClient

from core import messaging as m
from core.api import HolaApi
from core.settings import CheckinError, identity_key

CONTRACT = json.loads(Path(__file__).with_name("hola_api_contract.json").read_text(encoding="utf-8"))


class MessagingTests(TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.origin = "https://example.invalid/hola"
        self.api.token = "test-token"
        self.api.reason.return_value = "模拟站点拒绝"

    def test_token_response_formats_and_false_acknowledgement(self):
        for op, response in (("unread", 0), ("unread", "5"), ("search", []), ("notices", []),
                             ("messages", [{"id": "m"}]), ("private", "abc"), ("group", "c"),
                             ("read", True), ("chat", {"id": "c"})):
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
        receipt = dict(operationId="e"*32, conversationId="room", messageId="m", sequence="25")
        self.api.request_json.side_effect = [CheckinError("网络错误"), (200, receipt)]
        with self.assertRaises(CheckinError):
            m.perform(self.api, "send", {"c":"room", "body":body})
        self.assertTrue(m.perform(self.api, "send", {"c":"room", "body":body}))
        first, retry = self.api.request_json.call_args_list
        self.assertEqual(first, retry)
        self.assertEqual(first.args, ("POST", "/api/messaging/conversations/room/messages"))
        updated = body.copy()
        updated["operationId"] = updated.pop("nonce")
        self.assertEqual(json.loads(first.kwargs["body"]), updated)
        self.api.request_json.side_effect = None
        for changes in ({"conversationId":"other"}, {"sequence":None}, {"messageId":""}, {"operationId":"f"*32}):
            self.api.request_json.return_value = 200, dict(receipt, **changes)
            with self.assertRaises(CheckinError):
                m.perform(self.api, "send", {"c":"room","body":updated})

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
                m.perform(self.api, op, {"body":{"operationId":"e"*32}} if op=="checkout" else {})
        self.api.request_json.return_value = (200, {"operationId":"other"})
        with self.assertRaisesRegex(CheckinError,"回执"):
            m.perform(self.api, "checkout", {"body":{"operationId":"b"*32}})

    def test_site_api_coverage(self):
        for op, (verb, path, expected) in m.ROUTES.items():
            path = path if path.startswith("/") else "/api/messaging/" + path
            path = path.replace("{c}", "{id}").replace("{m}", "{id}" if op in ("readOne", "report") else "{messageId}")
            path = path.replace("{u}", "{userId}").replace("{media}", "{mediaId}")
            auth, success, _ = CONTRACT["routes"][verb + " " + path]
            self.assertEqual(auth, m.module_for(op))
            self.assertEqual(success == "204:-", expected is bool)
        self.assertNotIn("claim", m.ROUTES)
        for resource in m.PROFILES.values():
            path = ("/api/profiles/" + resource.replace("{u}", "{userId}")).rstrip("/")
            self.assertEqual(CONTRACT["routes"]["GET " + path][0], "cookie")

    def test_new_response_types(self):
        for op, result, expected in (("private", {"conversationId":"a"}, "a"),
                                     ("group", {"conversationId":"c"}, "c"), ("unread", {"unread":"0"}, 0)):
            self.api.request_json.return_value = 200, result
            self.assertEqual(m.perform(self.api, op, {}), expected)
        self.api.request_json.return_value = 204, None
        args = {"c":"room", "m":"msg", "body":{"operationId":"e"*32}}
        for op, (_, _, kind) in m.ROUTES.items():
            if kind is bool and op not in m.CHANNEL_FIELDS:
                sample = {"member": dict(c="room", u="person", body=dict(action="hide", value="true", joinedSequence=1, version=0)),
                          "sticker": dict(media="a"*32, body=dict(enabled=False)),
                          "bundle": dict(c="room", body=dict(operationId="e"*32, sourceConversationId="g", messageIds=["m"]))}
                self.assertIs(m.perform(self.api, op, sample.get(op, args)), True)
        with self.assertRaises(CheckinError):
            m.perform(self.api, "send", args)

    def test_channel_routes_require_explicit_targets_and_empty_receipts(self):
        cases = (
            ("channelMute", "farm", {"muted": False}, "farm/muted"),
            ("channelTopic", "fishing", {"enabled": True}, "fishing/topics/full"),
            ("channelRead", "system", {"throughId": " AbC "}, "system/read"),
            ("walletDelivery", "wallet", {"delivery": "income"}, "wallet/delivery"),
            ("walletThreshold", "wallet", {"threshold": 0}, "wallet/threshold"),
        )
        self.assertEqual({c[0] for c in cases}, set(m.CHANNEL_FIELDS))
        for action, channel, body, endpoint in cases:
            with self.subTest(action=action):
                args = dict(channel=channel, body=body)
                if action == "channelTopic":
                    args["topic"] = "full"
                self.api.request_json.reset_mock()
                self.api.request_json.return_value = 204, None
                self.assertTrue(m.perform(self.api, action, args))
                self.api.request_json.assert_called_once_with(
                    "PUT", "/api/messaging/notifications/channels/" + endpoint,
                    query=None, body=json.dumps(body, separators=(",", ":")))
                for status, result in ((403, None), (200, True), (204, {})):
                    self.api.request_json.return_value = status, result
                    with self.assertRaisesRegex(CheckinError, "notice" if status == 403 else "回执"):
                        m.perform(self.api, action, args)

    def test_notice_writes_match_official_sdk_without_network(self):
        self.api.request_json.return_value = 204, None
        with HolaClient(base_url=self.api.origin, token=self.api.token) as client, \
                patch.object(HolaClient, "_request") as send:
            sdk = client.notifications
            for action, args, invoke in (
                ("channelMute", dict(channel="farm", body={"muted": True}),
                 lambda: sdk.set_muted("farm", muted=True)),
                ("channelTopic", dict(channel="farm", topic="badges", body={"enabled": False}),
                 lambda: sdk.set_topic("farm", "badges", enabled=False)),
                ("channelRead", dict(channel="feedback", body={"throughId": "aB99"}),
                 lambda: sdk.mark_channel_read("feedback", through_id="aB99")),
                ("walletDelivery", dict(channel="wallet", body={"delivery": "none"}),
                 lambda: sdk.set_wallet_delivery(delivery="none")),
                ("walletThreshold", dict(channel="wallet", body={"threshold": 2147483647}),
                 lambda: sdk.set_wallet_threshold(threshold=2147483647)),
            ):
                with self.subTest(action=action):
                    send.reset_mock()
                    invoke()
                    send.assert_called_once()
                    m.perform(self.api, action, args)
                    actual = self.api.request_json.call_args
                    self.assertEqual(actual.args, send.call_args.args)
                    self.assertEqual(json.loads(actual.kwargs["body"]), send.call_args.kwargs["body"])
                    self.assertEqual(send.call_args.kwargs["statuses"], (204,))

    def test_channel_rejects_invalid_or_ambiguous_writes(self):
        for action, args in (
            ("channelMute", dict(channel="system", body={"muted": False})),
            ("channelMute", dict(channel="farm", body={"muted": 1})),
            ("channelMute", dict(channel="farm", body={"muted": True, "enabled": False})),
            ("channelTopic", dict(channel="../system", topic="x", body={"enabled": True})),
            ("channelTopic", dict(channel="farm", topic="%2f", body={"enabled": True})),
            ("channelTopic", dict(channel="farm", topic="maturity", body={"enabled": "false"})),
            ("channelTopic", dict(channel="wallet", topic="x", body={"enabled": True})),
            ("walletDelivery", dict(channel="wallet", body={"delivery": "ALL"})),
            ("walletThreshold", dict(channel="farm", body={"threshold": 1})),
            *(("channelRead", dict(channel="farm", body={"throughId": v})) for v in ("", "x"*33, None, 5)),
            *(("walletThreshold", dict(channel="wallet", body={"threshold": v}))
              for v in (-1, 2147483648, 1.1, False, "5")),
        ):
            with self.subTest(action=action, args=args), self.assertRaises(CheckinError):
                m.perform(self.api, action, args)
        self.api.request_json.assert_not_called()

    def test_channel_timeout_does_not_replay_write(self):
        self.api.request_json.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            m.perform(self.api, "channelMute", dict(channel="farm", body={"muted": True}))
        self.api.request_json.assert_called_once()

    def test_checkout_matches_uuid_and_forbids_zero(self):
        valid = "a"*32
        self.api.request_json.return_value = 200, {"operationId":str(UUID(valid))}
        m.perform(self.api, "checkout", {"body":{"kind":"draw", "operationId":str(UUID(valid))}})
        self.assertEqual(json.loads(self.api.request_json.call_args.kwargs["body"])["operationId"], valid)
        for value in ("0"*32, "", None, "bad"):
            with self.assertRaises(CheckinError):
                m.perform(self.api, "checkout", {"body":{"operationId":value}})
        self.api.request_json.assert_called_once()

    def test_packet_session_only(self):
        body = dict(kind="chat.red-packet", operationId="a"*32, data=dict(total=5, shares=1, mode="equal"))
        args = dict(c="room", m="msg", body=body)
        for op in ("card", "claim"):
            with self.assertRaises(CheckinError):
                m.perform(self.api, op, args)
        self.api.request_json.assert_not_called()
        self.assertEqual(m.packet_request("card", args)["body"], body)
        req = m.packet_request("claim", args)
        self.assertTrue(req["path"].endswith("/messages/msg/red-packet/claim"))
        self.assertIsNone(req["body"])
        for new_body in (dict(body, kind="group.poll"), dict(body, data=dict(total=55, shares=1, mode="equal"))):
            with self.assertRaises(CheckinError):
                m.packet_request("card", dict(args, body=new_body))

    def test_inbox_pages_deduplicate_and_refresh_head(self):
        def page(start, end):
            return 200, dict(conversations=[dict(id=str(i)) for i in range(start, end)])
        self.api.request_json.side_effect = [page(0, 200), page(199, 202), page(0, 200)]
        account = identity_key(self.api.origin, self.api.token)
        with patch.object(m, "HolaApi", return_value=self.api), patch.object(m, "origin_setting", return_value=self.api.origin):
            result = m.request(account, "inbox", {"query":{"take":200}})
        self.assertEqual(len(result["conversations"]), 202)
        self.assertEqual(self.api.request_json.call_args_list[1].kwargs["query"]["skip"], 200)
