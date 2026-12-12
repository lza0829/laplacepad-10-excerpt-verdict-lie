# -*- coding: utf-8 -*-
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Stats:
    solve_count: int = 0
    asan_count: int = 0
    drill_count: int = 0
    process_faults: int = 0
    last_solve_ms: float = 0.0
    last_asan_ms: float = 0.0
    round_id: int = 0


def _yes(flag: Any) -> str:
    return "是" if flag else "否"


def build_gates(
    stats: Stats,
    solve: dict[str, Any] | None,
    asan: dict[str, Any] | None,
    solve_limit_ms: float,
    asan_limit_ms: float,
    case_id: str | None = None,
    round_id: int | None = None,
) -> dict[str, Any]:
    """裁决的唯一来源：本轮求解 + 本轮净安。

    摘录、习阵核对、页面裁决都从这里取，避免各处各算一套。
    未跑（None）一律按“不通过”计，少一项不算做完。
    """
    s = solve or {}
    a = asan
    solve_ran = bool(s)
    asan_ran = a is not None

    # 本轮进程异常：只看本轮这一对结果，不被别轮的历史故障带红
    faults = int(bool(s.get("进程异常"))) + int(bool((a or {}).get("进程异常")))
    solve_ms = float(s.get("耗时毫秒") or 0.0) if solve_ran else 0.0
    asan_ms = float((a or {}).get("耗时毫秒") or 0.0) if asan_ran else 0.0
    asan_clean = (a or {}).get("安检净") if asan_ran else None

    gates: dict[str, Any] = {
        "进程异常": {
            "通过": faults == 0,
            "实际": faults,
            "上限": 0,
            "说明": "松弛/净安不得异常退出",
        },
        "余量": {
            "通过": solve_ran and bool(s.get("余量通过")),
            "实际": s.get("余量") if solve_ran else None,
            "说明": "余量须落在门内",
        },
        "最大对照": {
            "通过": solve_ran and bool(s.get("最大对照通过")),
            "实际": s.get("最大对照误差") if solve_ran else None,
            "说明": "与参考场最大误差须落在门内",
        },
        "二范对照": {
            "通过": solve_ran and bool(s.get("二范对照通过")),
            "实际": s.get("二范对照误差") if solve_ran else None,
            "说明": "与参考场二范误差须落在门内",
        },
        "求解耗时": {
            "通过": solve_ran and solve_ms <= solve_limit_ms,
            "实际毫秒": round(solve_ms, 3) if solve_ran else None,
            "上限毫秒": solve_limit_ms,
            "说明": "本轮单次松弛耗时",
        },
        "内存净安": {
            "通过": bool(asan_clean) if asan_clean is not None else False,
            "实际": "净" if asan_clean else ("未跑" if asan_clean is None else "红"),
            "说明": "净化编译下不得非法访问",
        },
        "净安耗时": {
            "通过": asan_ran and asan_ms <= asan_limit_ms,
            "实际毫秒": round(asan_ms, 3) if asan_ran else None,
            "上限毫秒": asan_limit_ms,
            "说明": "本轮单次净安耗时",
        },
    }

    total_ok = all(item["通过"] for item in gates.values())
    return {
        "本轮工况": case_id,
        "轮号": stats.round_id if round_id is None else round_id,
        "总通过": total_ok,
        "裁决": "绿" if total_ok else "红",
        **gates,
    }


def compose_excerpt(
    solve: dict[str, Any] | None,
    asan: dict[str, Any] | None,
    gates: dict[str, Any],
    stats: Stats,
    case_id: str | None,
    round_id: int,
) -> str:
    """网况摘录：逐项写本轮裁决，总通过与裁决同源。"""
    s = solve or {}
    a = asan
    solve_ran = bool(s)
    asan_ran = a is not None

    def num(value: Any) -> Any:
        return value if solve_ran else "未跑"

    lines = [
        "稳网·网况摘录",
        f"轮号={round_id}",
        f"本轮工况={case_id or ''}",
        f"求解次数={stats.solve_count}",
        f"净安次数={stats.asan_count}",
        f"习阵次数={stats.drill_count}",
        f"进程异常={gates['进程异常']['实际']}",
        f"最近工况={s.get('工况标题') or s.get('工况编号') or case_id or '未跑'}",
        f"松弛方式={s.get('松弛方式') or '未跑'}",
        f"迭代轮次={s.get('迭代轮次') if solve_ran else '未跑'}",
        f"余量={num(s.get('余量'))}",
        f"余量通过={_yes(gates['余量']['通过'])}",
        f"最大对照={num(s.get('最大对照误差'))}",
        f"最大对照通过={_yes(gates['最大对照']['通过'])}",
        f"二范对照={num(s.get('二范对照误差'))}",
        f"二范对照通过={_yes(gates['二范对照']['通过'])}",
        f"求解耗时毫秒={num(gates['求解耗时']['实际毫秒'])}",
        f"求解耗时通过={_yes(gates['求解耗时']['通过'])}",
        f"净安耗时毫秒={gates['净安耗时']['实际毫秒'] if asan_ran else '未跑'}",
        f"净安耗时通过={_yes(gates['净安耗时']['通过'])}",
        f"最近净安={'未跑' if not asan_ran else ('净' if a.get('安检净') else '红')}",
        f"净安通过={_yes(gates['内存净安']['通过'])}",
        f"净安说明={a.get('安检说明') if asan_ran else '本轮未跑净安巡检'}",
        f"总通过={_yes(gates['总通过'])}",
        f"裁决={gates['裁决']}",
        f"摘要={s.get('摘要') or ('本轮未开轮' if not solve_ran else '')}",
    ]
    return "\n".join(lines) + "\n"


@dataclass
class PadWorkspace:
    root: Path
    stats: Stats = field(default_factory=Stats)
    _last_solve: dict[str, Any] | None = None
    _last_asan: dict[str, Any] | None = None
    _active_case: str | None = None
    _bin_normal: Path | None = None
    _bin_asan: Path | None = None
    _lock: threading.RLock = field(default_factory=threading.RLock)

    def __post_init__(self) -> None:
        self.root = Path(self.root)
        self.data = self.root / "data-run"
        self.data.mkdir(parents=True, exist_ok=True)
        self.cpp = self.root / "cpp"
        self.build_n = self.cpp / "build-normal"
        self.build_a = self.cpp / "build-asan"

    # —— 本轮状态：切况即冷开，绝不让邻况旧结果冒充本轮 ——
    @property
    def active_case(self) -> str | None:
        with self._lock:
            return self._active_case

    def open_round(self, case_id: str) -> int:
        with self._lock:
            if self._active_case != case_id:
                self._active_case = case_id
                self._last_solve = None
                self._last_asan = None
                self.stats.round_id += 1
            return self.stats.round_id

    def _src_mtime(self) -> float:
        latest = 0.0
        roots = [
            self.cpp / "CMakeLists.txt",
            self.cpp / "apps",
            self.cpp / "include",
            self.cpp / "src",
        ]
        for root in roots:
            if root.is_file():
                try:
                    latest = max(latest, root.stat().st_mtime)
                except OSError:
                    pass
                continue
            if not root.is_dir():
                continue
            for p in root.rglob("*"):
                if not p.is_file():
                    continue
                if p.suffix.lower() not in {".cpp", ".hpp", ".h", ".txt", ".cmake"}:
                    continue
                try:
                    latest = max(latest, p.stat().st_mtime)
                except OSError:
                    pass
        return latest

    def ensure_builds(self, need_asan: bool | None = None) -> dict[str, bool]:
        """need_asan=None 两者都确保；False 只要普通；True 只要净化。"""
        ok_n = True
        ok_a = True
        if need_asan is not True:
            ok_n = self._cmake_build(self.build_n, asan=False)
            self._bin_normal = self.build_n / "laplacepad_run"
        if need_asan is not False:
            ok_a = self._cmake_build(self.build_a, asan=True)
            self._bin_asan = self.build_a / "laplacepad_run"
        return {"普通编译": ok_n, "净化编译": ok_a}

    def _cmake_build(self, build_dir: Path, asan: bool) -> bool:
        build_dir.mkdir(parents=True, exist_ok=True)
        bin_path = build_dir / "laplacepad_run"
        # 源未变且二进制在：跳过 cmake，避免每次点按钮卡十几秒
        if bin_path.exists():
            try:
                if bin_path.stat().st_mtime >= self._src_mtime():
                    return True
            except OSError:
                pass
        cmake = [
            "cmake",
            "-S",
            str(self.cpp),
            "-B",
            str(build_dir),
            f"-DLAPLACEPAD_ASAN={'ON' if asan else 'OFF'}",
        ]
        r1 = subprocess.run(cmake, capture_output=True, text=True)
        if r1.returncode != 0:
            return False
        r2 = subprocess.run(
            ["cmake", "--build", str(build_dir), "-j"],
            capture_output=True,
            text=True,
        )
        return r2.returncode == 0 and bin_path.exists()

    def tool_status(self) -> dict[str, bool]:
        gpp = subprocess.run(["g++", "--version"], capture_output=True, text=True)
        cmake = subprocess.run(["cmake", "--version"], capture_output=True, text=True)
        self._bin_normal = self.build_n / "laplacepad_run"
        self._bin_asan = self.build_a / "laplacepad_run"
        if not (self._bin_normal.exists() and self._bin_asan.exists()):
            self.ensure_builds()
        return {
            "编译器": gpp.returncode == 0,
            "构建器": cmake.returncode == 0,
            "普通二进制": bool(self._bin_normal and self._bin_normal.exists()),
            "净化二进制": bool(self._bin_asan and self._bin_asan.exists()),
        }

    def _parse_kv(self, text: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for line in text.splitlines():
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
        yes = lambda s: s == "是"
        samples: list[float] = []
        raw = out.get("场抽样", "")
        if raw:
            samples = [float(x) for x in raw.split(",") if x != ""]
        return {
            "工况编号": out.get("工况编号", ""),
            "工况标题": out.get("工况标题", ""),
            "总通过": yes(out.get("总通过", "否")),
            "松弛方式": out.get("松弛方式", ""),
            "横格": int(float(out.get("横格") or 0)),
            "纵格": int(float(out.get("纵格") or 0)),
            "横步": float(out.get("横步") or 0),
            "纵步": float(out.get("纵步") or 0),
            "迭代轮次": int(float(out.get("迭代轮次") or 0)),
            "余量": float(out.get("余量") or 0),
            "余量通过": yes(out.get("余量通过", "否")),
            "最大对照误差": float(out.get("最大对照误差") or 0),
            "最大对照通过": yes(out.get("最大对照通过", "否")),
            "二范对照误差": float(out.get("二范对照误差") or 0),
            "二范对照通过": yes(out.get("二范对照通过", "否")),
            "耗时毫秒": float(out.get("耗时毫秒") or 0),
            "耗时通过": yes(out.get("耗时通过", "否")),
            "净化编译": yes(out.get("净化编译", "否")),
            "越界写": yes(out.get("越界写", "否")),
            "格点数": int(float(out.get("格点数") or 0)),
            "摘要": out.get("摘要", ""),
            "场抽样": samples,
            "场抽样宽": int(float(out.get("场抽样宽") or 0)),
            "场抽样高": int(float(out.get("场抽样高") or 0)),
            "原始退出码": None,
        }

    def _run_bin(self, asan: bool, case_id: str, time_limit_ms: float) -> dict[str, Any]:
        self.ensure_builds(need_asan=asan)
        bin_path = self._bin_asan if asan else self._bin_normal
        assert bin_path is not None
        env = os.environ.copy()
        if asan:
            env["ASAN_OPTIONS"] = "halt_on_error=1:abort_on_error=1:detect_leaks=0"
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                [
                    str(bin_path),
                    "--case",
                    case_id,
                    "--format",
                    "kv",
                    "--time-limit-ms",
                    str(time_limit_ms),
                ],
                capture_output=True,
                text=True,
                env=env,
                timeout=max(5.0, time_limit_ms / 1000.0 + 8.0),
            )
        except subprocess.TimeoutExpired:
            self.stats.process_faults += 1
            return {
                "总通过": False,
                "摘要": "求解超时",
                "耗时毫秒": (time.perf_counter() - t0) * 1000,
                "余量通过": False,
                "最大对照通过": False,
                "二范对照通过": False,
                "耗时通过": False,
                "安检净": False,
                "进程异常": True,
                "场抽样": [],
                "场抽样宽": 0,
                "场抽样高": 0,
            }
        except OSError:
            self.stats.process_faults += 1
            return {
                "总通过": False,
                "摘要": "进程未能启动",
                "耗时毫秒": (time.perf_counter() - t0) * 1000,
                "余量通过": False,
                "最大对照通过": False,
                "二范对照通过": False,
                "耗时通过": False,
                "安检净": False,
                "进程异常": True,
                "场抽样": [],
                "场抽样宽": 0,
                "场抽样高": 0,
            }

        ms = (time.perf_counter() - t0) * 1000
        text = (proc.stdout or "") + "\n" + (proc.stderr or "")
        asan_hit = bool(re.search(r"ERROR: AddressSanitizer|AddressSanitizer:", text))
        # ASan abort often yields returncode 1 / 134 / negative; treat as hit when asan build
        if asan and asan_hit:
            pass
        elif asan and proc.returncode not in (0, 1) and "越界写=是" in (proc.stdout or ""):
            asan_hit = True

        parsed = self._parse_kv(proc.stdout or "")
        parsed["耗时毫秒"] = round(ms, 3)
        parsed["原始退出码"] = proc.returncode
        # 预期内的净安击中不算进程异常；净化编译下的崩溃由净安闸负责
        unexpected = proc.returncode < 0 and not asan and not asan_hit
        parsed["进程异常"] = unexpected
        if unexpected:
            self.stats.process_faults += 1

        if asan:
            clean = (not asan_hit) and ("AddressSanitizer" not in text)
            if "越界写=是" in (proc.stdout or "") and (asan_hit or proc.returncode != 0):
                clean = False
            # ASan abort（134 / -6 等）即使没来得及打印也要判红
            if proc.returncode not in (0, 1):
                clean = False
            # 无 stdout 时仍给出说明
            if not parsed.get("摘要"):
                parsed["摘要"] = "净安进程已返回"
            parsed["安检净"] = bool(clean)
            parsed["安检说明"] = "内存净检未报非法访问" if clean else "内存净检发现异常或进程非正常结束"
            if asan_hit or not clean:
                parsed["总通过"] = False
                if "净安红" not in (parsed.get("摘要") or ""):
                    parsed["摘要"] = (parsed.get("摘要") or "") + "；净安红"
        else:
            parsed["安检净"] = None
            parsed["安检说明"] = "本次为普通编译，未跑净化净安"

        return parsed

    def _run_and_record(
        self,
        asan: bool,
        case_id: str,
        time_limit_ms: float,
        *,
        bind_round: bool,
    ) -> dict[str, Any]:
        if bind_round:
            # 切况先冷开：清掉邻况结果，只留本轮
            self.open_round(case_id)
        r = self._run_bin(asan, case_id, time_limit_ms)
        with self._lock:
            if asan:
                self.stats.asan_count += 1
            else:
                self.stats.solve_count += 1
            if bind_round:
                self._active_case = case_id
                if asan:
                    self.stats.last_asan_ms = float(r.get("耗时毫秒") or 0)
                    self._last_asan = r
                else:
                    self.stats.last_solve_ms = float(r.get("耗时毫秒") or 0)
                    self._last_solve = r
        return r

    def solve(self, case_id: str, time_limit_ms: float) -> dict[str, Any]:
        return self._run_and_record(False, case_id, time_limit_ms, bind_round=True)

    def asan_run(self, case_id: str, time_limit_ms: float) -> dict[str, Any]:
        return self._run_and_record(True, case_id, time_limit_ms, bind_round=True)

    def probe(self, asan: bool, case_id: str, time_limit_ms: float) -> dict[str, Any]:
        """习阵专用：只跑并记次数，不碰本轮摘录/裁决。"""
        return self._run_and_record(asan, case_id, time_limit_ms, bind_round=False)

    def count_drill(self) -> None:
        with self._lock:
            self.stats.drill_count += 1

    def active_gates(self, solve_limit_ms: float, asan_limit_ms: float) -> dict[str, Any]:
        with self._lock:
            s, a = self._last_solve, self._last_asan
            case_id, round_id = self._active_case, self.stats.round_id
            return build_gates(
                self.stats, s, a, solve_limit_ms, asan_limit_ms, case_id, round_id
            )

    def snapshot(self, solve_limit_ms: float, asan_limit_ms: float) -> dict[str, Any]:
        with self._lock:
            s, a = self._last_solve, self._last_asan
            case_id, round_id = self._active_case, self.stats.round_id
            gates = build_gates(
                self.stats, s, a, solve_limit_ms, asan_limit_ms, case_id, round_id
            )
            text = compose_excerpt(s, a, gates, self.stats, case_id, round_id)
            counts = {
                "求解次数": self.stats.solve_count,
                "净安次数": self.stats.asan_count,
                "习阵次数": self.stats.drill_count,
                "轮号": round_id,
            }
        return {
            "本轮工况": case_id,
            "轮号": round_id,
            "最近求解": s,
            "最近净安": a,
            "门闩": gates,
            "文本": text,
            "班次": counts,
        }

    def export_text(self, solve_limit_ms: float, asan_limit_ms: float) -> str:
        return self.snapshot(solve_limit_ms, asan_limit_ms)["文本"]

    def write_excerpt(self, solve_limit_ms: float, asan_limit_ms: float) -> dict[str, Any]:
        """落盘一份摘录，返回与本轮裁决同源的快照（一次锁内取齐）。"""
        with self._lock:
            snap = self.snapshot(solve_limit_ms, asan_limit_ms)
            path = self.data / "网况摘录.txt"
            tmp = path.with_name("网况摘录.txt.tmp")
            tmp.write_text(snap["文本"], encoding="utf-8")
            tmp.replace(path)
        return snap
