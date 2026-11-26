#!/usr/bin/env python3
"""生成样例访谈 sample/sample.json（确定性，固定随机种子）。

3 位说话人、16 维声纹、48 段：以轮流独白为主，穿插双人插话与两处三人同时发声；
约 9 段预置已确认姓名；少数片段加大噪声使其得分低于 0.65，演示"建议留空"。
"""

import json
import math
import os
import random

rng = random.Random(20261126)
DIM = 16
SPEAKERS = ["林主持", "苏教授", "陈工"]

TEXTS = [
    "欢迎来到本期访谈，我们先从最近的项目聊起。",
    "这个方向我们其实已经跟进了很多年。",
    "我补充一个工程落地时遇到的实际问题。",
    "对，这里的关键在于数据质量而不是模型规模。",
    "观众朋友可能最关心的是成本问题。",
    "从理论上讲，这条路线是可行的。",
    "但实测的时候你会发现延迟才是瓶颈。",
    "我同意一半，另一半要看场景。",
    "我们当时做了三组对照实验。",
    "这个结果其实超出了我们的预期。",
    "能不能展开讲讲背后的原因？",
    "好，我尽量用通俗的方式解释。",
    "这里我插一句，标准还没定下来。",
    "所以短期内不要期待完全统一。",
    "那下一步的计划是什么？",
    "先把试点跑通，再谈推广。",
]


def rand_unit():
    v = [rng.gauss(0, 1) for _ in range(DIM)]
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


BASES = {name: rand_unit() for name in SPEAKERS}


def voice(name, noise=0.20):
    b = BASES[name]
    v = [x + noise * rng.gauss(0, 1) for x in b]
    n = math.sqrt(sum(x * x for x in v))
    return [round(x / n, 6) for x in v]


def build_plan():
    """生成 (speaker, start, end) 列表，保证任一时刻 <= 3 段同时发声。"""
    plan = []
    t = 0.5
    turn = 0
    while len(plan) < 44:
        spk = SPEAKERS[turn % 3]
        for _ in range(rng.randint(2, 4)):
            if len(plan) >= 44:
                break
            dur = rng.uniform(2.0, 4.5)
            plan.append([spk, t, t + dur])
            # 15% 概率另一人插话（与当前段后半重叠）
            if rng.random() < 0.15 and len(plan) < 48:
                other = SPEAKERS[(turn + rng.randint(1, 2)) % 3]
                ostart = t + dur * rng.uniform(0.4, 0.7)
                odur = rng.uniform(1.2, 2.0)
                plan.append([other, ostart, ostart + odur])
                # 其中一次再叠第三人，形成三人同时发声
                if rng.random() < 0.25 and len(plan) < 48:
                    third = SPEAKERS[(turn + rng.randint(1, 2)) % 3]
                    tstart = ostart + odur * 0.4
                    plan.append([third, tstart, tstart + rng.uniform(0.8, 1.2)])
            t += dur + rng.uniform(0.2, 0.8)
        turn += rng.randint(1, 2)
    # 校验并发 <= 3
    events = []
    for _, s, e in plan:
        events.append((s, 1))
        events.append((e, -1))
    events.sort(key=lambda x: (x[0], x[1]))
    cur = peak = 0
    for _, d in events:
        cur += d
        peak = max(peak, cur)
    assert peak <= 3, f"并发超限: {peak}"
    plan.sort(key=lambda x: (x[1], x[2]))
    return plan, peak


def main():
    plan, peak = build_plan()
    # 预置确认：每位说话人时间最早的 3 段
    confirmed_ids = set()
    for name in SPEAKERS:
        idxs = [i for i, p in enumerate(plan) if p[0] == name][:3]
        confirmed_ids.update(idxs)
    # 4 段加大噪声（本家得分也会低于阈值，演示留空）
    noisy_ids = set(rng.sample(range(len(plan)), 4)) - confirmed_ids

    segments = []
    for i, (spk, s, e) in enumerate(plan):
        seg = {
            "id": f"seg-{i:03d}",
            "start": round(s, 2),
            "end": round(e, 2),
            "vector": voice(spk, noise=0.38 if i in noisy_ids else 0.20),
            "text": TEXTS[i % len(TEXTS)],
        }
        if i in confirmed_ids:
            seg["name"] = spk
        segments.append(seg)

    out = {"segments": segments}
    path = os.path.join(os.path.dirname(__file__), "..", "sample", "sample.json")
    path = os.path.abspath(path)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"已生成 {path}")
    print(
        f"段数 {len(segments)}｜预置确认 {len(confirmed_ids)}｜"
        f"加噪段 {len(noisy_ids)}｜并发峰值 {peak}"
    )


if __name__ == "__main__":
    main()
