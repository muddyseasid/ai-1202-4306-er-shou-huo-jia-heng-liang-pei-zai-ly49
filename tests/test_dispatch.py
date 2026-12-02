from decimal import Decimal

from beamfit.desk import principal
from beamfit.beam_dispatch.allocator import allocate
from beamfit.beam_dispatch.contracts import OrderCandidates
from beamfit.primitives import Problem
from tests import Workspace


def _row(key, *, rating, pairing=None, condition=90, height=70, label='仓储横梁'):
    return {
        'key': key, 'revision': 1, 'label': label, 'market': 'salvage',
        'body': '仓储横梁配蓝色立柱，库位标明梁对静态核准重量，腐蚀后折减。',
        'group': 'north', 'opens': 1796173200, 'closes': 1796205600,
        'audience': ['reader', 'reviewer'], 'tags': ['仓储', '横梁'],
        'fields': {'step_mm': 50, 'holes': 3, 'maker': 'wellrack', 'height_mm': height,
                   'condition': condition, 'rating_kg': rating,
                   'pairing': pairing if pairing is not None else 'pair-' + key},
    }


def _facts(load):
    return {'step_mm': 50, 'holes': 3, 'clearance_mm': 78, 'load_kg': load,
            'maker': 'wellrack', 'min_condition': 85}


class _Hit:
    def __init__(self, key, pair, supported, spare=8):
        self.row = {'key': key, 'fields': {'pairing': pair},
                    'revision': 1}
        self.details = {'supported_kg': str(supported), 'spare_height_mm': spare}


def _candidate(key, pair=None, supported=700):
    from beamfit.upright_fit.contracts import allow
    return allow(_Hit(key, pair if pair is not None else 'pair-' + key, supported),
                 'BEAM_FITS', 1.0,
                 supported_kg=str(supported), spare_height_mm=8)


class TestAllocator(Workspace):
    def orders(self, rows):
        return tuple(OrderCandidates(order=idx, request=f'req-{idx}', load_kg=load, candidates=tuple(cands))
                     for idx, (load, cands) in enumerate(rows))

    def test_first_order_without_alternative_keeps_the_shared_beam(self):
        # 先到的轻载单没有替代梁时不被后到重载单抢走；后到单无梁可配。
        orders = self.orders([
            (300.0, [_candidate('high', 'pair-high')]),
            (900.0, [_candidate('high', 'pair-high')]),
        ])
        plan = allocate(orders)
        self.assertEqual(plan.beam_for(0), 'high')
        self.assertIsNone(plan.beam_for(1))
        self.assertEqual(plan.blocked[1], {'high': 'BEAM_ALREADY_DISPATCHED'})

    def test_light_order_with_alternative_yields_the_heavy_beam(self):
        # 轻载单有替代梁时让出高载梁，两张单都能派位（最大匹配 + 增广腾挪）。
        orders = self.orders([
            (300.0, [_candidate('high', 'pair-high', 1000), _candidate('low', 'pair-low', 400)]),
            (900.0, [_candidate('high', 'pair-high', 1000)]),
        ])
        plan = allocate(orders)
        self.assertEqual(plan.beam_for(1), 'high')
        self.assertEqual(plan.beam_for(0), 'low')
        self.assertEqual(len(plan.assignments), 2)

    def test_light_order_without_alternative_keeps_its_only_beam(self):
        # 轻载单没有替代梁时不被牺牲：增广链走不通，重载单改用自己的其他候选。
        orders = self.orders([
            (300.0, [_candidate('only', 'pair-only')]),
            (900.0, [_candidate('only', 'pair-only'), _candidate('other', 'pair-other')]),
        ])
        plan = allocate(orders)
        self.assertEqual(plan.beam_for(0), 'only')
        self.assertEqual(plan.beam_for(1), 'other')

    def test_same_pair_cannot_serve_two_bays(self):
        # 同一对梁的两根不同梁件也只能派给一个货位，第二个货位必须改取另一对。
        orders = self.orders([
            (300.0, [_candidate('p1-a', 'pair-1'), _candidate('p2-a', 'pair-2')]),
            (300.0, [_candidate('p1-b', 'pair-1'), _candidate('p2-b', 'pair-2')]),
        ])
        plan = allocate(orders)
        used_pairs = {item.beam_pair for item in plan.assignments.values()}
        self.assertEqual(used_pairs, {'pair-1', 'pair-2'})
        used_beams = {item.beam_key for item in plan.assignments.values()}
        self.assertEqual(len(used_beams), 2)

    def test_reserved_beams_are_excluded_and_reported(self):
        from dataclasses import replace
        from beamfit.beam_dispatch.service import split_reserved
        from beamfit.upright_fit.service import ServiceResult

        cands = (_candidate('a', 'pair-a'), _candidate('b', 'pair-b'))
        policy = ServiceResult(edition=1, signal_head=0, allowed=cands, withheld=(), review={})
        allowed, withheld = split_reserved(policy, frozenset({'a'}))
        self.assertEqual([entry.hit.row['key'] for entry in allowed], ['b'])
        self.assertEqual([entry.reason for entry in withheld], ['BEAM_RESERVED_ELSEWHERE'])

        orders = self.orders([(300.0, allowed)])
        plan = allocate(orders, frozenset({'a'}))
        self.assertEqual(plan.beam_for(0), 'b')
        self.assertEqual(plan.reserved_keys, frozenset({'a'}))

    def test_maximum_cardinality_under_contention(self):
        # 三个单竞争两根稀缺梁（a/b），最多派两张，且不重复占用。
        orders = self.orders([
            (500.0, [_candidate('a', 'pair-a'), _candidate('b', 'pair-b')]),
            (600.0, [_candidate('a', 'pair-a')]),
            (700.0, [_candidate('b', 'pair-b')]),
        ])
        plan = allocate(orders)
        self.assertEqual(len(plan.assignments), 2)
        beams = [item.beam_key for item in plan.assignments.values()]
        self.assertEqual(len(beams), len(set(beams)))


class TestBatchDispatch(Workspace):
    def catalog(self, rows):
        feed = {'batch': 'dispatch-catalog', 'rows': rows}
        self.desk.stage(feed)
        self.desk.release({'batch': 'dispatch-catalog', 'expected': 0,
                           'aliases': [{'term': '蓝仓梁', 'target': '仓储 横梁'}], 'at': self.at})

    def query(self, request, load, *, at=None):
        return {'request': request, 'query': '找 蓝仓梁', 'at': self.at if at is None else at,
                'facts': _facts(load), 'limit': 6}

    def test_heavy_then_light_both_served_when_light_has_alternative(self):
        self.catalog([_row('heavy-beam', rating=1200.0), _row('light-beam', rating=900.0)])
        batch = self.desk.lookup_many(
            {'queries': [self.query('light-first', 300.0), self.query('heavy-later', 1000.0)]},
            self.reader)
        light, heavy = batch['decisions']
        self.assertEqual([r['key'] for r in heavy['rows']], ['heavy-beam'])
        self.assertEqual([r['key'] for r in light['rows']], ['light-beam'])
        # 轻载单让出的梁在其回执中标注为同批已派。
        self.assertIn('BEAM_ALREADY_DISPATCHED', light['filters'])
        self.assertEqual(light['business_result']['allocation']['beam_key'], 'light-beam')

    def test_heavy_order_starves_when_light_order_has_no_alternative(self):
        self.catalog([_row('shared-beam', rating=1200.0)])
        batch = self.desk.lookup_many(
            {'queries': [self.query('light-only', 300.0), self.query('heavy-later', 1000.0)]},
            self.reader)
        light, heavy = batch['decisions']
        self.assertEqual([r['key'] for r in light['rows']], ['shared-beam'])
        self.assertEqual(heavy['rows'], [])
        self.assertEqual(heavy['status'], 'insufficient_evidence')
        self.assertEqual(heavy['business_result']['allocation']['outcome'], 'NO_BEAM_LEFT_IN_BATCH')
        self.assertEqual(heavy['business_result']['allocation']['blocked_beams'],
                         {'shared-beam': 'BEAM_ALREADY_DISPATCHED'})

    def test_same_beam_or_pair_is_never_dispatched_to_two_bays(self):
        # pair-1 的两根梁只能整体派给一个货位，第二个货位必须改用 pair-2。
        self.catalog([_row('pair1-a', rating=900.0, pairing='pair-1'),
                      _row('pair1-b', rating=800.0, pairing='pair-1'),
                      _row('pair2-a', rating=700.0, pairing='pair-2')])
        batch = self.desk.lookup_many(
            {'queries': [self.query('bay-1', 300.0), self.query('bay-2', 300.0)]}, self.reader)
        issued_pairs = [decision['business_result']['allocation']['beam_pair']
                        for decision in batch['decisions']]
        self.assertEqual(len(issued_pairs), len(set(issued_pairs)))
        keys = [decision['rows'][0]['key'] for decision in batch['decisions']]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(set(issued_pairs), {'pair-1', 'pair-2'})

    def test_pre_batch_reserved_beam_is_excluded_from_the_whole_batch(self):
        self.catalog([_row('held-beam', rating=1300.0), _row('free-beam', rating=1250.0)])
        self.desk.update({'event': 'hold-1', 'kind': 'reservation', 'target': 'held-beam',
                          'revision': 1, 'at': self.at,
                          'data': {'request': 'other-ticket', 'opens': self.at,
                                   'closes': self.at + 3600}})
        batch = self.desk.lookup_many(
            {'queries': [self.query('need-heavy', 1000.0)]}, self.reader)
        decision = batch['decisions'][0]
        self.assertEqual([r['key'] for r in decision['rows']], ['free-beam'])
        self.assertIn('BEAM_RESERVED_ELSEWHERE', decision['filters'])
        self.assertEqual(decision['business_result']['allocation']['reserved_beams'], ['held-beam'])

    def test_expired_reservation_does_not_exclude(self):
        self.catalog([_row('held-beam', rating=1200.0)])
        self.desk.update({'event': 'hold-2', 'kind': 'reservation', 'target': 'held-beam',
                          'revision': 1, 'at': self.at - 200,
                          'data': {'request': 'other-ticket', 'opens': self.at - 200,
                                   'closes': self.at - 100}})
        batch = self.desk.lookup_many({'queries': [self.query('need', 1000.0)]}, self.reader)
        decision = batch['decisions'][0]
        self.assertEqual([r['key'] for r in decision['rows']], ['held-beam'])
        self.assertNotIn('allocation', decision['business_result'])

    def test_future_opening_reservation_does_not_exclude(self):
        self.catalog([_row('beam-a', rating=1200.0), _row('beam-b', rating=1100.0)])
        self.desk.update({'event': 'hold-future', 'kind': 'reservation', 'target': 'beam-a',
                          'revision': 1, 'at': self.at,
                          'data': {'request': 'other-ticket', 'opens': self.at + 9999,
                                   'closes': self.at + 19999}})
        decision = self.desk.lookup_many({'queries': [self.query('need', 300.0)]},
                                         self.reader)['decisions'][0]
        self.assertEqual({r['key'] for r in decision['rows']}, {'beam-a', 'beam-b'})
        self.assertNotIn('allocation', decision['business_result'])

    def test_blocked_beam_never_enters_batch_candidates(self):
        self.catalog([_row('beam-a', rating=1200.0), _row('beam-b', rating=1100.0)])
        self.desk.update({'event': 'blk', 'kind': 'block', 'target': 'beam-a',
                          'revision': 1, 'at': self.at, 'data': {}})
        decision = self.desk.lookup_many({'queries': [self.query('need', 300.0)]},
                                         self.reader)['decisions'][0]
        self.assertEqual([r['key'] for r in decision['rows']], ['beam-b'])
        self.assertEqual(decision['metrics']['considered'], 1)
        self.assertNotIn('allocation', decision['business_result'])

    def test_batch_without_contention_matches_individual_lookups(self):
        self.catalog([_row('beam-a', rating=900.0, pairing='pair-1'),
                      _row('beam-b', rating=800.0, pairing='pair-2')])
        single = self.desk.lookup(self.query('solo', 300.0), self.reader)
        batch = self.desk.lookup_many({'queries': [self.query('solo', 300.0)]}, self.reader)
        self.assertEqual(batch['decisions'][0], single)
        self.assertNotIn('allocation', batch['decisions'][0]['business_result'])

    def test_duplicate_request_key_in_batch_still_conflicts_and_is_atomic(self):
        self.catalog([_row('beam-a', rating=900.0)])
        with self.assertRaisesRegex(Problem, 'REQUEST_ID_CONFLICT'):
            self.desk.lookup_many(
                {'queries': [self.query('same-id', 300.0),
                             {**self.query('same-id', 400.0), 'query': '找 蓝仓梁 复核'}]},
                self.reader)
        from beamfit.beam_offer.service import stored
        with self.desk.store.transaction() as conn:
            self.assertIsNone(stored(conn, ':'.join((self.reader.market, self.reader.role,
                                                     self.reader.name)), 'same-id'))

    def test_batch_uses_one_edition_and_rebuilds_after_publish(self):
        self.catalog([_row('beam-a', rating=900.0)])
        batch = self.desk.lookup_many({'queries': [self.query('q1', 300.0)]}, self.reader)
        self.assertEqual(batch['edition'], 1)
        # 发版后旧版候选失效：派位与回执全部取自新版。
        self.desk.stage({'batch': 'rev-2', 'rows': [{**_row('beam-a', rating=900.0), 'revision': 2}]})
        self.desk.release({'expected': 1, 'batch': 'rev-2', 'at': self.at})
        after = self.desk.lookup_many({'queries': [self.query('q2', 300.0)]}, self.reader)
        self.assertEqual(after['edition'], 2)
        self.assertEqual(set(after['decisions'][0]['versions'].values()), {2})
