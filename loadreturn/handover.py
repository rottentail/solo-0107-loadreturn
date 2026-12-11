"""交班接收台账与替换确认裁决。

工位在既有 ``.lrq`` 编解码与原件留证之上，承接一个台架一段周期的交班：

* 交接单（sheet）登记本次交班的闭区间周期与原始谱件；
* 班长按单个周期签发替换确认（confirmation），写明采用哪件复测、替掉哪次确认；
* 撤回单（revocation）可先于所指确认到达，接收端先挂起，材料补齐后得出一致裁决；
* 成谱（assemble/issue）只收入已有确定依据的周期，悬而未决的周期留空；
* 台账（ledger）把每件原件按使用关系区分为正式采用、读数相同的旁证与已撤回证据，
  并列出仍需班长补签的缺口。

所有原件字节仍由 :class:`loadreturn.vault.Vault` 按原件指纹持久发布，
本模块只保存单据之间的引用关系，状态以原子 JSON 落盘，重启后可继续裁决。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import uuid
from pathlib import Path

from . import codec, receipts
from .cycles import one
from .fault import Rejection
from .limits import MAX_CYCLES
from .model import Cycle, Record
from .rules import integer
from .vault import Vault

ID_PATTERN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z', re.ASCII)

STATE_EFFECTIVE = 'effective'
STATE_WITHDRAWN = 'withdrawn'
STATE_SUPERSEDED = 'superseded'
STATE_AWAITING = 'awaiting_target'

STATUS_READY = 'ready'
STATUS_ADOPTED = 'adopted'
STATUS_PENDING = 'pending'

REASON_DISPUTE = 'dispute_unresolved'
REASON_MISSING = 'original_missing'
ACTION_COUNTERSIGN = 'leader_countersign'


def new_id(prefix):
    return f'{prefix}-{uuid.uuid4().hex[:12]}'


def check_id(value, label):
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise Rejection('identity', f'{label}须为 1–64 位字母、数字或 _.:- 标识', status=400)
    return value


class HandoverDesk:
    """一个受信任留证目录内的交班接收台。"""

    def __init__(self, home, vault=None):
        self.home = Path(home)
        self.directory = self.home / 'handover'
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / 'desk.json'
        self.vault = vault if vault is not None else Vault(self.home)
        self._lock = threading.RLock()
        self.state = self._load()

    # ------------------------------------------------------------------ 持久化
    def _empty_state(self):
        return {'schema': 1, 'seq': 0, 'sheets': {}, 'confirmations': {},
                'revocations': {}, 'issuances': {}}

    def _load(self):
        if not self.path.exists():
            return self._empty_state()
        try:
            state = json.loads(self.path.read_text('utf-8'))
        except (ValueError, OSError) as error:
            raise Rejection('desk_state', '交班台账状态暂不可读', status=500) from error
        for key in ('sheets', 'confirmations', 'revocations', 'issuances'):
            state.setdefault(key, {})
        state.setdefault('seq', 0)
        return state

    def _save_locked(self):
        fd, temporary = tempfile.mkstemp(prefix='.desk-', suffix='.json', dir=self.directory)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as target:
                json.dump(self.state, target, ensure_ascii=False, separators=(',', ':'))
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, self.path)
            directory = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _next_seq(self):
        self.state['seq'] += 1
        return self.state['seq']

    # ------------------------------------------------------------- 状态派生
    def confirmation_state(self, confirmation_id):
        """确认的当前权威状态：已撤回优先，其次被新确认替换。"""
        confirmation = self.state['confirmations'].get(confirmation_id)
        if confirmation is None:
            return 'missing'
        for revocation in self.state['revocations'].values():
            if revocation['target'] == confirmation_id:
                return STATE_WITHDRAWN
        for other in self.state['confirmations'].values():
            if other.get('replaces') == confirmation_id:
                return STATE_SUPERSEDED
        return STATE_EFFECTIVE

    def _revoked_by(self, confirmation_id):
        return [r['id'] for r in self.state['revocations'].values()
                if r['target'] == confirmation_id]

    def _superseded_by(self, confirmation_id):
        return next((c['id'] for c in self.state['confirmations'].values()
                     if c.get('replaces') == confirmation_id), None)

    def confirmation_view(self, confirmation):
        cid = confirmation['id']
        state = self.confirmation_state(cid)
        view = {
            'confirmation_id': cid,
            'sheet_id': confirmation['sheet_id'],
            'ordinal': confirmation['ordinal'],
            'retest_id': confirmation['retest_id'],
            'retest_trace_id': confirmation.get('retest_trace_id'),
            'replaces': confirmation.get('replaces'),
            'signer': confirmation.get('signer') or '班长',
            'reason': confirmation.get('reason'),
            'conditions_match': confirmation.get('conditions_match', True),
            'seq': confirmation['seq'],
            'state': state,
            'revoked_by': self._revoked_by(cid),
            'superseded_by': self._superseded_by(cid),
        }
        return view

    def revocation_view(self, revocation):
        wid = revocation['id']
        target_known = revocation['target'] in self.state['confirmations']
        return {
            'revocation_id': wid,
            'target': revocation['target'],
            'reason': revocation.get('reason'),
            'by': revocation.get('by'),
            'seq': revocation['seq'],
            'state': 'applied' if target_known else STATE_AWAITING,
            'confirmation_state': (self.confirmation_state(revocation['target'])
                                   if target_known else None),
        }

    def issuance_view(self, issuance):
        stale_basis, superseded_basis = [], []
        for ordinal_text, basis in issuance.get('basis', {}).items():
            cid = basis.get('confirmation_id')
            if not cid:
                continue
            state = self.confirmation_state(cid)
            if state == STATE_WITHDRAWN:
                stale_basis.append(cid)
            elif state == STATE_SUPERSEDED:
                superseded_basis.append(cid)
        if stale_basis:
            state = 'stale'
        elif superseded_basis:
            state = 'superseded'
        else:
            state = 'valid'
        return {
            'issuance_id': issuance['id'],
            'sheet_id': issuance['sheet_id'],
            'title': issuance.get('title'),
            'version': issuance['version'],
            'spectrum_id': issuance['spectrum_id'],
            'trace_id': issuance.get('trace_id'),
            'included': issuance['included'],
            'blanks': issuance['blanks'],
            'basis': issuance['basis'],
            'seq': issuance['seq'],
            'state': state,
            'stale_basis': sorted(set(stale_basis)),
            'superseded_basis': sorted(set(superseded_basis)),
        }

    # ------------------------------------------------------------- 交接单接收
    def receive_sheet(self, *, sheet_id=None, first, last, originals,
                      disputed=None, note=None, fixture=None):
        with self._lock:
            integer(first, 1, 2**32 - 1, '起始周期')
            integer(last, first, 2**32 - 1, '末周期')
            if last - first + 1 > MAX_CYCLES:
                raise Rejection('scope_too_wide', '一次交班闭区间不得超过 256 个周期号', status=400)
            if not isinstance(originals, list) or not 1 <= len(originals) <= 8:
                raise Rejection('originals', '交接单须附 1 至 8 件完整 .lrq 原件', status=400)
            decoded = []
            for raw in originals:
                if not isinstance(raw, (bytes, bytearray)):
                    raise Rejection('originals', '原件须为字节内容', status=400)
                decoded.append(codec.decode(bytes(raw)))  # 先全件解码，失败不留单据
            for verified in decoded[1:]:
                if (verified.record.fixture, verified.record.interval_ms) != (
                        decoded[0].record.fixture, decoded[0].record.interval_ms):
                    raise Rejection('incompatible', '同一交接单的原件须为同一台架与停稳时间')
            sheet_fixture = decoded[0].record.fixture
            interval = decoded[0].record.interval_ms
            if fixture is not None:
                if not isinstance(fixture, str) or fixture != sheet_fixture:
                    raise Rejection('fixture_mismatch', '申报台架与原件台架不一致', status=400)
            scope = list(range(first, last + 1))
            present = {cycle.ordinal for verified in decoded for cycle in verified.record.cycles}
            missing = [ordinal for ordinal in scope if ordinal not in present]
            if missing:
                raise Rejection('scope_missing_cycle',
                                '闭区间内缺少周期 ' + '、'.join(map(str, missing)) + '，不能整单接收')
            disputed_list = sorted(set(disputed or []))
            for ordinal in disputed_list:
                integer(ordinal, first, last, '争议周期')
                if ordinal not in present:
                    raise Rejection('dispute_missing_cycle', f'争议周期 {ordinal} 不在所附原件中')
            base_ids = []
            base_meta = []
            for verified in decoded:
                fresh = self.vault.stamp(verified)
                base_ids.append(verified.raw_id)
                base_meta.append({'original_id': verified.raw_id, 'trace_id': verified.trace_id,
                                  'version': verified.version, 'bytes': len(verified.raw),
                                  'registered': fresh})
            sid = sheet_id or new_id('HO')
            check_id(sid, '交接单号')
            existing = self.state['sheets'].get(sid)
            payload_key = {'first': first, 'last': last, 'base_original_ids': base_ids,
                           'disputed': disputed_list, 'note': note}
            if existing is not None:
                same = (existing['first'] == first and existing['last'] == last
                        and existing['base_original_ids'] == base_ids
                        and existing['disputed'] == disputed_list
                        and existing.get('note') == note)
                if not same:
                    raise Rejection('sheet_exists', f'交接单 {sid} 已存在且材料不同', status=409)
                return {'sheet': self.sheet_view(sid), 'reused': True}
            sheet = {'id': sid, 'fixture': sheet_fixture, 'interval_ms': interval,
                     'first': first, 'last': last, 'disputed': disputed_list,
                     'base_original_ids': base_ids, 'base_meta': base_meta,
                     'note': note, 'seq': self._next_seq()}
            self.state['sheets'][sid] = sheet
            self._save_locked()
            return {'sheet': self.sheet_view(sid), 'reused': False}

    # ------------------------------------------------------------- 替换确认
    def _current_head(self, sheet_id, ordinal):
        heads = [c for c in self.state['confirmations'].values()
                 if c['sheet_id'] == sheet_id and c['ordinal'] == ordinal
                 and self.confirmation_state(c['id']) == STATE_EFFECTIVE]
        if not heads:
            return None
        heads.sort(key=lambda c: c['seq'])
        return heads[-1]

    def sign_confirmation(self, *, sheet_id, ordinal, retest=None, retest_id=None,
                          replaces=None, confirmation_id=None, signer=None, reason=None):
        with self._lock:
            sheet = self.state['sheets'].get(sheet_id)
            if sheet is None:
                raise Rejection('sheet_missing', f'没有交接单 {sheet_id}', status=404)
            integer(ordinal, sheet['first'], sheet['last'], '确认周期')
            if (retest is None) == (retest_id is None):
                raise Rejection('retest', '确认须提供一件复测原件（retest 或 retest_id 二选一）', status=400)
            if retest is not None:
                if not isinstance(retest, (bytes, bytearray)):
                    raise Rejection('retest', '复测原件须为字节内容', status=400)
                verified = codec.decode(bytes(retest))
                self.vault.stamp(verified)
            else:
                check_id(retest_id, '复测原件指纹')
                verified = self.vault.recall(retest_id)
            try:
                target_cycle = one(verified.record, ordinal)
            except Rejection:
                raise Rejection('retest_cycle_missing',
                                f'复测原件中没有 {ordinal} 号周期，不能为该周期签确认')
            conditions_match = (verified.record.fixture == sheet['fixture']
                                and verified.record.interval_ms == sheet['interval_ms'])
            cid = confirmation_id or new_id('CF')
            check_id(cid, '确认号')
            existing = self.state['confirmations'].get(cid)
            if existing is not None:
                # 重复投递同一确认号按幂等回放处理，不受其后状态变迁影响。
                same = (existing['sheet_id'] == sheet_id and existing['ordinal'] == ordinal
                        and existing['retest_id'] == verified.raw_id
                        and existing.get('replaces') == replaces)
                if not same:
                    raise Rejection('confirmation_exists', f'确认 {cid} 已存在且内容不同', status=409)
                return {'confirmation': self.confirmation_view(existing),
                        'sheet': self.sheet_view(sheet_id), 'reused': True}
            if replaces is not None:
                check_id(replaces, '被替确认号')
                prior = self.state['confirmations'].get(replaces)
                if prior is None:
                    raise Rejection('replaces_missing', f'被替确认 {replaces} 尚未到达接收端', status=422)
                if prior['sheet_id'] != sheet_id or prior['ordinal'] != ordinal:
                    raise Rejection('replaces_scope', '替换确认只能替掉同一交接单同一周期的确认')
                head = self._current_head(sheet_id, ordinal)
                if head is None or head['id'] != replaces:
                    raise Rejection('replaces_not_head',
                                    '只能替掉该周期当前仍有效的确认；旧确认已撤回或已被替换')
            else:
                head = self._current_head(sheet_id, ordinal)
                if head is not None:
                    raise Rejection('replaces_required',
                                    f'{ordinal} 号周期已有有效确认 {head["id"]}，新确认须写明替掉哪次确认')
            record = {'id': cid, 'sheet_id': sheet_id, 'ordinal': ordinal,
                      'retest_id': verified.raw_id, 'retest_trace_id': verified.trace_id,
                      'replaces': replaces,
                      'signer': signer if isinstance(signer, str) and signer.strip() else '班长',
                      'reason': reason, 'conditions_match': conditions_match,
                      'points': len(target_cycle.points), 'seq': self._next_seq()}
            self.state['confirmations'][cid] = record
            if ordinal not in sheet['disputed']:
                sheet['disputed'] = sorted(set(sheet['disputed'] + [ordinal]))
            self._save_locked()
            return {'confirmation': self.confirmation_view(record),
                    'sheet': self.sheet_view(sheet_id), 'reused': False}

    # ------------------------------------------------------------- 撤回单接收
    def revoke(self, *, target, revocation_id=None, reason=None, by=None):
        with self._lock:
            check_id(target, '所指确认号')
            wid = revocation_id or new_id('W')
            check_id(wid, '撤回单号')
            existing = self.state['revocations'].get(wid)
            record = {'id': wid, 'target': target,
                      'reason': reason if isinstance(reason, str) else None,
                      'by': by if isinstance(by, str) else None, 'seq': self._next_seq()}
            if existing is not None:
                if existing['target'] != target:
                    raise Rejection('revocation_exists', f'撤回单 {wid} 已指向其他确认', status=409)
                return {'revocation': self.revocation_view(existing), 'reused': True}
            self.state['revocations'][wid] = record
            self._save_locked()
            return {'revocation': self.revocation_view(record), 'reused': False}

    # ------------------------------------------------------------- 周期裁决
    def _resolve_entries(self, sheet):
        """返回每个区间周期的可序列化裁决；内部挂 ``_cycle`` 供成谱使用。"""
        entries = []
        for ordinal in range(sheet['first'], sheet['last'] + 1):
            confirmation = self._current_head(sheet['id'], ordinal)
            if confirmation is not None:
                verified = self.vault.recall(confirmation['retest_id'])
                cycle = one(verified.record, ordinal)
                entries.append({
                    'ordinal': ordinal, 'status': STATUS_ADOPTED, 'source': 'confirmation',
                    'original_id': confirmation['retest_id'],
                    'trace_id': confirmation.get('retest_trace_id'),
                    'confirmation_id': confirmation['id'],
                    'confirmation_state': STATE_EFFECTIVE,
                    'conditions_match': confirmation.get('conditions_match', True),
                    '_cycle': cycle, '_verified': verified,
                })
                continue
            if ordinal in sheet['disputed']:
                entries.append({
                    'ordinal': ordinal, 'status': STATUS_PENDING, 'source': None,
                    'original_id': None, 'trace_id': None, 'confirmation_id': None,
                    'confirmation_state': None, 'reason': REASON_DISPUTE,
                    'action': ACTION_COUNTERSIGN})
                continue
            chosen = None
            for original_id in sheet['base_original_ids']:
                verified = self.vault.recall(original_id)
                cycle = next((c for c in verified.record.cycles if c.ordinal == ordinal), None)
                if cycle is not None:
                    chosen = (verified, cycle)
                    break
            if chosen is None:
                entries.append({
                    'ordinal': ordinal, 'status': STATUS_PENDING, 'source': None,
                    'original_id': None, 'trace_id': None, 'confirmation_id': None,
                    'confirmation_state': None, 'reason': REASON_MISSING,
                    'action': ACTION_COUNTERSIGN})
            else:
                verified, cycle = chosen
                entries.append({
                    'ordinal': ordinal, 'status': STATUS_READY, 'source': 'original',
                    'original_id': verified.raw_id, 'trace_id': verified.trace_id,
                    'confirmation_id': None, 'confirmation_state': None,
                    '_cycle': cycle, '_verified': verified})
        return entries

    @staticmethod
    def _public_entry(entry):
        return {k: v for k, v in entry.items() if not k.startswith('_')}

    def sheet_view(self, sheet_id):
        with self._lock:
            sheet = self.state['sheets'].get(sheet_id)
            if sheet is None:
                raise Rejection('sheet_missing', f'没有交接单 {sheet_id}', status=404)
            entries = self._resolve_entries(sheet)
            decisions = [self._public_entry(e) for e in entries]
            counts = {STATUS_READY: 0, STATUS_ADOPTED: 0, STATUS_PENDING: 0}
            gaps = []
            for entry in decisions:
                counts[entry['status']] += 1
                if entry['status'] == STATUS_PENDING:
                    gaps.append({'sheet_id': sheet_id, 'ordinal': entry['ordinal'],
                                 'reason': entry.get('reason'), 'action': ACTION_COUNTERSIGN,
                                 'needs': '班长补签'})
            return {'sheet_id': sheet['id'], 'fixture': sheet['fixture'],
                    'interval_ms': sheet['interval_ms'], 'first': sheet['first'],
                    'last': sheet['last'], 'range': [sheet['first'], sheet['last']],
                    'disputed': list(sheet['disputed']), 'note': sheet.get('note'),
                    'base_originals': list(sheet['base_meta']), 'seq': sheet['seq'],
                    'decision': decisions, 'counts': counts, 'gaps': gaps}

    def decision_snapshot(self, sheet_id):
        """去掉时间与单号以外易变信息的裁决快照，用于不同到达顺序的一致性对照。"""
        view = self.sheet_view(sheet_id)
        return {'sheet_id': sheet_id, 'range': view['range'], 'disputed': view['disputed'],
                'cycles': [{'ordinal': d['ordinal'], 'status': d['status'],
                            'source': d['source'], 'original_id': d['original_id'],
                            'trace_id': d['trace_id'], 'confirmation_id': d['confirmation_id']}
                           for d in view['decision']],
                'included': [d['ordinal'] for d in view['decision']
                             if d['status'] in (STATUS_READY, STATUS_ADOPTED)],
                'blanks': [d['ordinal'] for d in view['decision'] if d['status'] == STATUS_PENDING],
                'gaps': view['gaps']}

    # ------------------------------------------------------------- 交班谱成品
    def _build(self, sheet_id, version):
        rules_version = integer(version, 1, 2, '谱代')
        sheet = self.state['sheets'].get(sheet_id)
        if sheet is None:
            raise Rejection('sheet_missing', f'没有交接单 {sheet_id}', status=404)
        entries = self._resolve_entries(sheet)
        included_entries = [e for e in entries if e['status'] in (STATUS_READY, STATUS_ADOPTED)]
        blanks = [{'ordinal': e['ordinal'], 'reason': e.get('reason'),
                   'action': ACTION_COUNTERSIGN}
                  for e in entries if e['status'] == STATUS_PENDING]
        if not included_entries:
            raise Rejection('nothing_to_handover',
                            '所有周期均悬而未决，没有可形成交班谱的合格周期（已全部留空）', status=409)
        cycles = tuple(Cycle(e['ordinal'], e['_cycle'].points) for e in included_entries)
        record = Record(sheet['fixture'], sheet['interval_ms'], cycles)
        encoded = codec.encode(record, rules_version)
        verified = codec.decode(encoded)  # 成品必须完整复读
        basis = {}
        for entry in included_entries:
            basis[str(entry['ordinal'])] = {
                'ordinal': entry['ordinal'], 'source': entry['source'],
                'original_id': entry['original_id'], 'trace_id': entry['trace_id'],
                'confirmation_id': entry['confirmation_id'],
                'confirmation_state': entry['confirmation_state']}
        plan = {'sheet_id': sheet_id, 'version': rules_version,
                'included': [e['ordinal'] for e in included_entries],
                'blanks': blanks, 'basis': basis,
                'decision': [self._public_entry(e) for e in entries]}
        return verified, plan

    def assemble(self, sheet_id, version=2):
        with self._lock:
            verified, plan = self._build(sheet_id, version)
            result = receipts.artifact(verified)
            result['handover'] = plan
            return result

    def issue(self, sheet_id, issuance_id=None, version=2, title=None):
        with self._lock:
            verified, plan = self._build(sheet_id, version)
            self.vault.stamp(verified)  # 交班谱本身也是可独立查回的原件
            iid = issuance_id or new_id('JP')
            check_id(iid, '交班单号')
            existing = self.state['issuances'].get(iid)
            if existing is not None:
                if existing['spectrum_id'] != verified.raw_id or existing['sheet_id'] != sheet_id:
                    raise Rejection('issuance_exists', f'交班单 {iid} 已指向其他谱件', status=409)
                record = existing
                reused = True
            else:
                record = {'id': iid, 'sheet_id': sheet_id, 'title': title,
                          'version': plan['version'], 'spectrum_id': verified.raw_id,
                          'trace_id': verified.trace_id, 'included': plan['included'],
                          'blanks': plan['blanks'], 'basis': plan['basis'],
                          'seq': self._next_seq()}
                self.state['issuances'][iid] = record
                self._save_locked()
                reused = False
            result = receipts.artifact(verified)
            result['handover'] = plan
            result['issuance'] = self.issuance_view(record)
            result['reused'] = reused
            return result

    def use_issuance(self, issuance_id):
        """出示旧交班单：先核对引用确认的当前权威，再精确取回谱件字节复读。"""
        with self._lock:
            check_id(issuance_id, '交班单号')
            record = self.state['issuances'].get(issuance_id)
            if record is None:
                raise Rejection('issuance_missing', f'没有交班单 {issuance_id}', status=404)
            view = self.issuance_view(record)
            if view['state'] == 'stale':
                raise Rejection('issuance_stale',
                                f'交班单 {issuance_id} 引用的确认 {view["stale_basis"]} 已撤回，'
                                '旧交接单不能继续使用（即使复读读数相同）', status=409)
            if view['state'] == 'superseded':
                raise Rejection('issuance_superseded',
                                f'交班单 {issuance_id} 引用的确认 {view["superseded_basis"]} 已被新确认替掉，'
                                '请按当前确认重新签发交班单', status=409)
            verified = self.vault.recall(record['spectrum_id'])
            result = receipts.artifact(verified)
            result['issuance'] = view
            return result

    # ------------------------------------------------------------- 台账
    def ledger(self, sheet_id=None):
        with self._lock:
            if sheet_id is not None:
                check_id(sheet_id, '交接单号')
                if sheet_id not in self.state['sheets']:
                    raise Rejection('sheet_missing', f'没有交接单 {sheet_id}', status=404)
            sheets = [self.sheet_view(sid) for sid in sorted(self.state['sheets'])]
            confirmations = [self.confirmation_view(c)
                              for c in sorted(self.state['confirmations'].values(), key=lambda c: c['seq'])]
            revocations = [self.revocation_view(r)
                           for r in sorted(self.state['revocations'].values(), key=lambda r: r['seq'])]
            issuances = [self.issuance_view(i)
                        for i in sorted(self.state['issuances'].values(), key=lambda i: i['seq'])]
            if sheet_id is not None:
                sheets = [s for s in sheets if s['sheet_id'] == sheet_id]
                confirmations = [c for c in confirmations if c['sheet_id'] == sheet_id]
                owned_targets = {c['confirmation_id'] for c in confirmations}
                revocations = [r for r in revocations if r['target'] in owned_targets]
                issuances = [i for i in issuances if i['sheet_id'] == sheet_id]

            # 原件身份与独立可取回状态
            referenced = {}
            for sid, sheet in self.state['sheets'].items():
                for oid in sheet['base_original_ids']:
                    referenced.setdefault(oid, set()).add(('base', sid))
            for c in self.state['confirmations'].values():
                referenced.setdefault(c['retest_id'], set()).add(('retest', c['sheet_id'], c['id']))
            for i in self.state['issuances'].values():
                referenced.setdefault(i['spectrum_id'], set()).add(('spectrum', i['sheet_id'], i['id']))

            originals = []
            trace_groups = {}
            for oid in sorted(referenced):
                item = {'original_id': oid, 'retrievable': False}
                try:
                    verified = self.vault.recall(oid)
                except Rejection as error:
                    item['error'] = error.code
                    item['usages'] = []
                else:
                    item.update({'trace_id': verified.trace_id, 'version': verified.version,
                                 'bytes': len(verified.raw), 'fixture': verified.record.fixture,
                                 'interval_ms': verified.record.interval_ms,
                                 'ordinals': [c.ordinal for c in verified.record.cycles],
                                 'retrievable': True})
                    trace_groups.setdefault(verified.trace_id, set()).add(oid)
                usages = []
                for ref in referenced[oid]:
                    kind = ref[0]
                    usage = {'kind': kind, 'sheet_id': ref[1]}
                    if kind == 'retest':
                        cid = ref[2]
                        usage['confirmation_id'] = cid
                        usage['ordinal'] = self.state['confirmations'][cid]['ordinal']
                        usage['confirmation_state'] = self.confirmation_state(cid)
                        usage['classification'] = {
                            STATE_EFFECTIVE: 'adopted',
                            STATE_WITHDRAWN: 'withdrawn',
                            STATE_SUPERSEDED: 'superseded'}.get(usage['confirmation_state'], 'unknown')
                    elif kind == 'spectrum':
                        iid = ref[2]
                        usage['issuance_id'] = iid
                        usage['classification'] = self.issuance_view(
                            self.state['issuances'][iid])['state']
                    else:
                        usage['classification'] = 'base'
                    usages.append(usage)
                item['usages'] = sorted(usages, key=lambda u: (u['sheet_id'], u['kind'],
                                                                 u.get('confirmation_id') or ''))
                item['roles'] = sorted({u['classification'] for u in usages})
                originals.append(item)

            # 同义原件组：不同原件指纹、相同读数指纹
            synonym_groups = []
            for trace_id, ids in sorted(trace_groups.items()):
                if len(ids) >= 2:
                    sheet_ids = sorted({sid for oid in ids
                                        for kind, sid in referenced.get(oid, set()) if kind == 'base'})
                    synonym_groups.append({'trace_id': trace_id, 'original_ids': sorted(ids),
                                           'sheet_ids': sheet_ids})
            synonym_ids = {oid for group in synonym_groups for oid in group['original_ids']}

            classes = {'adopted': [], 'corroborating': [], 'withdrawn': [], 'superseded': []}
            for item in originals:
                for usage in item['usages']:
                    ref = {'sheet_id': usage['sheet_id'], 'original_id': item['original_id'],
                           'trace_id': item.get('trace_id'), 'kind': usage['kind'],
                           'classification': usage['classification']}
                    if usage.get('ordinal') is not None:
                        ref['ordinal'] = usage['ordinal']
                    if usage.get('confirmation_id'):
                        ref['confirmation_id'] = usage['confirmation_id']
                        ref['confirmation_state'] = usage['confirmation_state']
                    if usage.get('issuance_id'):
                        ref['issuance_id'] = usage['issuance_id']
                    if usage['classification'] == 'adopted':
                        classes['adopted'].append(ref)
                    elif usage['classification'] == 'withdrawn':
                        classes['withdrawn'].append(ref)
                    elif usage['classification'] == 'superseded':
                        classes['superseded'].append(ref)
                    if usage['kind'] == 'base' and item['original_id'] in synonym_ids:
                        classes['corroborating'].append(dict(ref))

            gaps = [gap for sheet in sheets for gap in sheet['gaps']]
            return {'sheets': sheets, 'confirmations': confirmations,
                    'revocations': revocations, 'issuances': issuances,
                    'originals': originals, 'synonym_groups': synonym_groups,
                    'classes': classes, 'gaps': gaps,
                    'home': str(self.home)}
