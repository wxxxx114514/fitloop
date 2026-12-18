"""FitLoop persistence, model calls and record operations."""
import datetime
import json
import os
import sqlite3
import sys
import uuid
from pathlib import Path
from threading import RLock

import core
import plan_rules
import trend as trend_mod

HERE = os.path.dirname(os.path.abspath(__file__))
# One local user, one server process. Serialize load -> change -> save.
state_lock = RLock()


class ModelError(Exception):
    """A remote failure must never commit a partially changed state."""


DB = os.path.join(HERE, "data.db")

# ---------------- 模型 ----------------
def _read_env(path):
    cfg = {}
    if os.path.exists(path):
        for line in Path(path).read_text(encoding="utf-8", errors="ignore").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


def _client():
    """key 的来源：环境变量 → fitloop/.env → 项目根 .env。仓库里不放 key。"""
    from openai import OpenAI
    cfg = {}
    for p in (os.path.join(HERE, ".env"), os.path.join(os.path.dirname(HERE), ".env")):
        cfg.update({k: v for k, v in _read_env(p).items() if k not in cfg})
    key = os.environ.get("FITLOOP_API_KEY") or cfg.get("FITLOOP_API_KEY") or cfg.get("OPENAI_API_KEY")
    if not key:
        raise ModelError("没找到 API key：设置环境变量 FITLOOP_API_KEY，或在 fitloop/.env 里写 FITLOOP_API_KEY=...")
    base = os.environ.get("FITLOOP_BASE_URL") or cfg.get("FITLOOP_BASE_URL") or cfg.get("OPENAI_BASE_URL") or "https://api.deepseek.com"
    return OpenAI(api_key=key, base_url=base, timeout=30, max_retries=0)

def _json_call(system, user, max_tokens=400):
    return _json_msgs([{"role": "system", "content": system},
                       {"role": "user", "content": user}], max_tokens)


def _json_msgs(messages, max_tokens=400, tools=None):
    options = {"tools": tools} if tools else {"response_format": {"type": "json_object"}}
    try:
        with _client() as client:
            response = client.chat.completions.create(
                model=os.getenv("FITLOOP_MODEL", "deepseek-chat"), temperature=0,
                max_tokens=max_tokens, messages=messages, **options)
        msg = response.choices[0].message
        if tools and msg.tool_calls:
            return {"calls": [c.model_dump(exclude_none=True) for c in msg.tool_calls]}
        content = (msg.content or "").strip()
        if content.startswith("```") and content.endswith("```"):
            content = content[3:-3].removeprefix("json").strip()
        data = json.loads(content)
        if not isinstance(data, dict):
            raise ValueError
        return data
    except ModelError:
        raise
    except Exception as exc:
        raise ModelError("模型暂时无法返回有效结果，未保存本次操作，请重试。") from exc


PARSE_SYS = '''你是减脂记录解析器。把用户一句话解析成若干条记录，只输出 JSON。
kind 只能是: eat / train / weigh / sleep / goal / recall / special / query / end
slot 只能是: 早 / 午 / 晚 / 加餐 / 下午 / 空字符串
desc: 这一条对应的原话片段
skipped: true 表示说过但没做
needs_clarify: true 表示不给追加信息就算不准
op 只能省略或填 amend（改上一条）/ drop（删上一条）
输出: {"events":[{"kind":"eat","slot":"午","desc":"食堂两荤一素","skipped":false,"op":""}],
       "needs_clarify":false,"query_target":"","why":"一句话"}
如果用户是在纠正前面记错的东西（"不是卤蛋""刚才那个算多了""早上那个玉米饼其实是两个"），
就输出 op="amend"，desc 填纠正后的内容，target 填他在指哪一条（原话里的关键词，比如"玉米饼"）；
只说"刚才那个"就留空 target。
硬规则: 情绪/疲惫/想放弃 → special；受伤生病 → 只输出一条 special；纯提问 → query 且 query_target 填"这个"之类的原话；说睡了多久 → sleep，desc 保留原话；说要改目标体重 → goal；报体重 → weigh（weigh 永远不需要 needs_clarify）；问某一天吃过什么 → recall（desc 留日期原话）；说练了什么 → train（desc 留原话，有分钟数就带上 rpe 可省）'''

EST_SYS = '''把这段饮食换算成热量和三大营养素，只输出 JSON。
{"kcal":整数,"lo":整数,"hi":整数,"protein_g":整数,"carb_g":整数,"fat_g":整数,"sodium_mg":整数,"basis":"依据"}
区间要诚实：份量说不清的，lo/hi 拉开。'''

# ---------------- 存档 ----------------
OFFSET_FILE = os.path.join(HERE, ".dayoffset")


def day_offset():
    """测试用：假装过了几天。0 表示真实日期。"""
    try:
        return int(Path(OFFSET_FILE).read_text().strip() or "0")
    except Exception:
        return 0


def set_day_offset(n):
    Path(OFFSET_FILE).write_text(str(int(n)))


def now_day():
    """按凌晨 4 点切天，不按午夜。支持测试用的日期偏移。"""
    return core.day_key(datetime.datetime.now() + datetime.timedelta(days=day_offset()))

def init_db():
    con = sqlite3.connect(DB)
    con.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
    con.commit(); con.close()

def settlement(st):
    day = st["day"]
    if not day.get("items"):
        return None, "今天还没有饮食记录。"
    d = core.combine(day["items"])
    raw = core.classify_day(d["lo"], d["hi"], *st["plan"]["kcal_range"])["bucket"]
    expected = datetime.date.fromisoformat(day["date"])
    count = 1
    for prev in reversed(st.get("summaries", [])):
        expected -= datetime.timedelta(days=1)
        if prev["date"] != expected.isoformat() or prev.get("raw_bucket") not in ("low", "danger"):
            break
        count += 1
    day["raw_bucket"] = raw
    bucket, reason = core.streak_adjust(raw, count)
    level, _ = core.load_level(*core.load_snapshot(st.get("training", {}), day["date"]))
    day["bucket"], extra = core.escalate(bucket, level)
    return day["bucket"], extra or reason


def load():
    init_db()                      # 文件被删过也能自己把表建回来
    con = sqlite3.connect(DB)
    row = con.execute("SELECT v FROM kv WHERE k='state'").fetchone()
    con.close()
    if row:
        st = json.loads(row[0])
    else:
        st = {
            "profile": {"height": 175, "age": 20, "sex": "m", "start_kg": 78.0,
                        "target_kg": 68.0, "week": 1},
            "plan": {"kcal_range": [2070, 2270], "protein_g": 125},
            "day": {},
            "weights": [],
            "sleep": [],
            "messages": [],
            "start_date": now_day(),
        }
    today = now_day()
    if st["day"].get("date") != today:
        old = st["day"]
        if old.get("items") or old.get("sleep_h"):
            arch = st.setdefault("archive", {})
            arch[old["date"]] = {"items": old.get("items", []),   # 明细按天留，能回查
                                 "sleep_h": old.get("sleep_h")}
            for k in list(arch)[:-120]:
                arch.pop(k, None)
            settlement(st)
            summary = dict(core.compress_day(old), raw_bucket=old.get("raw_bucket"))
            st.setdefault("summaries", []).append(summary)
            st["summaries"] = st["summaries"][-365:]
        st.pop("pending", None)
        st["messages"] = []
        st["day"] = {"date": today, "kcal": 0, "lo": 0, "hi": 0, "protein": 0,
                     "items": [], "events": [], "sleep_h": None}
    # Stable even before the first save of an older database.
    for index, item in enumerate(st["day"]["items"]):
        if not item.get("id"):
            item["id"] = f"legacy-{st['day']['date']}-{index}"
    return st

def save(st):
    con = sqlite3.connect(DB)
    con.execute("INSERT OR REPLACE INTO kv (k,v) VALUES ('state',?)", (json.dumps(st, ensure_ascii=False),))
    con.commit(); con.close()

# ---------------- 各步骤 ----------------
def append_msg(st, role, text, at=None):
    """对话只有这一个写入口。CLI、Web 都走它。"""
    st.setdefault("messages", []).append(
        {"role": role, "text": text, "at": at or datetime.datetime.now().strftime("%H:%M")})
    st["messages"] = st["messages"][-200:]


def digest(st):
    """Current facts for the parser and the read-only assistant."""
    d = core.combine(st["day"]["items"])
    lo, hi = st["plan"]["kcal_range"]
    done = "；".join((i.get("desc") or "")[:14] for i in st["day"]["items"][-6:]) or "还没记"
    hist = st.get("summaries", [])[-3:]      # 更早的留在库里，需要再查，不进上下文
    past = " ｜ ".join(core.summarize_line(s) for s in hist) or "（还没有历史）"
    return (f"最近几天：{past}\n"
            f"今天已吃 {d['kcal']:.0f} 大卡（额度 {lo}~{hi}），"
            f"蛋白 {d['protein_g']:.0f}/{st['plan']['protein_g']}g。已记过：{done}")


def parse(st, text):
    """只解析当前随口记和用户补充，避免历史事件被重复写入。"""
    sys_prompt = PARSE_SYS + "\n\n【今天的事实，只作参考，不要解析它】" + digest(st)
    return _json_call(sys_prompt, text)

def estimate(desc):
    return _json_call(EST_SYS, desc)

def _food_estimate(desc):
    est = estimate(desc)
    if not isinstance(est, dict) or est.get("_error"):
        raise ModelError("无法估算这份食物，记录未变。")
    result = {}
    for key in ("kcal", "lo", "hi", "protein_g", "carb_g", "fat_g", "sodium_mg"):
        value = est.get(key, 0 if key in ("carb_g", "fat_g", "sodium_mg") else None)
        if type(value) not in (int, float) or not 0 <= value <= 1_000_000:
            raise ModelError("营养数据格式异常，记录未变。")
        result[key] = value
    if not result["lo"] <= result["kcal"] <= result["hi"]:
        raise ModelError("估算区间异常，记录未变。")
    return result


def do_eat(st, ev):
    day = st["day"]
    items = day["items"]
    op = ev.get("op") or "add"
    old = {}
    if op in ("amend", "drop"):
        if ev.get("id"):
            index = next((i for i, it in enumerate(items) if it.get("id") == ev["id"]), None)
        else:
            index = core.find_item(items, ev.get("target"))
        if index is None:
            return "今天没找到这条记录，请在今日明细中选择。"
        old = items[index]
    elif op != "add":
        raise ValueError("不支持的记录操作")
    if op == "drop":
        items.pop(index)
        head = f"已删除「{old['desc']}」。"
    else:
        desc = (ev.get("desc") or "").strip()
        if not desc:
            raise ValueError("请填写食物名称和份量")
        skipped = ev.get("skipped") is True
        est = (dict(kcal=0, lo=0, hi=0, protein_g=0, sodium_mg=0)
               if skipped else _food_estimate(desc))
        item = dict(est, desc=desc, skipped=skipped, id=old.get("id") or uuid.uuid4().hex,
                    slot=ev.get("slot") or old.get("slot", ""),
                    at=old.get("at") or datetime.datetime.now().strftime("%H:%M"))
        if op == "amend":
            items[index] = item
        else:
            items.append(item)
        verb = "改掉了" if old else "记下了"
        head = f"{verb}：{desc} ≈ {est['kcal']:g} 大卡（{est['lo']:g}~{est['hi']:g}）"
    day["sodium"] = sum(int(i.get("sodium_mg") or 0) for i in items)
    st.setdefault("sodium_by_date", {})[day["date"]] = day["sodium"]
    day.pop("bucket", None)
    day.pop("raw_bucket", None)
    return head + f"\n今天合计 {core.combine(items)['kcal']:.0f} 大卡。"


def do_weigh(st, kg):
    ref = st["weights"][-1][1] if st["weights"] else st["profile"].get("start_kg")
    ok, why = core.weight_sane(kg, ref)
    if not ok:
        return "没收这一条：" + why + "。重报一次？"
    sd = datetime.date.fromisoformat(st["start_date"])
    idx = (datetime.date.fromisoformat(st["day"]["date"]) - sd).days
    prev = st["weights"][-1][1] if st["weights"] else None
    st["weights"].append([idx, kg])
    j = trend_mod.judge([(p[0], p[1]) for p in st["weights"]])
    line = f"记下 {kg} kg。{j['text']}"
    if j["kg_per_week"] is not None:
        line += f"（约 {j['kg_per_week']} kg/周）"
    yday = (datetime.date.fromisoformat(st["day"]["date"]) - datetime.timedelta(days=1)).isoformat()
    sod = st.get("sodium_by_date", {}).get(yday)
    hint = core.water_weight_hint(None if prev is None else kg - prev, sod)
    if hint:
        line += "\n" + hint
    return line

def do_train(st, ev, text=""):
    """训练记录必须落到 state，否则 escalate 永远是死代码。"""
    mins = ev.get("minutes") or core.parse_minutes(ev.get("desc") or text)
    if mins is None:
        return "请补充运动时长，例如跑步 30 分钟。"
    ok, why = core.minutes_sane(mins)
    if not ok:
        return f"没收这一条训练：{why}。重报一次？"
    tr = st.setdefault("training", {})
    today = st["day"]["date"]
    cur = dict(tr.get(today) or {"minutes": 0, "rpe": 6})
    if mins:
        cur["minutes"] += mins
    try:
        cur["rpe"] = int(ev.get("rpe") or cur.get("rpe") or 6)
    except (TypeError, ValueError):
        pass
    tr[today] = cur

    sessions, week, streak = core.load_snapshot(tr, today)
    lvl, why = core.load_level(sessions, week, streak)
    out = [f"记下训练 {cur['minutes']} 分钟（今天）。本周共 {week} 分钟。"]
    hint = core.deload_hint(sessions_7d=len(sessions), rpe_now=cur.get("rpe"),
                            rpe_prev=st.get("last_rpe"), completion=st.get("completion"))
    st["last_rpe"] = cur.get("rpe")
    st["day"].pop("bucket", None)
    if hint:
        out.append(hint)
    if lvl == "high":
        out.append("负荷偏高，注意恢复。")
    elif lvl == "excessive":
        out.append(f"负荷过量（{why}）。这周别再加了，安排一天完全休息。")
    else:
        out.append("负荷正常。")
    return "\n".join(out)


def free_meal_status(st):
    """自由餐解锁：进度 → 档位 → 下次间隔。之前这条链全是死代码。"""
    import datetime as _dt
    p = st.get("profile", {})
    start, target = p.get("start_kg"), p.get("target_kg")
    cur = st["weights"][-1][1] if st.get("weights") else start
    if not start or not target or start == target:
        return None
    pl = plan_rules.progress_lower(start, target, cur)
    lv = plan_rules.apply_hysteresis(st.get("unlock_level", 0), pl)
    st["unlock_level"] = lv                       # 只升不降
    sd = _dt.date.fromisoformat(st["start_date"])
    day_index = (_dt.date.fromisoformat(now_day()) - sd).days + 1
    return plan_rules.free_meal_plan(day_index, lv)


def do_special(st, ev):
    """情绪类输入要接住，不能落到「没太听懂」。"""
    said = (ev.get("desc") or "") + (ev.get("why") or "")
    low = ("累", "烦", "不想", "没忍住", "放弃", "崩溃", "失败")
    if any(w in said for w in low):
        st["day"]["mood"] = "low"
        return ("先不聊计划。\n今天能记多少记多少，明天重新开始，不用补昨天的账。")
    return "记下了。今天按原计划走，别加码。"


def do_recall(st, text):
    """查某一天的记录。明细在 archive 里，老数据只剩摘要。"""
    import datetime as _dt
    today = _dt.date.fromisoformat(now_day())
    d = core.month_day(text, today)
    if not d:
        return "没听出是哪天。说个日期，比如「10月18日」或「昨天」。"
    rec = st["day"] if d == st["day"]["date"] else (st.get("archive") or {}).get(d)
    if isinstance(rec, list):            # 兼容早期只存列表的格式
        rec = {"items": rec, "sleep_h": None}
    if rec and not rec.get("items") and rec.get("sleep_h"):
        return f"{d} 记录了 {rec['sleep_h']:g} 小时睡眠，没有餐食明细。"
    if rec and rec.get("items"):
        rows = "\n".join(f"- {i.get('desc')} ≈ {i.get('kcal')} 卡" for i in rec["items"])
        extra = f"\n（那晚睡 {rec['sleep_h']:g} 小时）" if rec.get("sleep_h") else ""
        return f"{d} 记的：\n{rows}{extra}"
    summ = [x for x in st.get("summaries", []) if x.get("date") == d]
    if summ:
        s = summ[0]
        return f"{d}：吃 {s['kcal']} 卡，{s['entries']} 条。那天的明细没留，只有合计。"
    return f"{d} 这天没有记录。"


def today_summary(st):
    """问"我吃了多少"这种，直接查数，别让模型猜。"""
    d = core.combine(st["day"]["items"])
    lo, hi = st["plan"]["kcal_range"]
    rem = core.remaining(d["lo"], d["hi"], lo, hi)
    rem_lo, rem_hi = rem["left_lo"], rem["left_hi"]
    gap = core.protein_gap(st["plan"]["protein_g"], d["protein_g"])
    n = len(st["day"]["items"])
    line = f"今天记了 {n} 条，合计约 {d['kcal']:.0f} 大卡（区间 {d['lo']:.0f}~{d['hi']:.0f}）。\n"
    line += f"额度 {lo}~{hi}，还剩 {rem_lo:.0f}~{rem_hi:.0f}。"
    if gap > 0:
        line += f"\n蛋白还差 {gap:.0f}g → {core.protein_suggestion(gap)}"
    return line


def main():
    import workflow
    while True:
        try:
            text = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else input("随口记 > ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        if text in ("exit", "quit", "退出"):
            return
        if text:
            st = load()
            try:
                reply = workflow.dispatch(st, "quick", text)
                save(st)
                print(reply)
            except (ValueError, ModelError) as exc:
                print(exc)
        if len(sys.argv) > 1:
            return


if __name__ == "__main__":
    sys.modules["app"] = sys.modules[__name__]
    main()
