"""批内梁件派位。

库管按申领单到达顺序一次提交多张单：先到的轻载单若先拿走排在前面的高载梁，后到
的重载单就会无梁可配；但一味给重载单留梁，先到且没有替代梁的轻载单也会落空。

把“申领单 -> 可配梁/梁对”看作二分图，按到达顺序逐单落位，并为每张单走增广路径：
后到的单要占用某根梁时，已占位的单只有在能改配自己其他候选时才腾挪；没有替代梁
的先到单保留其唯一梁，后到单继续尝试别的候选。这样既尊重到达顺序，又让有替代梁
的单让出稀缺梁，整体得到不牺牲“无替代先到单”的最大派位数。

批内同一根梁（key）与同一对梁（pairing）都只能派给一个货位；已占某对梁的单可以
在该对内部改选另一根梁件。
"""

from .contracts import Assignment, DispatchPlan, OrderCandidates


def _augment(order_index, planned, occupied_beams, occupied_pairs, seen_orders):
    """按到达顺序为 planned[order_index] 寻找增广路径（Kuhn 匹配）。

    返回（单序号, 梁键, 梁对）链；被挤占的单只有在能改配到“别的”梁/梁对时才算成功，
    否则返回 None。候选按业务裁决给出的优先顺序尝试，故无争用时的选择与单查一致。
    """
    if order_index in seen_orders:
        return None
    seen_orders.add(order_index)
    order = planned[order_index]
    for candidate in order.candidates:
        beam_key = candidate.hit.row['key']
        pair = candidate.hit.row['fields']['pairing']
        beam_holder = occupied_beams.get(beam_key)
        pair_holder = occupied_pairs.get(pair)
        # 被要求腾挪时，本单已占的梁或梁对不能当作新落位（必须整对让出）。
        if beam_holder == order_index or pair_holder == order_index:
            continue
        incumbent = beam_holder if beam_holder is not None else pair_holder
        if incumbent is None:
            return [(order_index, beam_key, pair)]
        reroute = _augment(incumbent, planned, occupied_beams, occupied_pairs, seen_orders)
        if reroute is not None:
            return reroute + [(order_index, beam_key, pair)]
    return None


def allocate(orders, reserved_keys=frozenset()):
    """在批内为每张申领单派一根梁（同一梁/同一梁对不重复派位）。

    orders 按申领单到达顺序给出，candidates 已剔除批前禁售与预占件并按业务优先序排列。
    """
    planned = [order for order in orders if order.candidates]
    occupied_beams, occupied_pairs, placed = {}, {}, {}

    for order_index in range(len(planned)):
        chain = _augment(order_index, planned, occupied_beams, occupied_pairs, set())
        if chain is None:
            continue
        # 链中每项是该单的“新落位”；先释放链上各单旧占位，再按新链落位。
        previous = {idx: placed.pop(idx) for idx, _, _ in chain if idx in placed}
        for old in previous.values():
            occupied_beams.pop(old.beam_key, None)
            occupied_pairs.pop(old.beam_pair, None)
        for moved_order, beam_key, pair in chain:
            moved = planned[moved_order]
            placed[moved_order] = Assignment(
                order=moved.order, request=moved.request, beam_key=beam_key, beam_pair=pair,
            )
            occupied_beams[beam_key] = moved_order
            occupied_pairs[pair] = moved_order

    assignments = {planned[idx].order: placed[idx] for idx in placed}
    claimed_beams = frozenset(occupied_beams)
    claimed_pairs = frozenset(occupied_pairs)
    blocked = {}
    for order in orders:
        if order.order in assignments or not order.candidates:
            continue
        taken = {}
        for candidate in order.candidates:
            beam_key = candidate.hit.row['key']
            pair = candidate.hit.row['fields']['pairing']
            if beam_key in occupied_beams:
                taken[beam_key] = 'BEAM_ALREADY_DISPATCHED'
            elif pair in occupied_pairs:
                taken[beam_key] = 'BEAM_PAIR_ALREADY_DISPATCHED'
        blocked[order.order] = taken
    return DispatchPlan(assignments=assignments, blocked=blocked,
                        reserved_keys=frozenset(reserved_keys),
                        claimed_beams=claimed_beams, claimed_pairs=claimed_pairs)
