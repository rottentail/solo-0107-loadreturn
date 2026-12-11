"""交班接收工位的 HTTP 操作映射。

每个操作的第一个参数是 :class:`loadreturn.handover.HandoverDesk`，
与既有 ``OPERATIONS`` 的 ``(vault, data)`` 签名分开装配。
"""
from . import forms
from .fault import Rejection


def _parse(data, required, optional=()):
    if not isinstance(data, dict):
        raise Rejection('fields', '请求正文须为 JSON 对象', status=400)
    allowed = set(required) | set(optional)
    unknown = set(data) - allowed
    missing = [name for name in required if name not in data]
    if unknown or missing:
        parts = []
        if missing:
            parts.append('缺少字段 ' + '、'.join(missing))
        if unknown:
            parts.append('无关字段 ' + '、'.join(sorted(unknown)))
        raise Rejection('fields', '请求字段不合规：' + '；'.join(parts), status=400)
    return data


def _opt_text(data, name):
    value = data.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise Rejection('fields', f'{name} 须为文本', status=400)
    value = value.strip()
    return value or None


def receive(desk, data):
    p = _parse(data, ['first', 'last', 'originals'],
               ['sheet_id', 'fixture', 'disputed', 'note'])
    first, last = p['first'], p['last']
    if type(first) is not int or type(last) is not int:
        raise Rejection('range', '起止周期须为整数', status=400)
    originals_text = p['originals']
    if not isinstance(originals_text, list):
        raise Rejection('fields', 'originals 须为 Base64 原件数组', status=400)
    originals = [forms.blob(item) for item in originals_text]
    disputed = p.get('disputed')
    if disputed is not None and (not isinstance(disputed, list)
                                 or any(type(x) is not int for x in disputed)):
        raise Rejection('fields', 'disputed 须为周期号整数数组', status=400)
    return desk.receive_sheet(sheet_id=_opt_text(p, 'sheet_id'), first=first, last=last,
                              originals=originals, disputed=disputed,
                              note=_opt_text(p, 'note'), fixture=_opt_text(p, 'fixture'))


def confirm(desk, data):
    p = _parse(data, ['sheet_id', 'ordinal'],
               ['confirmation_id', 'retest', 'retest_id', 'replaces', 'signer', 'reason'])
    ordinal = p['ordinal']
    if type(ordinal) is not int:
        raise Rejection('range', '确认周期须为整数', status=400)
    retest = forms.blob(p['retest']) if 'retest' in p and p['retest'] is not None else None
    retest_id = _opt_text(p, 'retest_id')
    if retest is None and retest_id is None:
        raise Rejection('retest', '须提供 retest（Base64）或 retest_id（原件指纹）', status=400)
    return desk.sign_confirmation(sheet_id=p['sheet_id'], ordinal=ordinal, retest=retest,
                                   retest_id=retest_id, replaces=_opt_text(p, 'replaces'),
                                   confirmation_id=_opt_text(p, 'confirmation_id'),
                                   signer=_opt_text(p, 'signer'), reason=_opt_text(p, 'reason'))


def revoke(desk, data):
    p = _parse(data, ['target'], ['revocation_id', 'reason', 'by'])
    return desk.revoke(target=p['target'], revocation_id=_opt_text(p, 'revocation_id'),
                        reason=_opt_text(p, 'reason'), by=_opt_text(p, 'by'))


def ledger(desk, data):
    p = _parse(data, [], ['sheet_id'])
    return desk.ledger(sheet_id=_opt_text(p, 'sheet_id'))


def assemble(desk, data):
    p = _parse(data, ['sheet_id'], ['version'])
    version = p.get('version', 2)
    if type(version) is not int or version not in (1, 2):
        raise Rejection('version', '谱代须为 1 或 2', status=400)
    return desk.assemble(p['sheet_id'], version)


def issue(desk, data):
    p = _parse(data, ['sheet_id'], ['issuance_id', 'version', 'title'])
    version = p.get('version', 2)
    if type(version) is not int or version not in (1, 2):
        raise Rejection('version', '谱代须为 1 或 2', status=400)
    return desk.issue(p['sheet_id'], issuance_id=_opt_text(p, 'issuance_id'),
                      version=version, title=_opt_text(p, 'title'))


def use_issuance(desk, data):
    p = _parse(data, ['issuance_id'])
    return desk.use_issuance(p['issuance_id'])


OPERATIONS = {
    'handover/receive': receive,
    'handover/confirm': confirm,
    'handover/revoke': revoke,
    'handover/ledger': ledger,
    'handover/assemble': assemble,
    'handover/issue': issue,
    'handover/use': use_issuance,
}
