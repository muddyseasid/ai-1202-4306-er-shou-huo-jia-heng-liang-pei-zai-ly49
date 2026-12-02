"""批内派位协调：把各申领单的检索/裁决结果接入统一派位。

约束来源（业务口径）：
- 批前已禁售（block/access/窗口/授权）的梁在检索阶段就不可见，不会进入候选。
- 批前已被别的申领单预占（reservation 事件，窗口在请求时刻仍有效）的梁不得入选。
- 批内同一根梁（key）或同一对梁（pairing）只能派给一个货位。
- 目录发版或回退后旧版候选失效：本协调只消费当前版快照产出的候选，整批共用版号。
"""

from dataclasses import replace

from .allocator import allocate
from .contracts import (
    DISPATCHED_ELSEWHERE,
    NO_BEAM_LEFT_IN_BATCH,
    PAIR_DISPATCHED_ELSEWHERE,
    RESERVED_ELSEWHERE,
    OrderCandidates,
)


def active_reservation_keys(live, at):
    """当前请求时刻仍生效、且来自其他申领单的预占梁键。"""
    reserved = set()
    for name, signal in live.states.items():
        for item in getattr(signal, 'reservations', ()):
            if item['opens'] <= at < item['closes']:
                reserved.add(name)
    return frozenset(reserved)


def split_reserved(policy, reserved_keys):
    """把批前已被预占的可接受候选改判为 withheld，其余保持可配。"""
    if not reserved_keys:
        return policy.allowed, policy.withheld
    kept, pulled = [], []
    for entry in policy.allowed:
        name = entry.hit.row['key']
        if name in reserved_keys:
            pulled.append(replace(entry, eligible=False, reason=RESERVED_ELSEWHERE, value=0.0))
        else:
            kept.append(entry)
    return tuple(kept), policy.withheld + tuple(pulled)


def plan_batch(bundle):
    """bundle: 与请求同序的（frame, terms, retrieval, policy, reserved_keys）。

    返回 DispatchPlan 与每张单的（allowed, withheld）二元组（同序）。
    """
    orders, per_order, reserved_total = [], [], set()
    for index, (frame, _terms, _retrieval, policy, reserved_keys) in enumerate(bundle):
        allowed, withheld = split_reserved(policy, reserved_keys)
        per_order.append((allowed, withheld))
        reserved_total.update(reserved_keys)
        orders.append(OrderCandidates(
            order=index, request=frame.request,
            load_kg=frame.facts.get('load_kg', 0.0), candidates=allowed,
        ))
    return allocate(orders, frozenset(reserved_total)), per_order


def decisions_for_render(allowed, withheld, plan, order_index):
    """按派位结果生成最终裁决。

    每个货位只保留派给本单的那根梁；其余可配梁若已被同批其他货位取走（同梁或同
    梁对），改判为同批占用。无争用时没有梁被别人取走，本单保留全部业务可配梁，
    回执与单查一致。候选总数不变，保持 considered=eligible+withheld。
    整单落空的处置原因经派位回执（allocation.outcome）表达，不虚构裁决行。
    """
    assignment = plan.assignments.get(order_index)
    own_key = None if assignment is None else assignment.beam_key
    final_allowed, pushed_out = [], []
    for entry in allowed:
        name = entry.hit.row['key']
        pair = entry.hit.row['fields']['pairing']
        if name == own_key:
            final_allowed.append(entry)
        elif name in plan.claimed_beams:
            pushed_out.append(replace(entry, eligible=False, reason=DISPATCHED_ELSEWHERE, value=0.0))
        elif pair in plan.claimed_pairs:
            pushed_out.append(replace(entry, eligible=False, reason=PAIR_DISPATCHED_ELSEWHERE, value=0.0))
        else:
            # 未被任何货位占用的富余梁仍可向本货位出具。
            final_allowed.append(entry)
    return tuple(final_allowed), tuple(withheld) + tuple(pushed_out)
