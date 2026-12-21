import pathlib
import shutil

root = pathlib.Path('.')
p = root / 'test_local.py'
s = p.read_text(encoding='utf-8')
s = s.replace('service.VERSION == "2.10"', 'service.VERSION == "2.11"')
s = s.replace('_ready_body["version"] == "2.10"', '_ready_body["version"] == "2.11"')
s = s.replace('health_ready.get("version") == "2.10"', 'health_ready.get("version") == "2.11"')
s = s.replace('the monitor block and version 2.10', 'the monitor block and version 2.11')
block = (root / '.github' / 'v211' / 'block.txt').read_text(encoding='utf-8')
if 'v2.11: duplicate-send guard' not in s:
    marker = 'print(f"\\n{PASSED} checks passed")'
    idx = s.rfind(marker)
    if idx == -1:
        raise SystemExit('marker not found')
    s = s[:idx] + block + s[idx:]
p.write_text(s, encoding='utf-8')
shutil.rmtree(root / '.github' / 'v211', ignore_errors=True)
wf = root / '.github' / 'workflows' / 'v211-patch.yml'
if wf.exists():
    wf.unlink()
