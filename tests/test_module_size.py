"""Package modules must fit one agent read (Akita: hard cap ~500 lines)."""

from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "gemini_webapi_mcp"
LINE_CAP = 500


def test_package_modules_fit_one_agent_read():
    too_big = []
    for path in sorted(PACKAGE.rglob("*.py")):
        n = len(path.read_text().splitlines())
        if n > LINE_CAP:
            too_big.append(f"{path.relative_to(PACKAGE)}: {n} lines")
    assert too_big == [], "modules over 500 lines:\n" + "\n".join(too_big)
