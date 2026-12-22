"""The actual offline CI command must reject even a file no browser loads."""
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[2]


def test_ci_javascript_syntax_gate_propagates_child_status(tmp_path):
    assert shutil.which("node"), "exact CI syntax gate needs Node"
    nested = tmp_path / "artifacts with spaces"
    nested.mkdir()
    (nested / "valid file.js").write_text("const count = 1;\n")
    gate = ["sh", str(ROOT / "scripts/check-js-syntax.sh"), str(tmp_path)]
    assert subprocess.run(gate, capture_output=True, timeout=10).returncode == 0
    broken = nested / "standalone bad file.js"
    broken.write_text("const expectedValue = ;\n")
    result = subprocess.run(gate, capture_output=True, text=True, timeout=10)
    assert result.returncode != 0
    assert broken.name in result.stderr and "SyntaxError" in result.stderr
    broken.write_text("const expectedValue = 0;\n")
    assert subprocess.run(gate, capture_output=True, timeout=10).returncode == 0
