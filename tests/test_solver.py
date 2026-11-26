"""求解器自测：阈值、固定确认、同人互不重叠、最优性对拍、留空、性能。"""

import math
import random
import time

import pytest

from app import solver
from app.solver import cosine, solve


def rand_unit(rng, dim):
    v = [rng.gauss(0, 1) for _ in range(dim)]
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


def noisy(rng, base, noise):
    v = [x + noise * rng.gauss(0, 1) for x in base]
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


def overlaps(a, b):
    return a["start"] < b["end"] and b["start"] < a["end"]


def make_segments(rng, n_segs, bases, noise=0.2, span=20.0, confirmed_per=1):
    """随机实例：真实说话人随机，确认每人最早的几段（保证同人不重叠）。"""
    segs = []
    while len(segs) < n_segs:
        s = rng.uniform(0, span)
        e = s + rng.uniform(0.5, 2.0)
        # 并发 <= 3
        if sum(1 for x in segs if x["start"] < e and s < x["end"]) >= 3:
            continue
        spk = rng.randrange(len(bases))
        segs.append(
            {
                "id": f"s{len(segs)}",
                "start": round(s, 3),
                "end": round(e, 3),
                "vector": noisy(rng, bases[spk], noise),
                "spk": spk,
            }
        )
    segs.sort(key=lambda x: x["start"])
    confirmed = {}
    for p in range(len(bases)):
        taken = []
        for seg in segs:
            if len(taken) >= confirmed_per:
                break
            if seg["spk"] == p and all(
                not overlaps(seg, t) for t in taken
            ):
                confirmed[seg["id"]] = f"p{p}"
                taken.append(seg)
    return segs, confirmed


def check_assignment_valid(segs, confirmed, suggestions):
    by_id = {s["id"]: s for s in segs}
    # 建议不落在已确认段上，且得分 > 0
    for sid, sug in suggestions.items():
        assert sid not in confirmed
        assert sug["score"] > 0
    # 同人（建议 ∪ 确认）片段互不重叠
    by_name = {}
    for sid, name in confirmed.items():
        by_name.setdefault(name, []).append(by_id[sid])
    for sid, sug in suggestions.items():
        by_name.setdefault(sug["name"], []).append(by_id[sid])
    for name, lst in by_name.items():
        lst.sort(key=lambda s: s["start"])
        for a, b in zip(lst, lst[1:]):
            assert a["end"] <= b["start"], f"{name} 的片段重叠"


def brute_force_total(segs, confirmed):
    """枚举所有合法建议分配的最优总分（小实例对拍用）。"""
    people, cand = solver.build_candidates(segs, confirmed)
    pool = [s for s in segs if s["id"] in cand]
    best = [0.0]

    def rec(i, used, total):
        if i == len(pool):
            best[0] = max(best[0], total)
            return
        seg = pool[i]
        rec(i + 1, used, total)  # 留空
        for p, w, _cos in cand[seg["id"]]:
            iv = used.setdefault(p, [])
            if all(not (seg["start"] < e and s < seg["end"]) for s, e in iv):
                iv.append((seg["start"], seg["end"]))
                rec(i + 1, used, total + w)
                iv.pop()

    rec(0, {}, 0.0)
    return best[0]


def test_threshold_positive_only():
    # 与参考余弦 <= 0.65 的候选不得出现
    segs = [
        {"id": "a", "start": 0.0, "end": 1.0, "vector": [1.0, 0.0]},
        {"id": "b", "start": 2.0, "end": 3.0, "vector": [0.6, 0.8]},  # cos=0.6 < 0.65
        # cos=0.7 > 0.65 的单位向量
        {"id": "c", "start": 4.0, "end": 5.0, "vector": [0.7, math.sqrt(0.51)]},
    ]
    sug, total = solve(segs, {"a": "甲"})
    assert "b" not in sug
    assert sug["c"]["name"] == "甲"
    assert abs(sug["c"]["score"] - 0.05) < 1e-6
    assert abs(total - 0.05) < 1e-6


def test_confirmed_fixed_and_excluded():
    segs = [
        {"id": "a", "start": 0.0, "end": 1.0, "vector": [1.0, 0.0]},
        {"id": "b", "start": 2.0, "end": 3.0, "vector": [1.0, 0.0]},
    ]
    sug, _ = solve(segs, {"a": "甲", "b": "乙"})
    # 已确认段不出现在建议里，即使其声纹与甲完全一致
    assert "a" not in sug and "b" not in sug


def test_same_name_never_overlaps():
    rng = random.Random(7)
    for _ in range(30):
        bases = [rand_unit(rng, 8) for _ in range(3)]
        segs, confirmed = make_segments(rng, 10, bases, confirmed_per=1)
        sug, _ = solve(segs, confirmed)
        check_assignment_valid(segs, confirmed, sug)


def test_optimality_against_brute_force():
    rng = random.Random(1234)
    for trial in range(40):
        bases = [rand_unit(rng, 8) for _ in range(3)]
        segs, confirmed = make_segments(
            rng, rng.randint(5, 8), bases, noise=rng.uniform(0.1, 0.4)
        )
        sug, total = solve(segs, confirmed)
        check_assignment_valid(segs, confirmed, sug)
        # 用建议重算总分，与返回值一致
        re_sum = sum(s["score"] for s in sug.values())
        assert abs(re_sum - total) < 1e-4
        bf = brute_force_total(segs, confirmed)
        assert abs(total - bf) < 1e-6, f"trial {trial}: dp={total} brute={bf}"


def test_empty_suggestions_allowed():
    # 所有候选得分都不为正 → 全部留空，总分 0
    segs = [
        {"id": "a", "start": 0.0, "end": 1.0, "vector": [1.0, 0.0]},
        {"id": "b", "start": 2.0, "end": 3.0, "vector": [0.0, 1.0]},
    ]
    sug, total = solve(segs, {"a": "甲"})
    assert sug == {} and total == 0.0
    # 没有任何已确认 → 没有参考，全部留空
    sug2, total2 = solve(segs, {})
    assert sug2 == {} and total2 == 0.0


def test_reference_updates_with_new_confirmation():
    # 新确认一段后，该人参考声纹改变，建议随之变化
    segs = [
        {"id": "a", "start": 0.0, "end": 1.0, "vector": [1.0, 0.0]},
        {"id": "b", "start": 2.0, "end": 3.0, "vector": [0.9, 0.1]},
        {"id": "c", "start": 4.0, "end": 5.0, "vector": [0.0, 1.0]},
    ]
    sug1, _ = solve(segs, {"a": "甲"})
    assert "c" not in sug1  # 与甲正交，留空
    sug2, _ = solve(segs, {"a": "甲", "c": "乙"})
    # 确认 c 为乙后，乙有了参考；b 与乙正交仍留空，但 a/b 归属不变
    assert sug2.get("b", {}).get("name") == "甲"
    assert "c" not in sug2  # c 已确认，不再是建议


def test_overlapping_assignment_contention():
    # 三段两两重叠、都强烈像同一个人：只能选得分最高的一段
    segs = [
        {"id": "a", "start": 0.0, "end": 1.0, "vector": [1.0, 0.0]},
        {"id": "x", "start": 2.0, "end": 5.0, "vector": [1.0, 0.0]},   # cos=1.00
        {"id": "y", "start": 3.0, "end": 6.0, "vector": [0.9, 0.1]},   # 与 x、z 重叠
        {"id": "z", "start": 4.0, "end": 7.0, "vector": [0.8, 0.2]},   # 与 x、y 重叠
    ]
    # 归一化候选向量
    for s in segs:
        n = math.sqrt(sum(v * v for v in s["vector"]))
        s["vector"] = [v / n for v in s["vector"]]
    sug, total = solve(segs, {"a": "甲"})
    names = [sid for sid in ("x", "y", "z") if sid in sug]
    # 两两重叠，最多选一段；选得分最高的 x（cos=1）
    assert len(names) <= 1
    assert names == ["x"]


def test_performance_300_segments_adversarial():
    # 对抗实例：300 段、6 人、持续 3 段并发、每段对 6 人全是正分候选
    rng = random.Random(99)
    dim = 16
    base = rand_unit(rng, dim)
    bases = [noisy(rng, base, 0.05) for _ in range(6)]  # 彼此极接近 → 全候选
    segs = []
    t = 0.0
    for i in range(300):
        dur = 2.0
        segs.append(
            {
                "id": f"s{i}",
                "start": round(t, 3),
                "end": round(t + dur, 3),
                "vector": noisy(rng, bases[i % 6], 0.05),
            }
        )
        t += 0.7  # 约 3 段同时活跃
    confirmed = {}
    for p in range(6):
        confirmed[f"s{p}"] = f"p{p}"
        confirmed[f"s{p + 6}"] = f"p{p}"
    t0 = time.time()
    sug, total = solve(segs, confirmed)
    dt = time.time() - t0
    check_assignment_valid(segs, confirmed, sug)
    print(f"\n300 段对抗实例求解耗时 {dt:.2f}s，建议 {len(sug)} 段，总分 {total:.2f}")
    assert dt < 20.0
