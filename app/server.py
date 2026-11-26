"""访谈字幕说话人标注工具 —— Flask 服务端。

接口：
- GET  /                              网页
- GET  /sample.json                   样例访谈（可在网页一键载入）
- POST /api/sessions                  上传片段 JSON，建会话并给出首轮建议
- GET  /api/sessions/<sid>            查看当前标注与建议
- POST /api/sessions/<sid>/labels     确认/改签：{"segment_id", "name"}
- DELETE /api/sessions/<sid>/labels/<seg_id>  撤销某段的已确认标注

每次人工改动后整体重算建议，人工标注与建议一并返回；
确认冲突或求解失败时不改动任何状态，原标注和建议保留。
"""

import os
import threading
import uuid

from flask import Flask, jsonify, render_template, request, send_file

from . import solver

MAX_PEOPLE = 6
MAX_SEGMENTS = 300
MAX_OVERLAP = 3
MAX_NAME_LEN = 32
MAX_TEXT_LEN = 1000
MAX_DIM = 4096

app = Flask(__name__)

_LOCK = threading.Lock()
_SESSIONS = {}  # sid -> {"segments": [...], "confirmed": {...}, "suggestions": {...}, "total_score": float}

_SAMPLE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "sample",
    "sample.json",
)


# ---------------- 校验 ----------------


class PayloadError(ValueError):
    pass


def _is_num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def parse_payload(payload):
    """校验并规范化上传 JSON，返回 (segments, confirmed)。不合法抛 PayloadError。"""
    if not isinstance(payload, dict) or not isinstance(payload.get("segments"), list):
        raise PayloadError("JSON 需为对象且包含 segments 数组")
    raw = payload["segments"]
    if not 1 <= len(raw) <= MAX_SEGMENTS:
        raise PayloadError(f"片段数量需在 1–{MAX_SEGMENTS} 之间（当前 {len(raw)}）")

    segments = []
    seen_ids = set()
    dim = None
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise PayloadError(f"第 {i + 1} 段不是对象")
        start, end = item.get("start"), item.get("end")
        if not (_is_num(start) and _is_num(end)) or not (0 <= start < end):
            raise PayloadError(f"第 {i + 1} 段起止时间非法（需 0 <= start < end）")
        vec = item.get("vector")
        if (
            not isinstance(vec, list)
            or not 1 <= len(vec) <= MAX_DIM
            or not all(_is_num(x) for x in vec)
        ):
            raise PayloadError(f"第 {i + 1} 段声纹向量非法（需为 1–{MAX_DIM} 维数值数组）")
        if dim is None:
            dim = len(vec)
        elif len(vec) != dim:
            raise PayloadError(f"第 {i + 1} 段声纹维度 {len(vec)} 与首段 {dim} 不一致")

        sid = item.get("id")
        if sid is None:
            sid = f"seg-{i:03d}"
        sid = str(sid)
        if not sid or len(sid) > 64:
            raise PayloadError(f"第 {i + 1} 段 id 非法")
        if sid in seen_ids:
            raise PayloadError(f"片段 id 重复：{sid}")
        seen_ids.add(sid)

        name = item.get("name")
        if name is not None:
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_NAME_LEN:
                raise PayloadError(f"第 {i + 1} 段姓名非法（1–{MAX_NAME_LEN} 字符）")
            name = name.strip()
        text = item.get("text", "")
        if not isinstance(text, str) or len(text) > MAX_TEXT_LEN:
            raise PayloadError(f"第 {i + 1} 段文本非法（<= {MAX_TEXT_LEN} 字符）")

        segments.append(
            {
                "id": sid,
                "start": float(start),
                "end": float(end),
                "vector": [float(x) for x in vec],
                "name": name,
                "text": text,
            }
        )

    # 并发上限：任一时刻最多 MAX_OVERLAP 段同时发声（端点相接不算同时）
    events = []
    for s in segments:
        events.append((s["start"], 1))
        events.append((s["end"], -1))
    events.sort(key=lambda x: (x[0], x[1]))  # 同一时刻先处理后结束
    cur = peak = 0
    for _, d in events:
        cur += d
        peak = max(peak, cur)
    if peak > MAX_OVERLAP:
        raise PayloadError(f"同一时刻最多允许 {MAX_OVERLAP} 段同时发声（检测到 {peak}）")

    confirmed = {s["id"]: s["name"] for s in segments if s["name"]}
    err = check_confirmed(segments, confirmed)
    if err:
        raise PayloadError(err)
    return segments, confirmed


def check_confirmed(segments, confirmed):
    """校验已确认标注自身一致：人数上限、同人片段互不重叠。返回错误信息或 None。"""
    names = set(confirmed.values())
    if len(names) > MAX_PEOPLE:
        return f"说话人数量超过上限 {MAX_PEOPLE}（当前 {len(names)}）"
    by_id = {s["id"]: s for s in segments}
    by_name = {}
    for sid, name in confirmed.items():
        seg = by_id.get(sid)
        if seg is None:
            return f"标注引用了不存在的片段：{sid}"
        by_name.setdefault(name, []).append(seg)
    for name, lst in by_name.items():
        lst.sort(key=lambda s: (s["start"], s["end"]))
        for a, b in zip(lst, lst[1:]):
            if a["end"] > b["start"]:
                return (
                    f"确认冲突：「{name}」的已确认片段 "
                    f"[{a['start']},{a['end']}) 与 [{b['start']},{b['end']}) 重叠"
                )
    return None


# ---------------- 会话状态 ----------------


def _recompute(state):
    """重算建议并写回 state。求解失败抛 SolverError，state 不被改动。"""
    suggestions, total = solver.solve(state["segments"], state["confirmed"])
    state["suggestions"] = suggestions
    state["total_score"] = total


def _public_state(sid, state):
    counts = {}
    for name in state["confirmed"].values():
        counts[name] = counts.get(name, 0) + 1
    segs = []
    for s in sorted(state["segments"], key=lambda x: (x["start"], x["end"], x["id"])):
        segs.append(
            {
                "id": s["id"],
                "start": s["start"],
                "end": s["end"],
                "text": s["text"],
                "confirmed": state["confirmed"].get(s["id"]),
                "suggestion": state["suggestions"].get(s["id"]),
            }
        )
    return {
        "session_id": sid,
        "segments": segs,
        "people": [
            {"name": n, "confirmed": counts[n]} for n in sorted(counts)
        ],
        "total_score": round(state["total_score"], 4),
        "limits": {
            "people": MAX_PEOPLE,
            "segments": MAX_SEGMENTS,
            "overlap": MAX_OVERLAP,
            "threshold": solver.THRESHOLD,
        },
    }


def _get_session(sid):
    state = _SESSIONS.get(sid)
    if state is None:
        return None, (jsonify({"error": "会话不存在，请重新上传"}), 404)
    return state, None


# ---------------- 路由 ----------------


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/sample.json")
def sample_json():
    if not os.path.exists(_SAMPLE_PATH):
        return jsonify({"error": "样例文件缺失"}), 404
    return send_file(_SAMPLE_PATH, mimetype="application/json")


@app.post("/api/sessions")
def create_session():
    payload = request.get_json(silent=True)
    if payload is None:
        return jsonify({"error": "请求体需为 JSON"}), 400
    try:
        segments, confirmed = parse_payload(payload)
    except PayloadError as exc:
        return jsonify({"error": str(exc)}), 400
    state = {
        "segments": segments,
        "confirmed": confirmed,
        "suggestions": {},
        "total_score": 0.0,
    }
    try:
        _recompute(state)
    except solver.SolverError as exc:
        return jsonify({"error": f"求解失败：{exc}"}), 500
    sid = uuid.uuid4().hex[:12]
    with _LOCK:
        _SESSIONS[sid] = state
    return jsonify(_public_state(sid, state))


@app.get("/api/sessions/<sid>")
def get_session(sid):
    with _LOCK:
        state, err = _get_session(sid)
        if err:
            return err
        return jsonify(_public_state(sid, state))


@app.get("/api/sessions/<sid>/export")
def export_session(sid):
    """导出当前标注结果：每段含已确认姓名与当前建议。"""
    with _LOCK:
        state, err = _get_session(sid)
        if err:
            return err
        out = {
            "segments": [
                {
                    "id": s["id"],
                    "start": s["start"],
                    "end": s["end"],
                    "text": s["text"],
                    "name": state["confirmed"].get(s["id"]),
                    "suggestion": state["suggestions"].get(s["id"]),
                }
                for s in sorted(
                    state["segments"], key=lambda x: (x["start"], x["end"], x["id"])
                )
            ],
            "total_score": round(state["total_score"], 4),
        }
        resp = jsonify(out)
        resp.headers["Content-Disposition"] = "attachment; filename=labeled.json"
        return resp


@app.post("/api/sessions/<sid>/labels")
def set_label(sid):
    """确认新标注或改签已有标注。冲突或求解失败时保留原标注和建议。"""
    data = request.get_json(silent=True) or {}
    seg_id = data.get("segment_id")
    name = data.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_NAME_LEN:
        return jsonify({"error": f"姓名需为 1–{MAX_NAME_LEN} 字符"}), 400
    name = name.strip()
    with _LOCK:
        state, err = _get_session(sid)
        if err:
            return err
        if not any(s["id"] == seg_id for s in state["segments"]):
            return jsonify({"error": f"片段不存在：{seg_id}"}), 404

        new_confirmed = dict(state["confirmed"])
        new_confirmed[seg_id] = name
        conflict = check_confirmed(state["segments"], new_confirmed)
        if conflict:
            # 确认冲突：保留原标注和建议
            return jsonify({"error": conflict}), 409
        try:
            suggestions, total = solver.solve(state["segments"], new_confirmed)
        except solver.SolverError as exc:
            # 求解失败：保留原标注和建议
            return jsonify({"error": f"求解失败，已保留原标注和建议：{exc}"}), 500
        state["confirmed"] = new_confirmed
        state["suggestions"] = suggestions
        state["total_score"] = total
        return jsonify(_public_state(sid, state))


@app.delete("/api/sessions/<sid>/labels/<seg_id>")
def unset_label(sid, seg_id):
    """撤销某段的已确认标注，并重算建议。"""
    with _LOCK:
        state, err = _get_session(sid)
        if err:
            return err
        if seg_id not in state["confirmed"]:
            return jsonify({"error": "该片段没有已确认标注"}), 404
        new_confirmed = dict(state["confirmed"])
        del new_confirmed[seg_id]
        try:
            suggestions, total = solver.solve(state["segments"], new_confirmed)
        except solver.SolverError as exc:
            return jsonify({"error": f"求解失败，已保留原标注和建议：{exc}"}), 500
        state["confirmed"] = new_confirmed
        state["suggestions"] = suggestions
        state["total_score"] = total
        return jsonify(_public_state(sid, state))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, threaded=True)
