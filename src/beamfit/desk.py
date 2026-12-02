from .beam_batches import service as intake
from .rack_editions import service as versions
from .bay_measure import service as language
from .load_postings import service as finder
from .upright_fit import service as review
from .hold_ledger import service as signals
from .beam_offer import service as results
from .beam_dispatch import service as dispatch
from .domain import MARKET, FIELD_RULES
from .primitives import Principal, Problem, RequestFrame, integer, key, moment, record, vector
from .store import Store


class Desk:
    def __init__(self, db):
        self.store = Store(db)

    def stage(self, delivery):
        with self.store.transaction(write=True) as write:
            return intake.register(write,delivery,FIELD_RULES,MARKET)

    def release(self, command):
        with self.store.transaction(write=True) as write:
            staged = command.get('batch')
            if staged is None:
                if 'aliases' not in command:
                    raise Problem('RELEASE_HAS_NO_SOURCE')
                new_rows = ()
                source = 'dictionary'
            else:
                source = key(staged,'batch')
                material = intake.get(write,source)
                new_rows = material['rows']
            return versions.release(write,command.get('expected'),new_rows,command.get('aliases'),source,moment(command.get('at')))

    def restore(self, command):
        with self.store.transaction(write=True) as write:
            checkpoint = command.get('target')
            return versions.restore(write,command.get('expected'),checkpoint,moment(command.get('at')))

    def update(self, command):
        with self.store.transaction(write=True) as write:
            return signals.write(write,command,versions.head(write))

    def lookup(self, command, delegated_reader):
        with self.store.transaction(write=True) as write:
            outputs = self.respond(write, (command,), delegated_reader)
            return outputs['decisions'][0]

    def lookup_many(self, packet, delegated_reader):
        with self.store.transaction(write=True) as write:
            return self.respond(write, vector(packet.get('queries'), 'queries', 24), delegated_reader)

    def respond(self, connection, question_set, delegated_reader):
        # 整批共用同一个发布版号：快照、稀疏召回与排位全部取自当前版。
        snapshot = versions.head(connection)
        bundle, seen_requests = [], {}
        for entry in question_set:
            question = RequestFrame.read(record(entry, 'query'), delegated_reader)
            if delegated_reader.name == 'anonymous' and question.follows:
                raise Problem('CONVERSATION_REQUIRES_IDENTITY', status=401)
            account = f'{delegated_reader.market}:{delegated_reader.role}:{delegated_reader.name}'
            cached, checksum = results.guard(connection, account, question.request, entry)
            # 两阶段重排会把落库推迟到整批证据齐备之后，批内请求键冲突需在此提前识别，
            # 任一冲突都在写回执前抛出，事务回滚保证整批原子。
            prior = seen_requests.get((account, question.request))
            if prior is not None and prior != checksum:
                raise Problem('REQUEST_ID_CONFLICT', 'request', 409)
            seen_requests[(account, question.request)] = checksum
            context = results.previous(connection, account, question.follows)
            tokens = language.prepare(question, snapshot, context)
            live = signals.snapshot(connection, snapshot, question.at)
            draw = finder.retrieve(tokens, snapshot, question, live)
            examined = review.decide(draw, live, question, tokens)
            reserved = dispatch.active_reservation_keys(live, question.at)
            bundle.append({'frame': question, 'account': account, 'cached': cached, 'checksum': checksum,
                           'tokens': tokens, 'draw': draw, 'examined': examined, 'reserved': reserved})

        plan, per_order = dispatch.plan_batch(
            tuple((item['frame'], item['tokens'], item['draw'], item['examined'], item['reserved'])
                  for item in bundle),
        )

        answers = []
        for index, item in enumerate(bundle):
            question, tokens, draw, examined = (item['frame'], item['tokens'], item['draw'], item['examined'])
            allowed, withheld = dispatch.decisions_for_render(
                per_order[index][0], per_order[index][1], plan, index)
            allocation = self._allocation_note(plan, index, question, examined, allowed, item['reserved'])
            decision = results.issue(connection, item['cached'], item['account'], item['checksum'],
                                     question, tokens, draw, examined, allowed, withheld, allocation)
            answers.append(decision)
        return dict(decisions=answers, edition=snapshot.number)

    @staticmethod
    def _allocation_note(plan, order_index, frame, examined, final_allowed, reserved_keys):
        # 只有当派位或批前预占实际拿掉了本单本可出具的梁时才附说明；
        # 无争用时各单保留其全部业务可配梁，回执与单查完全一致。
        standalone_rendered = {entry.hit.row['key'] for entry in examined.allowed[:frame.size]}
        final_rendered = {entry.hit.row['key'] for entry in final_allowed}
        displaced = standalone_rendered - final_rendered
        if not displaced and not reserved_keys:
            return None
        assignment = plan.assignments.get(order_index)
        note = {
            'beam_key': None if assignment is None else assignment.beam_key,
            'beam_pair': None if assignment is None else assignment.beam_pair,
            'dispatched': assignment is not None,
            'blocked_beams': dict(sorted(plan.blocked.get(order_index, {}).items())),
            'reserved_beams': sorted(reserved_keys),
        }
        # 仅当本单确有可参与批内派位的梁却全部落空，才算批内竞争落空；
        # 可配梁本就被批前预占/禁售剔除的，不算批内争用。
        if assignment is None and order_index in plan.blocked:
            note['outcome'] = dispatch.NO_BEAM_LEFT_IN_BATCH
        return note

    def bootstrap(self, plan):
        with self.store.transaction(write=True) as con:
            latest = versions.head(con)
            if latest.number:
                raise Problem('BOOTSTRAP_REQUIRES_EMPTY_DESK',status=409)
            accepted = intake.register(con,plan['feed'],FIELD_RULES,MARKET)
            edition = versions.release(con,0,intake.get(con,accepted['batch'])['rows'],plan['aliases'],accepted['batch'],plan['at'])
            current = versions.head(con)
            applied = [signals.write(con,event,current) for event in plan['before']]
            return {'import':accepted,'release':edition,'signals':applied}

    def inspect(self):
        with self.store.transaction() as read:
            serving = versions.head(read)
            last = versions.history(read,40)
            totals = results.reconcile(read)
            return {'edition':serving.number,'stamp':serving.stamp,'history':last,'traffic':totals,
                    'current_records':len(serving.rows),'remembered_withdrawals':len(serving.tombstones),
                    'dictionary_entries':len(serving.aliases)}

    def health(self):
        return self.store.healthy()


def principal(role, identity=None):
    return Principal(identity or 'local-console',role,MARKET)
