"""The README's example runs as written and prints what the README shows, on the SDK versions Provo is tested with."""

import re
import subprocess
import sys
from pathlib import Path

README = Path(__file__).resolve().parents[1] / "README.md"


def marked(kind: str, name: str, fence: str) -> str:
    """The block of a README marked <!-- kind:name -->, as its text."""
    pattern = rf"<!-- {kind}:{name} -->\n```{fence}\n(.*?)```"
    (block,) = re.findall(pattern, README.read_text(encoding="utf-8"), re.S)
    return block


def test_the_readme_s_example_prints_what_it_shows(tmp_path):
    (tmp_path / "example.py").write_text(marked("example", "sdk-check", "python"), encoding="utf-8")
    r = subprocess.run([sys.executable, "example.py"], cwd=tmp_path, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr
    assert r.stdout == marked("output", "sdk-check", "text")


def test_every_python_block_in_the_readme_is_marked():
    """A snippet with no marker would go unrun."""
    text = README.read_text(encoding="utf-8")
    assert len(re.findall(r"```python\n", text)) == len(re.findall(r"<!-- example:[\w-]+ -->\n```python\n", text))
