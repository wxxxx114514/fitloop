"""Run the production parser against labelled cases, without opening the user's ledger."""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import app
from workflow import Parsed

# Fixed empty context so that runs are comparable across personal installations.
state = {"day": {"items": []}, "plan": {"kcal_range": [2070, 2270], "protein_g": 125}}


def norm(e):
    s = e.get('slot') or ''
    s = s if s in ('早','午','晚','加餐','下午') else ''
    out = e['kind'] + ('/' + s if s else '')
    return out + '(skip)' if e.get('skipped') else out

cases = json.loads((HERE / 'parse_cases.json').read_text(encoding='utf-8'))
cnt_ok = clar_ok = leak = extra = 0
rows = []
lines = []
for c in cases:
    d = Parsed.model_validate(app.parse(state, c["text"])).model_dump()
    got = [norm(e) for e in d.get('events', [])]
    truth = c['ev']
    kinds_ok = sorted(x.split('(')[0].split('/')[0] for x in got) == sorted(x.split('(')[0].split('/')[0] for x in truth)
    same_cnt = len(got) == len(truth)
    if len(got) < len(truth): leak += 1
    if len(got) > len(truth): extra += 1
    ok = same_cnt and kinds_ok
    cnt_ok += ok
    c_ok = bool(d.get('needs_clarify')) == c['clarify']
    clar_ok += c_ok
    rows.append(ok and c_ok)
    lines.append(f"[{c['id']:>2}] {'OK  ' if ok and c_ok else 'MISS'} truth={truth} got={got} clarify={bool(d.get('needs_clarify'))}/{c['clarify']}")

n = len(rows)
print('\n'.join(lines))
print()
print(f'事件数+类型 全对: {cnt_ok}/{n}  ({cnt_ok/n*100:.0f}%)')
print(f'追问决策 正确: {clar_ok}/{n}  ({clar_ok/n*100:.0f}%)')
print(f'全对(两项都对): {sum(rows)}/{n}')
print(f'漏拆: {leak}   多拆: {extra}')
