"""Every outside address the app's code names is in the list an owner builds a firewall from (docs/reference.md)."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Named in a link for a person to follow, never asked for by the app.
LINKS_ONLY = {"creativecommons.org", "developer.tesla.com", "github.com", "mattew124.github.io", "selfh.st",
              "www.openstreetmap.org", "ntfy.example", "onedrive.live.com", "www.w3.org"}


def hosts_in_code():
    found = set()
    for path in (ROOT / "garagebooks").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
                found.update(re.findall(r"https://([a-z0-9-]+(?:\.[a-z0-9-]+)+)", node.value.replace("\\.", ".")))
    return found


def test_every_outside_address_is_listed_for_a_firewall():
    text = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")
    section = text.split("## Outbound connections", 1)[-1].split("\n## ", 1)[0]
    assert sorted(h for h in hosts_in_code() - LINKS_ONLY if f"`{h}`" not in section) == []
