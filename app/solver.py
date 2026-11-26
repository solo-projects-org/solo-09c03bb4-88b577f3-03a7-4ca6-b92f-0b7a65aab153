"""说话人建议求解器。

规则（与需求对应）：
- 每位说话人的参考声纹 = 其所有已确认片段声纹向量的均值；
- 片段 i 填姓名 p 的得分 = cos(v_i, ref_p) - 0.65，只采用正分候选；
- 求解时固定已确认姓名；同一姓名只能用于互不重叠的片段（含与已确认片段）；
- 建议可留空；目标是全场建议总分最高。

算法：时间前沿动态规划（精确最优，非启发式）。
任一时刻同时发声的片段 <= 3、说话人 <= 6，因此每个时间前沿上
"活跃片段 -> 说话人" 的单射部分映射最多 7^3 = 343 种；
按事件点（片段起止时刻，<= 600 个）推进并枚举转移，状态数有界，
可快速求出全局最优并回溯方案。
"""

import math

THRESHOLD = 0.65  # 得分 = 余弦相似度 - THRESHOLD，只采用正分


class SolverError(Exception):
    """求解失败时抛出，调用方保留原标注和建议。"""


def cosine(a, b):
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / math.sqrt(na * nb)


def mean_vector(vectors):
    dim = len(vectors[0])
    out = [0.0] * dim
    for v in vectors:
        for i, x in enumerate(v):
            out[i] += x
    n = float(len(vectors))
    return [x / n for x in out]


def reference_vectors(segments, confirmed):
    """各人已确认片段声纹的均值向量。confirmed: {segment_id: name}"""
    refs = {}
    for seg in segments:
        name = confirmed.get(seg["id"])
        if name is None:
            continue
        refs.setdefault(name, []).append(seg["vector"])
    return {name: mean_vector(vecs) for name, vecs in refs.items()}


def _overlaps(a_start, a_end, b_start, b_end):
    # 半开区间 [start, end)：端点相接不算重叠
    return a_start < b_end and b_start < a_end


def build_candidates(segments, confirmed):
    """返回 (people, cand)。

    people: 按名字排序的说话人列表（来自已确认标注）。
    cand:   {segment_id: [(person_idx, weight, cos), ...]}，只含正分且
            不与该人已确认片段重叠的候选。
    """
    people = sorted({n for n in confirmed.values()})
    if not people:
        return people, {}
    refs = reference_vectors(segments, confirmed)
    confirmed_intervals = {n: [] for n in people}
    for seg in segments:
        name = confirmed.get(seg["id"])
        if name is not None:
            confirmed_intervals[name].append((seg["start"], seg["end"]))
    pidx = {n: i for i, n in enumerate(people)}
    cand = {}
    for seg in segments:
        sid = seg["id"]
        if sid in confirmed:
            continue  # 已确认片段固定，不参与建议
        opts = []
        for name in people:
            cos = cosine(seg["vector"], refs[name])
            w = cos - THRESHOLD
            if w <= 0.0:
                continue  # 只采用正分候选
            if any(
                _overlaps(seg["start"], seg["end"], s, e)
                for s, e in confirmed_intervals[name]
            ):
                continue  # 与该人已确认片段重叠，不可用此名
            opts.append((pidx[name], w, cos))
        if opts:
            cand[sid] = opts
    return people, cand


def solve(segments, confirmed):
    """求最优建议。

    返回 (suggestions, total_score)：
    suggestions: {segment_id: {"name": str, "score": float, "cos": float}}
    total_score: 全部建议得分之和（已确认片段不计入）。
    求解失败抛 SolverError。
    """
    try:
        return _solve_impl(segments, confirmed)
    except SolverError:
        raise
    except Exception as exc:  # 兜底：任何异常都按求解失败处理
        raise SolverError(str(exc)) from exc


def _solve_impl(segments, confirmed):
    people, cand = build_candidates(segments, confirmed)
    if not people or not cand:
        return {}, 0.0

    # 参与 DP 的片段（有正分候选的未确认片段）
    dp_segs = []  # (seg_id, start, end, [(person_idx, weight, cos)])
    for seg in segments:
        opts = cand.get(seg["id"])
        if opts:
            dp_segs.append((seg["id"], seg["start"], seg["end"], opts))

    starts_at = {}
    times = set()
    for i, (_, s, e, _) in enumerate(dp_segs):
        starts_at.setdefault(s, []).append(i)
        times.add(s)
        times.add(e)
    times = sorted(times)

    # 每个事件点处理完（先结束后开始）后的活跃片段表（dp 下标升序）
    active_after = []
    cur = []
    for t in times:
        cur = [i for i in cur if dp_segs[i][2] > t]
        cur.extend(starts_at.get(t, ()))
        cur.sort()
        active_after.append(tuple(cur))

    # 状态：与活跃表对齐的 tuple，值 = 说话人下标或 -1（留空）
    dp = {(): 0.0}
    parents = []  # parents[ti][new_state] = (prev_state, chosen)
    for ti, t in enumerate(times):
        after = active_after[ti]
        before = active_after[ti - 1] if ti > 0 else ()
        before_pos = {si: k for k, si in enumerate(before)}
        start_set = set(starts_at.get(t, ()))
        # 延续段在 after / before 中的位置对（保持其说话人不变）
        cont_pairs = [
            (ap, before_pos[si])
            for ap, si in enumerate(after)
            if si not in start_set
        ]
        # 本时刻新开始的段（位置, dp 下标）
        start_positions = [
            (ap, si) for ap, si in enumerate(after) if si in start_set
        ]
        # 预计算新开始段的全部合法分配组合（与状态无关，按位掩码过滤即可）：
        # (说话人位掩码, 组合得分, ((after 位置, 说话人), ...))
        combo_list = [(0, 0.0, ())]
        for ap, si in start_positions:
            nxt = []
            for mask, w0, fills in combo_list:
                nxt.append((mask, w0, fills))  # 该段留空
                for p, w, _cos in dp_segs[si][3]:
                    bit = 1 << p
                    if not mask & bit:
                        nxt.append((mask | bit, w0 + w, fills + ((ap, p),)))
            combo_list = nxt
        # 状态分组：延续段分配相同的状态未来行为一致，只保留最高分（支配合并）
        groups = {}  # base_tuple -> (best_val, representative_state)
        for state, val in dp.items():
            base = [-1] * len(after)
            for ap, bp in cont_pairs:
                p = state[bp]
                if p >= 0:
                    base[ap] = p
            key = tuple(base)
            if key not in groups or groups[key][0] < val:
                groups[key] = (val, state)
        new_dp = {}
        par = {}
        for base, (val, rep_state) in groups.items():
            used_mask = 0
            for p in base:
                if p >= 0:
                    used_mask |= 1 << p
            for mask, w0, fills in combo_list:
                if mask & used_mask:
                    continue  # 与延续段占用同一说话人
                ns = list(base)
                for ap, p in fills:
                    ns[ap] = p
                new_state = tuple(ns)
                nv = val + w0
                if new_state not in new_dp or new_dp[new_state] < nv:
                    new_dp[new_state] = nv
                    par[new_state] = (rep_state, tuple((after[ap], p) for ap, p in fills))
        dp = new_dp
        parents.append(par)

    if not dp:
        raise SolverError("DP 状态为空")
    best_state = max(dp, key=lambda k: dp[k])
    total = dp[best_state]

    # 回溯：每个事件点记录的是该时刻新开始段的分配
    assign = {}  # dp 段下标 -> person_idx
    state = best_state
    for ti in range(len(times) - 1, -1, -1):
        prev_state, chosen = parents[ti][state]
        for si, p in chosen:
            assign[si] = p
        state = prev_state

    suggestions = {}
    for si, p in assign.items():
        sid = dp_segs[si][0]
        for pp, w, cos in dp_segs[si][3]:
            if pp == p:
                suggestions[sid] = {
                    "name": people[p],
                    "score": round(w, 6),
                    "cos": round(cos, 6),
                }
                break
    return suggestions, total
