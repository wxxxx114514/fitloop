"""Small explicit workflow shared by the Web UI and CLI. State lives in data.db."""
import re
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

import app
import consult
import core


class Event(BaseModel):
    kind: Literal["eat", "sleep", "train", "weigh", "recall", "goal", "end", "special", "query"]
    desc: str = ""
    slot: Literal["", "早", "午", "晚", "加餐", "下午"] = ""
    skipped: bool = False
    op: Literal["", "add", "amend", "drop"] = ""
    target: str = ""
    rpe: int | None = Field(default=None, ge=1, le=10)


class Parsed(BaseModel):
    events: list[Event] = Field(min_length=1, max_length=10)
    needs_clarify: bool = False


def weight(text, unit):
    # Only one value per event. Explicit units take precedence over the profile display unit.
    numbers = re.findall(r"(-?\d+(?:\.\d+)?)\s*(公斤|千克|kg|斤)?", text, re.I)
    if len(numbers) != 1:
        raise ValueError("请单独填写体重数值。")
    value, explicit = numbers[0]
    value = float(value)
    unit = explicit or unit
    return value / 2 if unit == "斤" else value


def perform(st, kind, text, **params):
    if kind == "eat":
        return app.do_eat(st, dict(params, desc=text))
    if kind == "recall":
        return app.do_recall(st, text)
    if kind == "special":
        return app.do_special(st, {"desc": text})
    if kind in ("weigh", "goal"):
        kg = weight(text, st["profile"].get("unit", "公斤"))
        if kind == "weigh":
            return app.do_weigh(st, kg)
        if not core.weight_sane(kg, None)[0]:
            raise ValueError("目标体重超出可记录范围。")
        st["profile"]["target_kg"] = kg
        return f"目标已更新为 {kg:g} kg。"
    if kind == "sleep":
        hours = core.parse_hours(text)
        if not hours or re.search(r"-\s*\d", text):
            raise ValueError("请填写大于 0 且不超过 24 的睡眠小时数。")
        recent = st.setdefault("sleep", [])
        if st["day"].get("sleep_h") is not None and recent:
            recent.pop()
        st["day"]["sleep_h"] = hours
        recent.append(hours)
        gate = core.sleep_gate(hours, recent)
        return gate["text"] or f"已记录睡眠 {hours:g} 小时。"
    if kind == "train":
        gate = core.sleep_gate(st["day"].get("sleep_h"), st.get("sleep"))
        if gate["cap"] in ("light", "none"):
            return "未记录训练。" + gate["text"]
        return app.do_train(st, dict(params, desc=text))
    if kind == "end":
        bucket, why = app.settlement(st)
        if not bucket:
            return why
        return app.today_summary(st) + f"\n今日结算：{bucket}" + (f"（{why}）" if why else "")
    raise ValueError("未知操作")


def quick(st, text):
    pending = st.get("pending", [])
    parts = [*pending, text]
    try:
        parsed = Parsed.model_validate(app.parse(st, "\n补充：".join(parts)))
    except ValidationError as exc:
        raise app.ModelError("没能识别这条记录，请换个说法或选择具体餐次。") from exc
    if parsed.needs_clarify and any(e.kind != "query" for e in parsed.events):
        if len(parts) >= 3:
            st.pop("pending", None)
            return "仍然无法确定份量，本次没有记账。请直接选择餐次填写食物和份量。"
        st["pending"] = parts
        return "请在随口记里补充份量或数量，也可以取消这条记录。"
    st.pop("pending", None)
    out = []
    for e in parsed.events:
        if e.kind == "query":
            out.append("请切换到「咨询」提问，随口记只处理记录。")
        elif e.op in ("drop", "amend"):
            out.append("请在「今日明细」中选择要修改或删除的餐食。")
        elif e.skipped and e.kind != "eat":
            out.append("已跳过未完成的活动。")
        else:
            if len(parsed.events) > 1 and not e.desc and e.kind != "end":
                raise app.ModelError("分项缺少原文，未保存本次记录，请分开提交。")
            out.append(perform(st, e.kind, e.desc or text, skipped=e.skipped, slot=e.slot, rpe=e.rpe))
    return "\n".join(out)


def dispatch(st, kind, text, **params):
    trace = []
    if kind == "cancel":
        st.pop("pending", None)
        return "已取消待补充的记录。"
    if core.is_medical(text) and params.get("op") != "drop":
        st["day"]["paused"] = True
        st.pop("pending", None)
        reply = core.MEDICAL_STOP
    elif st["day"].get("paused") and kind not in ("recall", "weigh", "eat"):
        reply = core.MEDICAL_STOP
    elif kind == "consult":
        reply = consult.ask(st, text, trace)
    elif kind == "quick":
        reply = quick(st, text)
    else:
        reply = perform(st, kind, text, **params)
    if kind in ("consult", "quick"):
        app.append_msg(st, "user", text)
        st["messages"][-1]["mode"] = kind
    app.append_msg(st, "assistant", reply)
    st["messages"][-1]["mode"] = kind
    if trace:
        st["messages"][-1]["tools"] = trace
    return reply
