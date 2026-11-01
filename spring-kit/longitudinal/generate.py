"""从原有合成报告生成个人历史记录和免联网的演示页面。"""

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from random import Random

ROOT = Path(__file__).resolve().parent
SEED = 20261217


def make_daily(today: date, seed: int) -> list[dict]:
    """按日历取样。设备记录、家庭测量各有自己的缺测日期。"""
    rng = Random(seed)
    rows = []
    for offset in range(365, 0, -1):
        day = today - timedelta(days=offset)
        key = day.isoformat()
        weekend = day.weekday() >= 5
        walking = key >= "2026-03-01"
        cycling = key >= "2026-09-01" and day.weekday() in (1, 3, 5)
        offline = "2026-07-18" <= key <= "2026-07-26"
        activity = None
        if not offline and rng.random() > 0.045:
            steps = max(500, 4750 + 1550 * weekend + 1900 * walking + rng.randint(-2600, 2600))
            minutes = max(0, steps // 220 + 25 * cycling + rng.randint(-10, 10))
            activity = {"steps": steps, "minutes": minutes}
        pressure = None
        if day.weekday() in (0, 2, 4, 6) and rng.random() > 0.12:
            pressure = {"systolic": rng.randint(109, 131), "diastolic": rng.randint(68, 84)}
        glucose = None
        if day.weekday() in (1, 5) and rng.random() > 0.18:
            glucose = rng.randint(46, 58) / 10
        rows.append({"date": key, "activity": activity, "bp": pressure, "glucose": glucose})
    return rows


def make_bundle(seed: int = SEED) -> dict:
    source = json.loads((ROOT.parent / "reports.json").read_text(encoding="utf-8"))
    today = datetime.fromisoformat(source["now"]).date()
    reports = {r["id"]: r for r in source["reports"] if r["owner"] == source["user"]}
    events = [
        ("2025-11-19", "既往记录", "秋季曾有花粉过敏经历，用户自述。"),
        ("2025-12-17", "设备接入", "开始同步步数和活动时长，在家记录血压与空腹血糖。"),
        ("2026-03-01", "活动习惯", "工作日开始步行通勤。"),
        ("2026-05-20", "个人偏好", "希望每周日晚上八点收到记录整理提醒。"),
        ("2026-07-18", "设备停用", "旅行期间未佩戴手环，保留家庭测量记录。"),
        ("2026-07-27", "恢复同步", "手环重新接入，缺失日期不补零。"),
        ("2026-09-01", "活动习惯", "新增每周二、四、六骑行打卡。"),
        ("2026-12-01", "通知偏好", "已订阅新报告的体重对比，夜间免打扰。"),
    ]
    reminders = []
    for n in range(1, 211):
        day = today - timedelta(days=n)
        if day.weekday() == 6:
            reminders.append({
                "id": "weekly-" + day.isoformat(),
                "title": "整理本周运动记录",
                "created": "2026-05-20T16:00",
                "due": day.isoformat() + "T20:00",
            })
    reminders.insert(0, {
        "id": "review-1217",
        "title": "整理体检报告",
        "created": "2026-12-16T09:00",
        "due": today.isoformat() + "T20:00",
    })
    return {
        "synthetic": True,
        "seed": seed,
        "now": source["now"],
        "zone": source["zone"],
        "user": source["user"],
        "name": "林舟",
        "units": {"bp": "mmHg", "glucose": "mmol/L", "minutes": "分钟", "steps": "步"},
        "daily": make_daily(today, seed),
        "reports": [reports["A"], reports["C"]],
        "incoming": reports["B"],
        "history": [{"date": d, "title": t, "note": n} for d, t, n in events],
        "reminders": reminders,
    }


def build() -> None:
    data = make_bundle()
    template = (ROOT / "replay.html.in").read_text(encoding="utf-8")
    token = "<!--HEALTHMIND_DATA-->"
    if template.count(token) != 1:
        raise ValueError("模板缺少唯一的演示数据插入点")
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    html = template.replace(token, raw.replace("<", r"\u003c"))
    (ROOT / "demo.html").write_text(html, encoding="utf-8", newline="\n")
    (ROOT / "history.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    for metric in ("activity", "bp", "glucose"):
        print(metric, sum(row[metric] is not None for row in data["daily"]))
    print("历史事件", len(data["history"]), "提醒实例", len(data["reminders"]))


if __name__ == "__main__":
    build()
