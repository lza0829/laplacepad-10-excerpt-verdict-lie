# -*- coding: utf-8 -*-
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .catalog import CASES, DRILLS
from .workspace import PadWorkspace, build_gates

ROOT = Path(
    os.environ.get("稳网目录")
    or os.environ.get("LAPLACEPAD_ROOT")
    or str(Path(__file__).resolve().parents[2])
)
SOLVE_MS_LIMIT = float(os.environ.get("求解耗时上限毫秒") or 20000)
ASAN_MS_LIMIT = float(os.environ.get("净安耗时上限毫秒") or 45000)

app = FastAPI(title="稳网")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

ws = PadWorkspace(ROOT)


class CaseBody(BaseModel):
    编号: str = Field(min_length=1)


class DrillBody(BaseModel):
    编号: str = Field(min_length=1)


def _round_payload(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """本轮裁决 + 摘录 + 班次：同一快照取齐，页面与接口不会各说各话。"""
    snap = ws.snapshot(SOLVE_MS_LIMIT, ASAN_MS_LIMIT)
    payload: dict[str, Any] = {
        "门闩": snap["门闩"],
        "文本": snap["文本"],
        "轮号": snap["轮号"],
        "本轮工况": snap["本轮工况"],
        "班次": snap["班次"],
    }
    if extra:
        payload.update(extra)
    return payload


@app.on_event("startup")
def _startup() -> None:
    ws.ensure_builds()


@app.get("/api/health")
def health():
    return {"状态": "正常", "服务": "稳网"}


@app.get("/api/status")
def status():
    tools = ws.tool_status()
    return {
        "求解次数": ws.stats.solve_count,
        "净安次数": ws.stats.asan_count,
        "习阵次数": ws.stats.drill_count,
        "进程异常": ws.stats.process_faults,
        "工况数": len(CASES),
        "轮号": ws.stats.round_id,
        "本轮工况": ws.active_case,
        "编译器就绪": tools["编译器"],
        "构建器就绪": tools["构建器"],
        "普通二进制就绪": tools["普通二进制"],
        "净化二进制就绪": tools["净化二进制"],
        "说明": "稳网实验台运行中。顶栏切面，左卷宗选工况，右格床看场，底条看裁决与摘录。",
    }


@app.get("/api/catalog")
def catalog():
    return {"工况": CASES, "习阵": DRILLS}


@app.post("/api/open")
def open_round(body: CaseBody):
    """切况冷开：清掉邻况结果，摘录不得拿旧轮冒充。"""
    ids = {c["编号"] for c in CASES}
    if body.编号 not in ids:
        raise HTTPException(400, "未知工况")
    round_id = ws.open_round(body.编号)
    return _round_payload({"轮号": round_id, "本轮工况": body.编号})


@app.post("/api/solve")
def solve(body: CaseBody):
    ids = {c["编号"] for c in CASES}
    if body.编号 not in ids:
        raise HTTPException(400, "未知工况")
    r = ws.solve(body.编号, SOLVE_MS_LIMIT)
    return _round_payload({"结果": r})


@app.post("/api/asan")
def asan(body: CaseBody):
    ids = {c["编号"] for c in CASES}
    if body.编号 not in ids:
        raise HTTPException(400, "未知工况")
    r = ws.asan_run(body.编号, ASAN_MS_LIMIT)
    return _round_payload({"结果": r})


@app.post("/api/drill")
def drill(body: DrillBody):
    item = next((d for d in DRILLS if d["编号"] == body.编号), None)
    if not item:
        raise HTTPException(400, "未知习阵")
    case_id = item["工况"]
    # 习阵只做旁核：跑与计数，不绑定本轮，不得把摘录抬绿
    solve_r = ws.probe(False, case_id, SOLVE_MS_LIMIT)
    asan_r = None
    if item.get("要净安"):
        asan_r = ws.probe(True, case_id, ASAN_MS_LIMIT)
    ws.count_drill()

    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool) -> None:
        checks.append({"项": name, "通过": bool(ok)})

    solve_total = bool(solve_r.get("总通过"))
    asan_clean = (asan_r or {}).get("安检净")
    expect_total = bool(item.get("期望总通过"))
    wants_asan = bool(item.get("要净安"))
    expect_red = (not expect_total) or bool(item.get("期望余量红"))

    # 总取向：净安演练要把松弛与净安合起来读，不许出现“没跑也算过”
    if wants_asan:
        add("总通过取向", solve_total == expect_total and asan_clean is not None)
    else:
        add("总通过取向", solve_total == expect_total)

    if item.get("期望余量红"):
        add("余量应红", not bool(solve_r.get("余量通过")))

    if item.get("期望净安净") is True:
        add("净安应净", asan_clean is True)
    if item.get("期望净安净") is False:
        add("净安应红", asan_clean is False)

    if wants_asan:
        add("净安已跑", asan_r is not None)
        add(
            "习阵总取向",
            solve_total == expect_total and bool(asan_clean) == bool(item.get("期望净安净")),
        )
    elif not expect_red:
        # 绿态习阵：四门逐项都要真过，不许只看总取向
        add("余量", bool(solve_r.get("余量通过")))
        add("最大对照", bool(solve_r.get("最大对照通过")))
        add("二范对照", bool(solve_r.get("二范对照通过")))
    else:
        # 红态习阵：只核该红的确实红，别拿绿门去反判
        add("习阵总取向", solve_total == expect_total)

    drill_gates = build_gates(
        ws.stats,
        solve_r,
        asan_r,
        SOLVE_MS_LIMIT,
        ASAN_MS_LIMIT,
        case_id,
        ws.stats.round_id,
    )

    return _round_payload(
        {
            "习阵": item,
            "习阵通过": all(c["通过"] for c in checks),
            "核对": checks,
            "结果": solve_r,
            "净安": asan_r,
            "习阵门闩": drill_gates,
        }
    )

@app.get("/api/last")
def last():
    snap = ws.snapshot(SOLVE_MS_LIMIT, ASAN_MS_LIMIT)
    return {
        "最近求解": snap["最近求解"],
        "最近净安": snap["最近净安"],
        "门闩": snap["门闩"],
        "轮号": snap["轮号"],
        "本轮工况": snap["本轮工况"],
        "班次": snap["班次"],
    }


def _export_payload(snap: dict[str, Any]) -> dict[str, Any]:
    return {
        "文本": snap["文本"],
        "门闩": snap["门闩"],
        "轮号": snap["轮号"],
        "本轮工况": snap["本轮工况"],
        "班次": snap["班次"],
    }


@app.get("/api/export")
def export():
    # 读的是本轮现算，切况后绝不会把邻况旧摘录端出来
    return _export_payload(ws.snapshot(SOLVE_MS_LIMIT, ASAN_MS_LIMIT))


@app.post("/api/export")
def write_export():
    # 写出：落盘一份与本轮裁决同源的摘录
    return _export_payload(ws.write_excerpt(SOLVE_MS_LIMIT, ASAN_MS_LIMIT))
