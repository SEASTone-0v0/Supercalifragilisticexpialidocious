"""大统领记忆删除防护工具（B-2 整改 · DR-004 路线选项一）

机制：Hindsight 逻辑删除后，旧备份重导会使事实复活（原 P4 反例②）。
本工具提供流程级规避：
  1. 删除文档时必须登记 tombstone（bank / document_id / 内容 sha256 / 删除时间）。
  2. 任何"旧备份重导 / 批量恢复"必须经 safe_ingest 入口：
     文档指纹命中台账 → 拒绝重导；未命中 → 放行。
边界：只防护经由此入口的重导；直接调用 Hindsight API / hindsight_ingest_document
     不经过台账，属 SOP 约束范围（见 删除防护SOP.md）。
"""
import datetime as dt
import os
import hashlib
import json
import pathlib
import urllib.parse
import urllib.request

BASE = os.environ.get('HINDSIGHT_BASE_URL', 'http://127.0.0.1:9077')
ROOT = pathlib.Path(__file__).resolve().parent
LEDGER = ROOT / 'tombstone-ledger.json'


def sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def load_ledger():
    if not LEDGER.exists():
        return {'tombstones': []}
    return json.loads(LEDGER.read_text(encoding='utf-8'))


def save_ledger(data):
    LEDGER.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def register_tombstone(bank, document_id, content, reason=''):
    """删除前/删除时登记。content 为被删文档原文（用于指纹，指纹之外不存原文）。"""
    ledger = load_ledger()
    ledger['tombstones'] = [t for t in ledger['tombstones']
                            if not (t['bank'] == bank and t['document_id'] == document_id)]
    ledger['tombstones'].append({
        'bank': bank,
        'document_id': document_id,
        'content_sha256': sha256(content),
        'deleted_at': dt.datetime.now(dt.timezone.utc).isoformat(),
        'reason': reason,
    })
    save_ledger(ledger)


def is_tombstoned(bank, document_id, content):
    for t in load_ledger()['tombstones']:
        if t['bank'] == bank and (t['document_id'] == document_id
                                  or t['content_sha256'] == sha256(content)):
            return t
    return None


def request(method, path, body=None, timeout=300):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={'Content-Type': 'application/json; charset=utf-8'})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        raw = response.read()
        return json.loads(raw) if raw else {}


def bankpath(bank):
    return '/v1/default/banks/' + urllib.parse.quote(bank, safe='')


def raw_retain(bank, document_id, content, timestamp=None, tags=None):
    return request('POST', bankpath(bank) + '/memories', {'async': False, 'items': [{
        'document_id': document_id, 'content': content,
        'timestamp': timestamp or dt.datetime.now(dt.timezone.utc).isoformat(),
        'context': 'Ingested via safe_ingest / B-2 verification. Preserve literal codes and provenance.',
        'tags': tags or [], 'resolve_entities': False}]})


def raw_delete(bank, document_id):
    return request('DELETE', bankpath(bank) + '/documents/' + urllib.parse.quote(document_id, safe=''))


def recall(bank, query):
    return request('POST', bankpath(bank) + '/memories/recall',
                   {'query': query, 'budget': 'low', 'max_tokens': 4096,
                    'types': ['world', 'experience']})


def facttext(response):
    return '\n'.join(str(x.get('text', '')) for x in response.get('results', []))


def safe_ingest(bank, document_id, content, timestamp=None, tags=None):
    """重导防护入口。返回 (ok, detail)。命中台账时拒绝且不发起 retain。"""
    hit = is_tombstoned(bank, document_id, content)
    if hit:
        return False, {'rejected': True, 'reason': 'tombstone hit',
                       'tombstone': {k: hit[k] for k in ('bank', 'document_id', 'deleted_at', 'reason')}}
    result = raw_retain(bank, document_id, content, timestamp, tags)
    return bool(result.get('success')), {'rejected': False, 'retain_result': result}
