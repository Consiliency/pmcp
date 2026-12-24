"""Each control of PR 590 removed alone: its tests must notice."""

from pathlib import Path

import pytest

from tests._proof import checkout, run

HEAD = "2960eaada81429a9415cd0d6524a90ecd6c2ccdc"
BASE = "ec87d4d0638f931be71950e002d69ec700b78521"
CHECKER = "scripts/check_published_wheel.py"
FLOW = ".github/workflows/published-wheel.yml"
READY = '''    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        output.write("report_ready=true\\n")
'''
WRITE = '''    args.report.write_text(json.dumps(report, sort_keys=True) + "\\n")
'''
REMOVALS = [
    ("characters", CHECKER, 're.fullmatch(r"[!-~]+", url)', "url"),
    ("scheme", CHECKER, 'parts.scheme != "https"', "False"),
    ("userinfo", CHECKER, '"@" in parts.netloc', "False"),
    ("userinfo stripped", CHECKER, 'if "@" in parts.netloc:\n        raise ValueError("unexpected URL userinfo")\n    name, _, port = parts.netloc', 'name, _, port = parts.netloc.rpartition("@")[2]'),
    ("host", CHECKER, "name != host", "False"),
    ("port", CHECKER, 'port not in {"", "443"}', "False"),
    ("redirect hop", CHECKER, "        require_origin(newurl, self.host)\n", ""),
    ("first url", CHECKER, "    require_origin(url, host)\n    opener", "    opener"),
    ("final url", CHECKER, "        require_origin(response.geturl(), host)\n", ""),
    ("metadata fetch", CHECKER, "fetch(METADATA_URL, METADATA_HOST, limit=5 * 1024 * 1024, timeout=20)", "urllib.request.urlopen(METADATA_URL).read()"),
    ("wheel fetch", CHECKER, 'fetch(wheel["url"], ARCHIVE_HOST, limit=100 * 1024 * 1024, timeout=30)', 'urllib.request.urlopen(wheel["url"]).read()'),
    ("wheel url in metadata", CHECKER, '    require_origin(wheel["url"], ARCHIVE_HOST)\n', ""),
    ("size limit", CHECKER, "len(data) > limit", "False"),
    ("digest", CHECKER, 'hashlib.sha256(data).hexdigest() != wheel["sha256"]', "False"),
    ("stripped names", CHECKER, "k not in STRIPPED_NAMES", "True"),
    ("stripped prefixes", CHECKER, "not k.startswith(STRIPPED_PREFIXES)", "True"),
    ("scratch home", CHECKER, 'child_env(), isolated_env(root / "home")', "child_env(), child_env()"),
    ("scratch xdg", CHECKER, '        "XDG_CONFIG_HOME": home / ".config",\n', ""),
    ("scratch home for list", CHECKER, "env=pmcp_env", "env=uv_env"),
    ("stale report", CHECKER, "    args.report.unlink(missing_ok=True)\n", ""),
    ("ready before write", CHECKER, WRITE + READY, READY + WRITE),
    ("success too early", CHECKER, '        status="failed"', '        status="success"'),
    ("dependencies kept", CHECKER, '        args.report.write_text(json.dumps(report, sort_keys=True) + "\\n")\n        run([str', "        run([str"),
    ("schema", CHECKER, "REPORT_SCHEMA = 2", "REPORT_SCHEMA = 1"),
    ("checkout credentials", FLOW, "persist-credentials: false", "persist-credentials: true"),
    ("report_ready wiring", FLOW, "steps.published.outputs.report_ready == 'true' && ", ""),
    ("read-only token", FLOW, "  contents: read", "  contents: write"),
]


def test_proof_590_controls(tmp_path: Path) -> None:
    tree = checkout(tmp_path, HEAD, BASE)
    tests = ["tests/test_published_wheel.py"]
    report = [run(tree, tmp_path, "all controls present", tests)]
    for name, file, old, new in REMOVALS:
        path = tree / file
        text = path.read_text()
        if text.count(old) != 1:
            report.append(f"### {name}: NOT APPLIED ({text.count(old)} matches)")
            continue
        path.write_text(text.replace(old, new))
        result = run(tree, tmp_path, f"without {name}", tests).splitlines()
        path.write_text(text)
        verdict = "NOTICED" if len(result) > 1 else "SURVIVED"
        report.append("\n".join([f"{verdict} {result[0]}", *result[1:4]]))
    pytest.fail("\n".join(report), pytrace=False)
