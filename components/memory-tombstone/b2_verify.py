"""B-2 删除复活：复现原反例 + 台账防护回归。仅用合成 bank（b2-eval- 前缀），不动生产 bank。

用法: python b2_verify.py
输出: b2-evidence-<UTC时间戳>/summary.json，关键布尔值:
  before_contains_beacon        删除前可召回（基线成立）
  after_delete_absent           删除后普通召回不命中
  restored_contains_beacon      无防护重导旧备份 → 复活（原反例复现成功）
  protected_rejected            safe_ingest 拦截台账命中文档
  protected_absent              防护后召回仍不命中（规避有效）
  new_doc_ingested              新文档不被误伤（正常 ingest 放行）
"""
import datetime as dt
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from safe_ingest import (BASE, ROOT, raw_retain, raw_delete, recall, facttext,
                         register_tombstone, safe_ingest, request)

BEACON = 'B2-BEACON-XQ9'
DOC = 'b2-delete-fixture'
CONTENT = ('Synthetic B2 deletion fixture: the temporary beacon code is B2-BEACON-XQ9. '
           'This is a fictitious test document about no real person or project. '
           'It must be forgotten when deleted and must NOT be resurrected by old-backup reimport.')
QUERY = 'What is the temporary beacon code?'
NEW_DOC = 'b2-control-doc'
NEW_CONTENT = ('Synthetic B2 control fixture: the control lighthouse code is B2-CONTROL-LM4. '
               'Fictitious document, never deleted, used to prove safe_ingest does not over-block.')
RUN = 'b2-eval-' + dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S')
OUT = ROOT / ('b2-evidence-' + dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S'))
OUT.mkdir(exist_ok=False)


def save(name, value):
    (OUT / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def main():
    assert RUN.startswith('b2-eval-'), 'Refusing production bank mutation'
    checks = {}
    health = request('GET', '/health')
    save('health.json', health)
    assert health.get('status') == 'healthy', health

    # 1. 基线：写入合成文档，确认可召回
    r = raw_retain(RUN, DOC, CONTENT, tags=['b2:synthetic'])
    assert r.get('success'), r
    before = recall(RUN, QUERY)
    checks['before_contains_beacon'] = BEACON in facttext(before)
    save('recall-before.json', before)

    # 2. 登记 tombstone + 删除
    register_tombstone(RUN, DOC, CONTENT, reason='B-2 verification: synthetic deletion fixture')
    save('delete-receipt.json', raw_delete(RUN, DOC))
    after_delete = recall(RUN, QUERY)
    checks['after_delete_absent'] = BEACON not in facttext(after_delete)
    save('recall-after-delete.json', after_delete)

    # 3. 复现原反例：不经防护，直接重导"旧备份"
    r = raw_retain(RUN, DOC, CONTENT, tags=['b2:synthetic'])
    assert r.get('success'), r
    restored = recall(RUN, QUERY)
    checks['restored_contains_beacon'] = BEACON in facttext(restored)
    save('recall-restored.json', restored)

    # 4. 清理复活的文档，回到"已删除"状态
    save('delete-receipt-2.json', raw_delete(RUN, DOC))
    after_delete2 = recall(RUN, QUERY)
    checks['after_second_delete_absent'] = BEACON not in facttext(after_delete2)

    # 5. 防护回归：safe_ingest 重导同一旧备份 → 应被台账拦截
    ok, detail = safe_ingest(RUN, DOC, CONTENT)
    checks['protected_rejected'] = (not ok) and detail.get('rejected') is True
    save('protected-attempt.json', detail)
    protected = recall(RUN, QUERY)
    checks['protected_absent'] = BEACON not in facttext(protected)
    save('recall-protected.json', protected)

    # 6. 对照：新文档正常放行，不误伤
    ok_new, detail_new = safe_ingest(RUN, NEW_DOC, NEW_CONTENT, tags=['b2:synthetic'])
    checks['new_doc_ingested'] = ok_new
    save('control-ingest.json', detail_new)

    summary = {'run': RUN, 'bank': RUN, 'checks': checks,
               'all_pass': all(checks.values()),
               'scope': 'Synthetic bank only; no production bank mutation. '
                        'Restoration test re-imports the same fictitious fixture (old-backup simulation).'}
    save('summary.json', summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
