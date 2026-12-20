"""只读排行榜。名次、并列和本人资格由站点计算。"""

from datetime import datetime

from core.api import HolaApi, close_connection
from core.guides import read_guide
from core.settings import BEIJING, CheckinError, identity_key, token_for


BOARDS = {
    "2048": ("果园 2048", "分"),
    "flying-bird": ("果果飞鸟", "分"),
    "minesweeper": ("田园扫雷", "秒"),
    "snake": ("果园贪吃蛇", "个苹果"),
    "drawing-wins": ("你画我猜 · 冠军", "次"),
    "fishing-catches": ("渔获数量", "尾"),
    "golden": ("黄金收藏", "件"),
    "scratch": ("果果乐 · 净收益", "果果"),
    "scratch-count": ("果果乐 · 揭晓数量", "张"),
    "fruit": ("果果余额", "果果"),
}
PERIODS = {"all": "总榜", "week": "周榜", "month": "月榜"}


def periods(board):
    if board == "fruit":
        return ("all",)
    return tuple(PERIODS)


def score_text(board, row):
    """保留扫雷毫秒精度，及 2048 的同局最大方块。"""
    if board == "minesweeper" and row.get("elapsedMilliseconds") is not None:
        seconds, ms = divmod(int(row["elapsedMilliseconds"]), 1000)
        return f"{seconds}.{ms:03d} 秒"
    score = f"{int(row['score']):,} {BOARDS[board][1]}"
    if board == "2048" and row.get("maxTile") is not None:
        score += f"    ·    最大方块 {int(row['maxTile']):,}"
    return score


def read_board(origin, board, period, page, account=None):
    if board not in BOARDS or period not in periods(board) or type(page) is not int or page < 1:
        raise CheckinError("请选择可用的榜单、周期和页码。")
    if board == "fishing-catches" and period == "month":
        # 综合接口的渔获榜不接受 month。其余周期继续使用原 rank 权限。
        return read_guide(origin, account or identity_key(origin, token_for(origin)),
                          "catches", period=period, page=page)
    api = HolaApi(origin, "rank")
    try:
        status, data = api.request("GET", "/api/leaderboards", query=dict(board=board, period=period, page=page))
    finally:
        close_connection()
    if status in (401, 403):
        raise CheckinError("请核对令牌有效期及 rank 读取权限。")
    if status != 200 or not data or data.get("error"):
        raise CheckinError(api.reason(status, data))
    if data.get("board") != board or data.get("period") != period:
        raise CheckinError("站点返回的榜单或周期与选择不一致。")

    def entry(row):
        return dict(name=row["displayName"], avatar=row.get("avatarKey") or "sprout",
                    rank=int(row["rank"]) if row.get("rank") is not None else None,
                    score=score_text(board, row), mine=row.get("isSelf") is True)

    try:
        total, size = int(data["totalCount"]), int(data["pageSize"])
        if size <= 0 or total < 0 or not isinstance(data["items"], list):
            raise ValueError
        updated = datetime.fromisoformat(data["updatedUtc"]).astimezone(BEIJING)
        return dict(items=[entry(row) for row in data["items"]], me=entry(data["me"]),
                    eligible=data["canRank"], total=total, page=int(data["page"]),
                    pages=max(1, int(data.get("totalPages", (total + size - 1) // size))),
                    updated=updated.strftime("%m-%d %H:%M:%S"),
                    rewards=[int(n) for n in data.get("monthlyRewards") or []] if period == "month" else [])
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
        raise CheckinError("站点返回的排行榜数据不完整，请刷新重试。") from None
