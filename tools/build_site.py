"""Rakentaa docs/index.html: site/template.html + data/latest.json.

Aja repojuuresta:  python3 tools/build_site.py
GitHub Pages julkaisee docs/-kansion.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MARK = "/*__DATA__*/"

HEAD = """<!DOCTYPE html>
<html lang="fi">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
"""


def main() -> None:
    template = (ROOT / "site" / "template.html").read_text(encoding="utf-8")
    if template.count(MARK) != 1:
        raise SystemExit(f"template.html: odotettiin täsmälleen yksi {MARK}")
    data = json.loads((ROOT / "data" / "latest.json").read_text(encoding="utf-8"))
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    out = ROOT / "docs" / "index.html"
    out.parent.mkdir(exist_ok=True)
    out.write_text(HEAD + template.replace(MARK, blob), encoding="utf-8")
    status = {k: data.get(k) for k in ("asof", "built", "stats_asof", "n_left")}
    (ROOT / "docs" / "status.json").write_text(json.dumps(status, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"docs/index.html: {out.stat().st_size / 1024:.0f} kt, data {data.get('asof')}")


if __name__ == "__main__":
    main()
