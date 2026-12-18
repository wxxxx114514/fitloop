"""Single-user FitLoop Web service."""
import datetime
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

import app as engine
import consult
import core
import workflow
import plan_rules


@asynccontextmanager
async def lifespan(app):
    async with consult.kb.running():
        yield


api = FastAPI(lifespan=lifespan)
HTML = Path(__file__).parent / "static" / "index.html"


@api.get("/favicon.ico")
def favicon():
    return Response(status_code=204)


def snapshot(st=None):
    st = engine.load() if st is None else st
    p, day = st["profile"], st["day"]
    d = core.combine(day["items"])
    cur = st["weights"][-1][1] if st["weights"] else p["start_kg"]
    prog = plan_rules.progress(p["start_kg"], p["target_kg"], cur)
    sd = datetime.date.fromisoformat(st["start_date"])
    week = (datetime.date.fromisoformat(day["date"]) - sd).days // 7 + 1
    lo, hi = st["plan"]["kcal_range"]
    rem = core.remaining(d["lo"], d["hi"], lo, hi)
    gap = core.protein_gap(st["plan"]["protein_g"], d["protein_g"])
    return {
        "week": week, "date": day["date"], "items": day["items"],
        "pending": st.get("pending", []), "paused": day.get("paused", False),
        "minutes": st.get("training", {}).get(day["date"], {}).get("minutes", 0),
        "sleep_h": day.get("sleep_h"),
        "start_kg": p["start_kg"], "target_kg": p["target_kg"], "current_kg": round(cur, 1),
        "remain_kg": round(cur - p["target_kg"], 1),
        "progress": None if prog is None else max(0.0, min(1.0, prog)),
        "eaten": round(d["kcal"]), "kcal_lo": lo, "kcal_hi": hi,
        "remaining_lo": round(rem["left_lo"]), "remaining_hi": round(rem["left_hi"]),
        "protein": round(d["protein_g"]), "protein_target": st["plan"]["protein_g"],
        "protein_gap": round(gap), "weigh_interval": plan_rules.weigh_interval_days(week),
        "weighs": len(st["weights"]), "profile_complete": core.profile_complete(p),
        "unit": p.get("unit", "公斤"), "messages": st.get("messages", [])[-60:],
        "bmr": st["plan"].get("bmr"), "tdee": st["plan"].get("tdee"),
    }


class ChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["consult", "quick", "cancel", "eat", "train", "weigh", "sleep",
                  "goal", "end", "recall"] = "consult"
    text: str = Field(default="", max_length=2000)
    slot: Literal["早", "午", "晚", "加餐", "下午", ""] = ""
    op: Literal["add", "amend", "drop"] = "add"
    id: str | None = Field(default=None, min_length=1, max_length=80)
    skipped: bool = False
    minutes: int | None = Field(default=None, ge=1, le=core.MINUTES_CAP)
    rpe: int | None = Field(default=None, ge=1, le=10)

    @model_validator(mode="after")
    def validate_action(self):
        if self.kind != "train" and (self.minutes is not None or self.rpe is not None):
            raise ValueError("运动参数只适用于运动记录")
        if self.kind == "eat":
            if (self.op == "add") != (self.id is None):
                raise ValueError("编辑或删除必须指定记录 ID")
            if self.op == "add" and not self.slot:
                raise ValueError("请选择餐次")
            if self.skipped and self.op != "drop":
                self.text = self.text or "未进餐"
            if self.op == "drop":
                return self
        elif self.slot or self.skipped or self.id or self.op != "add":
            raise ValueError("餐食参数只适用于饮食记录")
        if not self.text and self.kind not in ("cancel", "end") and self.minutes is None:
            raise ValueError("请填写内容")
        return self


class ProfileIn(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    height_cm: float = Field(gt=0, le=300)
    weight_kg: float = Field(ge=30, le=300)
    age: int = Field(gt=0, le=130)
    sex: Literal["m", "f"] = "m"
    activity: Literal["久坐", "轻度", "中等", "很活跃"] = "轻度"
    days_per_week: str = "3-4"
    workout_way: str = ""
    unit: Literal["公斤", "斤"] = "公斤"
    target_kg: float | None = Field(default=None, ge=30, le=300)


@api.post("/api/profile")
def profile(body: ProfileIn):
    with engine.state_lock:
        st = engine.load()
        p = st["profile"]
        p.update(body.model_dump(exclude={"target_kg"}))
        plan = core.make_plan(p)
        p["target_kg"] = body.target_kg or plan["suggest_target_kg"]
        st["plan"].update({k: plan[k] for k in ("kcal_range", "protein_g", "bmr", "tdee")})
        p["start_kg"] = body.weight_kg
        engine.save(st)
        return {"ok": True, "state": snapshot(st)}


@api.get("/", response_class=HTMLResponse)
def index():
    cls = "" if core.profile_complete(engine.load()["profile"]) else " on"
    return HTML.read_text(encoding="utf-8").replace("__GATE__", cls)


@api.get("/ui.js")
def ui_script():
    return FileResponse(HTML.with_name("ui.js"), media_type="application/javascript")


@api.get("/api/state")
def state():
    return snapshot()


@api.post("/api/chat")
def chat(body: ChatIn):
    # One state change per request. If validation or an upstream call fails, discard the copy.
    with engine.state_lock:
        st = engine.load()
        if body.id and not any(it["id"] == body.id for it in st["day"]["items"]):
            raise HTTPException(404, "今天找不到这条记录，请刷新后重试。")
        try:
            reply = workflow.dispatch(st, **body.model_dump(exclude_none=True))
        except engine.ModelError as exc:
            raise HTTPException(502, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        engine.save(st)
        return {"reply": reply, "state": snapshot(st)}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(api, host="127.0.0.1", port=int(os.environ.get("FITLOOP_PORT", "8791")),
                log_level="warning")
