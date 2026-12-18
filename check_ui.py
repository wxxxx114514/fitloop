"""Offline UI smoke check with a fresh database. No running server needed."""
import re
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

import app
import server

with tempfile.TemporaryDirectory() as root, patch.object(app, "DB", str(Path(root) / "state.db")):
    html = server.index()
    assert 'class="gate on"' in html and 'src="/ui.js"' in html
    js = server.HTML.with_name("ui.js")
    subprocess.run(["node", "--check", str(js)], check=True)
    script = js.read_text(encoding="utf-8")
    ids = set(re.findall(r'id="([\w-]+)"', html + script))
    missing = set(re.findall(r"\$\('([\w-]+)'\)", script)) - ids
    assert not missing, missing
    fields = set(re.findall(r"\bs\.([a-z_]+)", script))
    missing = fields - server.snapshot().keys()
    assert not missing, missing
    print(f"PASS: JS syntax, {len(ids)} IDs, {len(fields)} state fields")
