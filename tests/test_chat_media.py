"""媒体传输和群设置只使用模拟回执，禁止连接实站。"""

from base64 import b64encode
from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from PIL import Image

from core import chat_media as media, messaging
from core.settings import CheckinError

MID = "a" * 32
OP = "b" * 32
MSG = "c" * 32
FUTURE = "2099-12-20T10:00:00Z"


class MediaTests(TestCase):
    def setUp(self):
        self.api = Mock(origin="https://example.invalid/hola", token="private")
        self.api.url = urlsplit(self.api.origin)
        self.api.reason.return_value = "服务器拒绝"
        self.quota = dict(limitCount=5, usedCount=0, limitBytes=20000, usedBytes=1, filesEnabled=True,
                          maxFileBytes=10000, maxImageBytes=10000, extensions=["txt", "pdf"])
        self.connect = self.enterContext(patch("core.chat_media.http.client.HTTPSConnection"))
        self.client = self.connect.return_value
        self.response = self.client.getresponse.return_value
        self.response.status = 200
        self.response.getheader.return_value = None

    def test_raw_upload_and_filename(self):
        self.api.request_json.return_value = 200, self.quota
        payload = b"Example file"
        self.response.read.return_value = json.dumps(dict(fileName="说明.txt", bytes=len(payload), mediaId=MID)).encode()
        args = dict(kind="file", operationId=OP, name="说明.txt", bytes=b64encode(payload))
        progress = Mock()
        self.assertEqual(media.upload(self.api, args, progress), {"mediaId": MID})
        self.client.putrequest.assert_called_once_with("PUT", "/hola/api/messaging/media/files/"+OP+"?name=%E8%AF%B4%E6%98%8E.txt")
        self.client.putheader.assert_any_call("Content-Type", "application/octet-stream")
        self.client.send.assert_called_once_with(payload)
        progress.assert_called_once_with(100)
        self.api.request_json.assert_called_once_with("GET", "/api/messaging/media/quota", query=None, body=None)

    def test_image_content_and_limits(self):
        image = BytesIO()
        Image.new("RGB", (3, 3)).save(image, format="PNG")
        raw = image.getvalue()
        self.assertEqual(media.validate_upload(self.quota, "file", raw, False), "image/png")
        for quota in (dict(maxImageBytes=2), dict(usedCount=5), dict(usedBytes=19999)):
            with self.assertRaises(CheckinError):
                media.validate_upload(dict(self.quota, **quota), "file", raw, False)
        with self.assertRaises(CheckinError):
            media.validate_upload(self.quota, "fake.png", b"fake", False)
        for name in ("../name.txt", "a.exe", "f:secret.txt", "nul.txt", "甲"*82+".txt", "foo\\bar.txt"):
            with self.assertRaises(CheckinError):
                media.validate_upload(self.quota, name, b"data", True)
        self.api.request_json.return_value = 200, self.quota
        self.response.status = 429
        self.response.getheader.return_value = "25"
        with self.assertRaises(CheckinError) as failure:
            media.upload(self.api, dict(kind="image", operationId=OP, bytes=b64encode(raw)), None)
        self.assertEqual(failure.exception.retry_after, 25)

    def test_file_needs_user_destination_and_no_credentials_go_to_external_link(self):
        args = dict(kind="file", media=MID, m=MSG, size=4)
        with self.assertRaises(CheckinError):
            media.download(self.api, args)
        self.api.request_json.assert_not_called()
        self.api.request_json.return_value = 200, dict(url="https://store.invalid/get?sig=hidden", expiresAt=FUTURE)
        self.response.read.return_value = b"data"
        self.assertEqual(media.download(self.api, args, "chosen"), b"data")
        self.connect.assert_called_with("store.invalid", None, timeout=45)
        self.client.request.assert_called_once_with("GET", "/get?sig=hidden", headers={})
        self.response.status = 308
        with self.assertRaises(CheckinError) as error:
            media.download(self.api, args, "chosen")
        self.assertNotIn("hidden", str(error.exception))
        self.assertEqual(self.client.request.call_count, 2)

    def test_exact_subpath_and_expiry(self):
        query = dict(messageId=MSG, variant="thumb")
        path = f"/api/messaging/media/{MID}/content?messageId={MSG}&variant=thumb"
        for prefix in ("", "/hola"):
            host, _, resource, headers = media.resource(self.api, dict(url=prefix+path), MID, False, query)
            self.assertEqual((host, resource), ("example.invalid", "/hola"+path))
            self.assertEqual(headers, {"Authorization": "Bearer private"})
        for url in ("//external.invalid"+path, "http://outside.invalid/get", "/api/profiles/me",
                    path.replace(MSG, OP), path+"&next=x", "https://user@external.invalid/file"):
            with self.assertRaises(CheckinError):
                media.resource(self.api, dict(url=url), MID, False, query)
        args = dict(kind="image", media=MID, m=MSG, variant="thumb")
        self.api.request_json.return_value = 200, dict(url=path, expiresAt="2000-01-01T00:00:00Z")
        with self.assertRaises(CheckinError):
            media.download(self.api, args)
        self.connect.assert_not_called()
        self.api.request_json.return_value = 200, dict(url=path, expiresAt=FUTURE)
        self.response.read.return_value = b"RIFF....WEBP"
        self.assertTrue(media.download(self.api, args)["src"].startswith("data:image/webp;base64,"))
        self.response.read.return_value = b"<html>"
        with self.assertRaises(CheckinError):
            media.download(self.api, args)

    def test_failed_upload_or_switched_account_never_sends(self):
        with patch.object(media, "HolaApi", return_value=self.api), patch.object(media, "origin_setting"):
            with self.assertRaises(CheckinError):
                media.transfer("wrong", "upload", {})
        self.api.request_json.assert_not_called()
        self.connect.assert_not_called()
        self.api.request_json.return_value = 403, {}
        with self.assertRaisesRegex(CheckinError, "chat"):
            media.upload(self.api, dict(kind="image", operationId=OP, bytes=b64encode(b"raw")), None)
        self.connect.assert_not_called()

    def test_message_paths_and_receipts(self):
        body = dict(action="nickname", value="新昵称", version=0, joinedSequence=2)
        args = dict(c="g", u="user", body=body)
        self.api.request_json.return_value = 204, None
        self.assertTrue(messaging.perform(self.api, "member", args))
        self.assertEqual(self.api.request_json.call_args.args, ("PUT", "/api/messaging/groups/g/members/user/settings"))
        self.assertEqual(json.loads(self.api.request_json.call_args.kwargs["body"]), body)
        for invalid in (dict(action="bad"), dict(action="hide", value=True), dict(action="silence", value="15"),
                        dict(value="🌱"*13), dict(joinedSequence=None), dict(version=-1)):
            with self.assertRaises(CheckinError):
                messaging.perform(self.api, "member", dict(args, body=dict(body, **invalid)))
        self.api.request_json.return_value = 400, {"messageError": "group-member-changed"}
        with self.assertRaises(CheckinError) as conflict:
            messaging.perform(self.api, "member", args)
        self.assertEqual(conflict.exception.message_code, "group-member-changed")
        self.api.request_json.return_value = 200, dict(id=MSG, recalledAt=FUTURE)
        messaging.perform(self.api, "recall", dict(c="room", m=MSG))
        self.api.request_json.assert_called_with("PUT", f"/api/messaging/conversations/room/messages/{MSG}/recall",
                                                query=None, body=None)
        with self.assertRaises(CheckinError):
            messaging.perform(self.api, "recall", dict(c="room", m=MID))

    def test_bundle_and_sticker_fail_closed(self):
        self.api.request_json.return_value = 204, None
        bundle = dict(sourceConversationId=OP, messageIds=[MSG], operationId=OP)
        self.assertTrue(messaging.perform(self.api, "bundle", dict(c=MID, body=bundle)))
        for ids in ([], [MSG, MSG], list(map(str, range(21)))):
            with self.assertRaises(CheckinError):
                messaging.perform(self.api, "bundle", dict(c=MID, body=dict(bundle, messageIds=ids)))
        for invalid in (dict(enabled=True), dict(enabled=False, messageId=MSG),
                        dict(enabled=True, messageId=MSG, uploadOperationId=OP)):
            with self.assertRaises(CheckinError):
                messaging.perform(self.api, "sticker", dict(media=MID, body=invalid))
        self.api.request_json.return_value = 200, True
        with self.assertRaises(CheckinError):
            messaging.perform(self.api, "bundle", dict(c=MID, body=bundle))
