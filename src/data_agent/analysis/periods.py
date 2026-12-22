"""Calendar periods use inclusive starts and exclusive ends, in Shanghai time."""
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo


def shift_month(d: date, count: int) -> date:
    year, month = divmod(d.year * 12 + d.month - 1 + count, 12)
    return date(year, month + 1, 1)


def period(text: str, anchor: date | None = None) -> tuple[date, date]:
    today = anchor or datetime.now(ZoneInfo("Asia/Shanghai")).date()
    month = today.replace(day=1)
    year = month.replace(month=1)
    if text in ("今天", "昨天"):
        start = today - timedelta(days=int(text == "昨天"))
        return start, start + timedelta(days=1)
    if text in ("本周", "上周"):
        start = today - timedelta(days=today.weekday() + 7 * (text == "上周"))
        return start, start + timedelta(days=7)
    if match := re.fullmatch(r"(?:最近|近)([1-9]\d{0,2})(天|个月)", text):
        n = int(match[1])
        if match[2] == "天":
            return today - timedelta(days=n-1), today + timedelta(days=1)
        return shift_month(month, 1-n), shift_month(month, 1)
    if text in ("本月", "上月", "上个月"):
        start = shift_month(month, 0 if text == "本月" else -1)
        return start, shift_month(start, 1)
    if text in ("本季度", "上季度"):
        start = month.replace(month=1 + (today.month - 1)//3*3)
        start = shift_month(start, -3 if text == "上季度" else 0)
        return start, shift_month(start, 3)
    if text in ("今年", "去年"):
        start = shift_month(year, -12 if text == "去年" else 0)
        return start, shift_month(start, 12)
    match = re.fullmatch(r"(\d{4})年(?:(\d{1,2})月|第?([一二三四1234])季度)?", text)
    if not match:
        raise ValueError("请指定年份、年月、季度或明确的相对周期")
    start = date(int(match[1]), 1, 1)
    if match[2]:
        start = start.replace(month=int(match[2]))
        return start, shift_month(start, 1)
    if match[3]:
        index = "一二三四1234".index(match[3]) % 4
        start = shift_month(start, index * 3)
        return start, shift_month(start, 3)
    return start, shift_month(start, 12)
