"""接口自测：上传校验、确认/改签/撤销、冲突与求解失败时保留原状态。"""

import copy

import pytest

from app import server, solver


@pytest.fixture()
def client():
    server.app.config["TESTING"] = True
    server._SESSIONS.clear()
    with server.app.test_client() as c:
        yield c
    server._SESSIONS.clear()


def seg(sid, start, end, vec, name=None, text=""):
    d = {"id": sid, "start": start, "end": end, "vector": vec, "text": text}
    if name:
        d["name"] = name
    return d


def base_payload():
    """2 人 5 段：s2/s3 重叠（分属两人），s4 声纹弱（留空演示）。"""
    return {
        "segments": [
            seg("s0", 0, 2, [1, 0, 0, 0], name="甲"),
            seg("s1", 3, 5, [0, 1, 0, 0], name="乙"),
            seg("s2", 6, 8, [0.98, 0.02, 0, 0]),
            seg("s3", 6.5, 8.5, [0.02, 0.98, 0, 0]),
            seg("s4", 9, 11, [0.5, 0.5, 0.5, 0.5]),
        ]
    }


def upload(client, payload=None):
    resp = client.post("/api/sessions", json=payload or base_payload())
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


def labels_of(st):
    return {s["id"]: s["confirmed"] for s in st["segments"] if s["confirmed"]}


def suggestions_of(st):
    return {s["id"]: s["suggestion"] for s in st["segments"] if s["suggestion"]}


# ---------- 上传校验 ----------


def test_upload_ok_and_initial_suggestions(client):
    st = upload(client)
    assert st["session_id"]
    sug = suggestions_of(st)
    assert sug["s2"]["name"] == "甲" and sug["s2"]["score"] > 0
    assert sug["s3"]["name"] == "乙"
    assert "s4" not in sug  # 余弦 0.5 < 0.65，留空
    assert labels_of(st) == {"s0": "甲", "s1": "乙"}
    assert {p["name"] for p in st["people"]} == {"甲", "乙"}


def test_upload_rejects_too_many_segments(client):
    payload = {"segments": [seg(f"s{i}", i * 2, i * 2 + 1, [1, 0]) for i in range(301)]}
    resp = client.post("/api/sessions", json=payload)
    assert resp.status_code == 400
    assert "300" in resp.get_json()["error"]


def test_upload_rejects_four_way_overlap(client):
    payload = {"segments": [seg(f"s{i}", 0, 10, [1, 0]) for i in range(4)]}
    resp = client.post("/api/sessions", json=payload)
    assert resp.status_code == 400
    assert "3" in resp.get_json()["error"]


def test_upload_rejects_dim_mismatch(client):
    payload = {"segments": [seg("a", 0, 1, [1, 0]), seg("b", 2, 3, [1, 0, 0])]}
    resp = client.post("/api/sessions", json=payload)
    assert resp.status_code == 400
    assert "维度" in resp.get_json()["error"]


def test_upload_rejects_seven_people(client):
    payload = {
        "segments": [
            seg(f"s{i}", i * 2, i * 2 + 1, [1, 0], name=f"人{i}") for i in range(7)
        ]
    }
    resp = client.post("/api/sessions", json=payload)
    assert resp.status_code == 400
    assert "6" in resp.get_json()["error"]


def test_upload_rejects_confirmed_overlap_same_name(client):
    payload = {
        "segments": [
            seg("a", 0, 5, [1, 0], name="甲"),
            seg("b", 3, 8, [1, 0], name="甲"),
        ]
    }
    resp = client.post("/api/sessions", json=payload)
    assert resp.status_code == 400
    assert "重叠" in resp.get_json()["error"]


def test_upload_allows_touching_segments_same_name(client):
    # 端点相接不算重叠
    payload = {
        "segments": [
            seg("a", 0, 5, [1, 0], name="甲"),
            seg("b", 5, 8, [1, 0], name="甲"),
        ]
    }
    resp = client.post("/api/sessions", json=payload)
    assert resp.status_code == 200


# ---------- 确认 / 改签 / 撤销 ----------


def test_confirm_suggestion(client):
    st = upload(client)
    sid = st["session_id"]
    resp = client.post(
        f"/api/sessions/{sid}/labels", json={"segment_id": "s2", "name": "甲"}
    )
    assert resp.status_code == 200
    st = resp.get_json()
    assert labels_of(st)["s2"] == "甲"
    # 确认后该段不再是建议；人工标注与重算建议一起生效
    sug = suggestions_of(st)
    assert "s2" not in sug
    assert sug["s3"]["name"] == "乙"


def test_manual_label_new_name_and_relabel(client):
    st = upload(client)
    sid = st["session_id"]
    # 新姓名（第三人）
    resp = client.post(
        f"/api/sessions/{sid}/labels", json={"segment_id": "s4", "name": "丙"}
    )
    assert resp.status_code == 200
    assert labels_of(resp.get_json())["s4"] == "丙"
    assert {p["name"] for p in resp.get_json()["people"]} == {"甲", "乙", "丙"}
    # 改签：s4 由丙改为乙
    resp = client.post(
        f"/api/sessions/{sid}/labels", json={"segment_id": "s4", "name": "乙"}
    )
    assert resp.status_code == 200
    st = resp.get_json()
    assert labels_of(st)["s4"] == "乙"
    assert {p["name"] for p in st["people"]} == {"甲", "乙"}  # 丙不再出现


def test_relabel_updates_suggestions(client):
    """改签改变参考声纹，建议随之重算。"""
    payload = {
        "segments": [
            seg("a", 0, 2, [1, 0], name="甲"),
            seg("b", 3, 5, [0, 1], name="乙"),
            seg("c", 6, 8, [0.9, 0.1]),  # 近甲
            seg("d", 9, 11, [0.1, 0.9]),  # 近乙
        ]
    }
    st = upload(client, payload)
    sid = st["session_id"]
    assert suggestions_of(st)["c"]["name"] == "甲"
    # 把 c 改签到乙：乙的参考变为 ([0,1]+[0.9,0.1])/2，d 仍应建议乙
    resp = client.post(
        f"/api/sessions/{sid}/labels", json={"segment_id": "c", "name": "乙"}
    )
    assert resp.status_code == 200
    st = resp.get_json()
    assert labels_of(st)["c"] == "乙"
    assert "c" not in suggestions_of(st)
    assert suggestions_of(st)["d"]["name"] == "乙"


def test_conflicting_label_rejected_and_state_kept(client):
    st = upload(client)
    sid = st["session_id"]
    before = client.get(f"/api/sessions/{sid}").get_json()
    # s3 [6.5,8.5) 与 s2 [6,8) 重叠；先把 s2 确认为甲，再把 s3 也标为甲 → 冲突
    resp = client.post(
        f"/api/sessions/{sid}/labels", json={"segment_id": "s2", "name": "甲"}
    )
    assert resp.status_code == 200
    resp = client.post(
        f"/api/sessions/{sid}/labels", json={"segment_id": "s3", "name": "甲"}
    )
    assert resp.status_code == 409
    assert "重叠" in resp.get_json()["error"]
    # 状态保持：s3 仍未确认，建议与确认前一致
    after = client.get(f"/api/sessions/{sid}").get_json()
    assert labels_of(after) == {"s0": "甲", "s1": "乙", "s2": "甲"}
    assert suggestions_of(after) == suggestions_of(
        client.get(f"/api/sessions/{sid}").get_json()
    )
    assert after["segments"] == client.get(f"/api/sessions/{sid}").get_json()["segments"]
    assert before["session_id"] == after["session_id"]


def test_seventh_person_rejected(client):
    payload = {
        "segments": [
            seg(f"s{i}", i * 3, i * 3 + 2, [1, 0], name=f"人{i}") for i in range(6)
        ]
        + [seg("x", 20, 21, [1, 0])]
    }
    st = upload(client, payload)
    sid = st["session_id"]
    resp = client.post(
        f"/api/sessions/{sid}/labels", json={"segment_id": "x", "name": "第七人"}
    )
    assert resp.status_code == 409
    assert "6" in resp.get_json()["error"]
    assert "x" not in labels_of(client.get(f"/api/sessions/{sid}").get_json())


def test_unset_label(client):
    st = upload(client)
    sid = st["session_id"]
    resp = client.delete(f"/api/sessions/{sid}/labels/s1")
    assert resp.status_code == 200
    st = resp.get_json()
    assert "s1" not in labels_of(st)
    # 撤销乙的唯一确认段后，乙没有参考声纹，s3 的建议消失
    assert "s3" not in suggestions_of(st)
    # 撤销不存在的标注
    resp = client.delete(f"/api/sessions/{sid}/labels/s1")
    assert resp.status_code == 404


def test_solver_failure_keeps_state(client, monkeypatch):
    st = upload(client)
    sid = st["session_id"]
    before = client.get(f"/api/sessions/{sid}").get_json()

    def boom(*_a, **_k):
        raise solver.SolverError("模拟求解失败")

    monkeypatch.setattr(solver, "solve", boom)
    resp = client.post(
        f"/api/sessions/{sid}/labels", json={"segment_id": "s2", "name": "甲"}
    )
    assert resp.status_code == 500
    assert "求解失败" in resp.get_json()["error"]
    after = client.get(f"/api/sessions/{sid}").get_json()
    assert after["segments"] == before["segments"]
    assert after["total_score"] == before["total_score"]


def test_sample_json_served_and_solvable(client):
    resp = client.get("/sample.json")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert 1 <= len(payload["segments"]) <= 300
    st = upload(client, payload)
    assert len(st["segments"]) == len(payload["segments"])
    # 样例应产生建议且建议不落在已确认段上
    sug = suggestions_of(st)
    assert len(sug) > 0
    assert not (set(sug) & set(labels_of(st)))


def test_export(client):
    st = upload(client)
    sid = st["session_id"]
    client.post(f"/api/sessions/{sid}/labels", json={"segment_id": "s2", "name": "甲"})
    resp = client.get(f"/api/sessions/{sid}/export")
    assert resp.status_code == 200
    assert "attachment" in resp.headers.get("Content-Disposition", "")
    out = resp.get_json()
    by_id = {s["id"]: s for s in out["segments"]}
    assert by_id["s2"]["name"] == "甲"  # 已确认
    assert by_id["s0"]["name"] == "甲"
    assert by_id["s3"]["suggestion"]["name"] == "乙"  # 建议随导出
    assert by_id["s4"]["name"] is None and by_id["s4"]["suggestion"] is None  # 留空
