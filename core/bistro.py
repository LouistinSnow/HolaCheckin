"""果果小馆。人工和托管共用同一套报价校验及逐桌回执，读操作从不发出指令。"""
from contextlib import ExitStack
from datetime import datetime, timedelta
from time import time
from uuid import uuid4

from core.api import HolaApi
from core.bistro_rules import Heat, check_home, guest, options, plan, quote, rare
from core.bistro_store import Ledger, binding, database, encode
from core.scheduler import WindowsScheduler, task_lock
from core.settings import BEIJING, BISTRO_TASK, FARM_TASK, FISHING_TASK, CheckinError, identity_key, origin_setting

ROOT = "/api/games/bistro"
LABELS = {"Meet": "登记稀客", "Cook": "手动下厨", "Steady": "稳火慢做", "Serve": "上菜"}


class PermissionDenied(CheckinError):
    """令牌权限不足时停止后台重试，等待用户重新授权。"""


def ticket(home, target):
    item = next((t for t in home["tickets"] if t["id"] == target), None)
    if not item:
        raise CheckinError("客单已变化，请刷新小馆。")
    return item


def observed(home, body):
    row = next((t for t in home["tickets"] if t["id"] == body["target"]), None)
    if not row:
        return False
    if body["action"] == "Meet":
        return bool(home.get("rareRegistered")) and rare(home, row)
    return row["status"] == "served" or (body["action"] == "Cook" and row["status"] == "cooking")


class Bistro:
    def __init__(self, api, ledger):
        self.api, self.book = api, ledger
        self.cfg = options(ledger.get("config", {}))
        self.status = ledger.get("status", "")
        self.home = None

    def check(self):
        if binding() != self.book.key:
            raise CheckinError("账号或站点已变化，小馆已停止操作。")

    def read(self):
        self.check()
        status, data = self.api.request("GET", ROOT)
        if status in (401, 403):
            raise PermissionDenied("请核对个人令牌、果果小馆（bistro）读取权限和账号资格。")
        if status != 200:
            raise CheckinError(self.api.reason(status, data))
        self.check()
        self.home = check_home(data)
        self.received = time()
        with self.book.db:
            self.book.remember(self.home)
            pending = self.book.get("pending")
            if pending and observed(self.home, pending["body"]):
                self.complete(pending, "已从当前桌次核实状态。")
        return self.home

    def complete(self, pending, message):
        body = pending["body"]
        self.status = f"{pending['guest']} · {LABELS[body['action']]}　{message}"
        self.book.log(self.status, tag=body["operationId"])
        self.book.set("pending", None)
        self.book.set("status", self.status)
        self.book.set("updated", time())

    def view(self):
        b = self.book
        return dict(home=self.home, received=self.received, account=b.key, active=b.active(),
                    config=self.cfg, rows=b.rows(), status=self.status, logs=b.recent(), voices=b.get("voices", {}),
                    heat=b.get("heat", {}), updated=b.get("updated"), pending=b.get("pending"), next=b.get("next", 0))

    def prepare(self, action, target, proposal=None, changes=None):
        h = self.home
        row = ticket(h, target)
        if action not in LABELS:
            raise CheckinError("不支持的小馆操作。")
        fields = dict(action=action, target=target)
        if action == "Meet":
            if not rare(h, row) or h.get("rareRegistered") or row["status"] != "waiting":
                raise CheckinError("请先核对当天的稀客状态。")
        elif action == "Serve":
            if row["status"] != "cooking":
                raise CheckinError("此桌尚未下锅或已经结算。")
            heat = Heat(h, row, changes or [])
            if datetime.fromisoformat(h["serverUtc"]).timestamp() + time() - self.received < heat.end:
                raise CheckinError("请等控火完成后再上菜。")
            fields["heatChanges"] = heat.changes
        else:
            if any(x["status"] == "cooking" for x in h["tickets"]):
                raise CheckinError("请先处理已下锅的菜。")
            if not proposal or quote(h, row, self.cfg, proposal["selected"]) != proposal:
                raise CheckinError("桌次、赠料、库存或报价已变化，请刷新后重新确认。")
            fields.update({k: proposal[k] for k in ("dish", "offer", "lots")})
        return fields

    def submit(self, action, target, proposal=None, changes=None, retry=False):
        self.check()
        fields = self.prepare(action, target, proposal, changes)
        pending = self.book.get("pending")
        if retry:
            if not pending or pending["body"] != dict(fields, operationId=pending["body"]["operationId"]):
                raise CheckinError("无法原样重试，请核对原客单。")
        elif pending:
            raise CheckinError("有未核对的操作，已阻止重复提交。")
        else:
            pending = dict(body=dict(fields, operationId=uuid4().hex), quote=proposal,
                           guest=guest(ticket(self.home, target)), day=self.home["day"])
            with self.book.db:
                self.book.set("pending", pending)
                self.book.set("updated", time())
        self.check()
        status, reply = self.api.request("POST", ROOT + "/commands", body=encode(pending["body"]))
        if status in (400, 401, 403, 404, 422) or (status == 200 and reply and reply.get("succeeded") is False):
            error = ("需要果果小馆（bistro）读写权限。" if status == 403 else
                     (reply or {}).get("message") or self.api.reason(status, reply))
            with self.book.db:
                self.book.log(f"{LABELS[action]}未完成　{error}")
                self.book.set("pending", None)
            if status in (401, 403):
                raise PermissionDenied(error)
            raise CheckinError(error)
        if status != 200 or not reply or reply.get("succeeded") is not True:
            raise CheckinError("小馆回执不完整，已保存原请求，请刷新核对。")
        # 即使请求成功也须重读，不能用请求前的首桌赠料、库存或余额处理下一桌。
        self.read()
        if self.book.get("pending"):
            raise CheckinError("已收到回执，客单状态尚未更新，请刷新核对。")
        if reply.get("message"):
            self.status = reply["message"]
            with self.book.db:
                self.book.set("status", self.status)
        return self.home

    def reconcile(self, operation):
        pending = self.book.get("pending")
        if not pending:
            return
        body = pending["body"]
        if operation != body["operationId"] or pending["day"] != self.home["day"]:
            raise CheckinError("操作编号或营业日已变化，不能提交。请先核对客单。")
        self.submit(body["action"], body["target"], pending["quote"], body.get("heatChanges"), retry=True)

    def discard(self, operation):
        pending = self.book.get("pending")
        if not pending:
            return
        if operation != pending["body"]["operationId"]:
            raise CheckinError("待核对的操作已经变化，请重新查看。")
        self.status = f"{pending['guest']} · 已放弃本机重试，未撤销站点操作。"
        with self.book.db:
            self.book.set("pending", None)
            self.book.set("status", self.status)
            self.book.set("updated", time())
            self.book.log(self.status, tag=operation)

    def run(self, worker):
        # 最多五桌常客、一桌稀客、一次登记。每次回执后重新判断，绝不接管手动灶台。
        for _ in range(8):
            if self.book.get("pending"):
                raise CheckinError("上次动作仍待核对，已停止后续营业。")
            if worker and not self.book.active():
                return
            day = self.home["day"]
            choice, reason = plan(self.home, self.cfg, self.book.spent(day))
            if not choice:
                self.status = reason
                break
            action, row, q = choice
            self.submit(action, row["id"], q)
            if self.home["day"] != day:
                self.status = "营业日已切换，下一轮重新检查。"
                break
        now = datetime.fromisoformat(self.home["serverUtc"]).astimezone(BEIJING)
        midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=2, microsecond=0)
        done = self.home["tickets"] and all(t["status"] == "served" for t in self.home["tickets"])
        with self.book.db:
            self.book.set("next", time() + ((midnight-now).total_seconds() if done else 300))
            self.book.set("status", self.status)
            self.book.set("updated", time())


def operate_bistro(command, *, account=None, config=None, enable=False, action=None, target=None,
                   proposal=None, changes=None, operation=None, day=None):
    worker = command == "_bistro-run"
    with task_lock(BISTRO_TASK, "小馆", 15000 if command == "bistro-pause" else 0), database() as db:
        key = binding()
        global_state = Ledger(db, "*")
        owner = global_state.get("active")
        if worker and (not owner or key != owner):
            return
        if account != key and command not in ("bistro-status", "bistro-view", "_bistro-run"):
            raise CheckinError("请重新加载当前账号的小馆。")
        book = Ledger(db, key)
        scheduler = WindowsScheduler()
        if worker and book.get("next", 0) > time():
            return
        if command == "bistro-pause":
            with db:
                if owner == key:
                    global_state.set("active", None)
                book.set("status", "小馆托管已暂停。")
                book.set("updated", time())
            if owner == key:
                scheduler.remove_task(BISTRO_TASK)
            return {"paused": True}
        try:
            api = HolaApi(origin_setting(), "bistro")
            if api.url.scheme != "https" or identity_key(api.origin, api.token) != key:
                raise CheckinError("请确认小馆账号与 HTTPS 站点。")
            shop = Bistro(api, book)
            automatic = worker or command == "bistro-once"
            with ExitStack() as stack:
                if automatic or command == "bistro-reconcile" or action in ("Cook", "Steady"):
                    # 农场、渔场各自已有跨进程锁。固定顺序且不阻塞手动上菜。
                    for lock, title in ((FARM_TASK, "农场"), (FISHING_TASK, "渔场")):
                        stack.enter_context(task_lock(lock, title, 3000 if worker else 0))
                shop.read()
                if automatic:
                    if not worker and (day != shop.home["day"] or config != shop.cfg):
                        raise CheckinError("营业日或托管设置已变化，请刷新后重新确认。")
                    shop.run(worker)
                elif command == "bistro-action":
                    shop.submit(action, target, proposal, changes)
                elif command == "bistro-reconcile":
                    shop.reconcile(operation)
                elif command == "bistro-discard":
                    if owner == key:
                        raise CheckinError("请先暂停托管，再放弃重试。")
                    shop.discard(operation)
                elif command == "bistro-status":
                    return dict(day=shop.home["day"], active=book.active(), status=shop.status,
                                tables=len(shop.home["tickets"]), pending=bool(book.get("pending")),
                                served=sum(t["status"] == "served" for t in shop.home["tickets"]),
                                skill=shop.home["skill"], unlocked=len(shop.home["unlocked"]))
                elif command == "bistro-settings":
                    shop.cfg = options(config)
                    if enable:
                        if book.get("pending"):
                            raise CheckinError("请先核对上一笔操作。")
                        scheduler.register_recurring(BISTRO_TASK, "_bistro-run")
                    with db:
                        if enable or owner == key:
                            global_state.set("active", key if enable else None)
                        shop.status = "小馆托管已开启。" if enable else "已保存设置，当前为手动营业。"
                        book.set("config", shop.cfg)
                        book.set("next", 0)
                        book.set("updated", time())
                        book.set("status", shop.status)
                        book.log(shop.status)
                    if not enable and owner == key:
                        scheduler.remove_task(BISTRO_TASK)
            if not worker:
                return shop.view()
        except (CheckinError, OSError, KeyError, TypeError, ValueError) as err:
            if worker:
                with db:
                    message = f"营业已中止　{err}"
                    if isinstance(err, PermissionDenied):
                        global_state.set("active", None)
                        message += "　已暂停托管。"
                    book.set("status", message)
                    book.set("updated", time())
                    book.set("next", time() + 300)
                    kind = "error" if book.get("config", {}).get("errorAlert", True) else ""
                    book.log(message, kind, f"error:{int(time() // 3600)}:{str(err)[:64]}")
                if isinstance(err, PermissionDenied):
                    scheduler.remove_task(BISTRO_TASK)
            raise
