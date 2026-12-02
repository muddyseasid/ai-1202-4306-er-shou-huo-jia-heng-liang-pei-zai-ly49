from dataclasses import dataclass, field


# 批前已被其他申领单预占（reservation）的梁件，不得入选本批。
RESERVED_ELSEWHERE = 'BEAM_RESERVED_ELSEWHERE'
# 同批中该梁/梁对已派给另一个货位（申领单）。
DISPATCHED_ELSEWHERE = 'BEAM_ALREADY_DISPATCHED'
PAIR_DISPATCHED_ELSEWHERE = 'BEAM_PAIR_ALREADY_DISPATCHED'
# 本单候选全部被同批其他单占用，本单无梁可配。
NO_BEAM_LEFT_IN_BATCH = 'NO_BEAM_LEFT_IN_BATCH'


@dataclass(frozen=True)
class OrderCandidates:
    """一条申领单在本批中的可配候选（已通过业务裁决，未含批前预占件）。"""
    order: int
    request: str
    load_kg: float
    candidates: tuple = ()


@dataclass(frozen=True)
class Assignment:
    order: int
    request: str
    beam_key: str
    beam_pair: str


@dataclass(frozen=True)
class DispatchPlan:
    assignments: dict = field(default_factory=dict)
    # order -> 未入选原因（被同批占用的梁键 -> 原因）
    blocked: dict = field(default_factory=dict)
    reserved_keys: frozenset = frozenset()
    # 全批已派梁键与已派梁对，供回执抑制跨货位重复梁。
    claimed_beams: frozenset = frozenset()
    claimed_pairs: frozenset = frozenset()

    def beam_for(self, order):
        placed = self.assignments.get(order)
        return None if placed is None else placed.beam_key
