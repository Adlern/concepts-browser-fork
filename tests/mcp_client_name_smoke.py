"""The MCP client name in the setup snippets fits clients' tool-name limit.
Run: uv run python tests/mcp_client_name_smoke.py   (needs node >= 22.18, as the app does)

Clients name a tool `mcp__<client name>__<tool>` and commonly allow 64 characters. The name is
built in app/src/lib/mcp-client-name.ts, run here with node, and checked against the tools
api/mcp_server.py really registers: adding a tool with a longer name fails this test until
`LONGEST_TOOL_NAME` there is updated.
"""
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(tempfile.mkdtemp())  # no .env from the working directory may leak in
os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/t.db"
os.environ["MCP_ENABLED"] = "true"

from api.config import _slug  # noqa: E402
from api.mcp_server import mcp  # noqa: E402

ID_A = "52a4be5f-1111-4222-8333-444455556666"
ID_B = "9c01d2e3-1111-4222-8333-444455556666"
LONG = "Long term outcomes after intensive care in patients with sepsis"
CHARITE = "charite-outcomes-research-repository-corr"

# (server, project, project id, expected or None when only the general rules apply)
CASES = [
    ("concepts-browser", "ICU Study", ID_A, "concepts-browser-icu-study-52a4be5f"),
    ("corr-concepts", "Sepsis outcomes", ID_A, "corr-concepts-sepsis-outcomes-52a4be5f"),
    (CHARITE, "Sepsis outcomes", ID_A, "charite-sepsis-outcomes-52a4be5f"),
    ("corr-concepts", "Étude Général", ID_A, "corr-concepts-etude-general-52a4be5f"),
    ("corr-concepts", "Größe & Übung", ID_A, "corr-concepts-grosse-ubung-52a4be5f"),
    ("corr-concepts", "研究プロジェクト", ID_A, "corr-concepts-52a4be5f"),
    ("corr-concepts", "", ID_A, "corr-concepts-52a4be5f"),
    ("corr-concepts", " -- ", ID_A, "corr-concepts-52a4be5f"),
    ("", "", ID_A, "concepts-browser-52a4be5f"),
    ("研究", "icu", ID_A, "concepts-browser-icu-52a4be5f"),
    ("corr-concepts", LONG, ID_A, "corr-concepts-long-term-52a4be5f"),
    ("corr-concepts", LONG + " B", ID_B, "corr-concepts-long-term-9c01d2e3"),
    (CHARITE, "", ID_A, None),
    (CHARITE, LONG, ID_A, None),
    ("s" * 200, "p" * 200, ID_A, None),
    ("s" * 200, "", ID_A, None),
    ("a", "p" * 200, ID_A, None),
    ("a-" * 60, "b-" * 60, ID_A, None),
]
# Every length combination around the cut, with dashes at varying places.
CASES += [
    (("abc-de-" * 9)[:s], ("xy-uvwz-" * 9)[:p], ID_A, None)
    for s in range(1, 45) for p in range(0, 45)
]
SLUGS = [
    "Charité Outcomes Research Repository (CORR)", "Größe", "GROẞE", "Łódź", "Ærø", "İstanbul ı",
    "Œuvre ﬁn", "e\u0301 decomposed", "Acme™ K", "Ａｂｃ１", "研究", "", "--a__b--", "Þór ð đ ǿ",
]

SCRIPT = """
import { readFileSync } from "node:fs";
const m = await import(process.argv[1]);
const { cases, slugs } = JSON.parse(readFileSync(0, "utf8"));
console.log(JSON.stringify({
  longest: m.LONGEST_TOOL_NAME,
  names: cases.map(([s, p, id]) => m.mcpClientName(s, p, id)),
  slugs: slugs.map(m.slug),
}));
"""
run = subprocess.run(
    ["node", "--input-type=module", "-e", SCRIPT,
     "file://" + os.path.join(ROOT, "app/src/lib/mcp-client-name.ts")],
    input=json.dumps({"cases": CASES, "slugs": SLUGS}),
    capture_output=True, text=True, encoding="utf-8",
)
assert run.returncode == 0, run.stderr
out = json.loads(run.stdout)

tools = [t.name for t in asyncio.run(mcp.list_tools())]
longest = max(tools, key=len)
assert len(out["longest"]) == len(longest), (
    f"longest tool is {longest!r}: update LONGEST_TOOL_NAME in app/src/lib/mcp-client-name.ts"
)

for (server, project, pid, expected), name in zip(CASES, out["names"], strict=True):
    case = (server, project, name)
    assert expected is None or name == expected, (*case, expected)
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name), case  # no edge or double dashes
    assert name.endswith("-" + pid[:8]), case
    assert len(f"mcp__{name}__{longest}") <= 64, case

# App and API slug alike.
assert out["slugs"] == [_slug(s) for s in SLUGS], (out["slugs"], [_slug(s) for s in SLUGS])

print("mcp_client_name_smoke: OK")
