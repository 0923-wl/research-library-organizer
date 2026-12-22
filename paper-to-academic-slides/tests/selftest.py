#!/usr/bin/env python3
"""End-to-end standard-library self-test for the paper-to-academic-slides tools.

A real user-supplied PPTX template is required. No template is bundled. The test
records actual subprocess exit codes and succeeds only when every requested
positive and negative expectation is observed.
"""

import argparse
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
SOURCE_TOOL = ROOT / "scripts" / "source_tool.py"
DECK_TOOL = ROOT / "scripts" / "deck_tool.py"
GENERATOR = ROOT / "examples" / "make_example.py"


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def read_json(path):
    with path.open("r", encoding="utf-8-sig") as handle:
        return json.load(handle)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", required=True, type=Path, help="Real user-supplied PPTX template")
    parser.add_argument("--work", required=True, type=Path, help="Writable test work directory")
    parser.add_argument("--render", action="store_true", help="Require PDF/all-PNG rendering and render-aware verify")
    args = parser.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    fixture = work / "fixture"
    commands = []
    checks = []

    def run_check(name, command, expected_codes, predicate=None):
        try:
            completed = subprocess.run(
                [str(part) for part in command],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                encoding="utf-8",
                errors="replace",
                timeout=240,
                check=False,
            )
            code = completed.returncode
            stdout = completed.stdout[-4000:]
            stderr = completed.stderr[-4000:]
            error = None
        except subprocess.TimeoutExpired as exc:
            code = None
            stdout = (exc.stdout or "")[-4000:] if isinstance(exc.stdout, str) else ""
            stderr = (exc.stderr or "")[-4000:] if isinstance(exc.stderr, str) else ""
            error = "Command timed out after 240 seconds"
        except OSError as exc:
            code = None
            stdout = ""
            stderr = ""
            error = str(exc)
        record = {
            "name": name,
            "command": [str(part) for part in command],
            "exit_code": code,
            "expected_exit_codes": list(expected_codes),
            "stdout_tail": stdout,
            "stderr_tail": stderr,
            "launch_error": error,
        }
        commands.append(record)
        passed = code in expected_codes and error is None
        detail = "exit code matched" if passed else "unexpected exit code or launch failure"
        if passed and predicate is not None:
            try:
                predicate_passed, predicate_detail = predicate()
                passed = bool(predicate_passed)
                detail = predicate_detail
            except Exception as exc:  # Report malformed/missing artifacts as test failure.
                passed = False
                detail = "artifact predicate raised {}: {}".format(type(exc).__name__, exc)
        checks.append({"name": name, "passed": passed, "detail": detail, "exit_code": code})
        return passed

    def report_predicate(path, extra=None):
        def predicate():
            report = read_json(path)
            if extra:
                return extra(report)
            return report.get("passed") is True, "report passed={!r}".format(report.get("passed"))
        return predicate

    generated = run_check(
        "generate_synthetic_fixture",
        [sys.executable, GENERATOR, "--outdir", fixture, "--source-tool", SOURCE_TOOL],
        [0],
        lambda: (
            all((fixture / name).is_file() for name in (
                "paper.pdf", "case.example.json", "plan.example.json", "figure1.png", "figure1.png.json"
            )),
            "generator must create paper, case, plan, crop, and sidecar",
        ),
    )
    index = work / "index.json"
    plan = fixture / "plan.example.json"
    source_report = work / "source-check.json"
    if generated:
        run_check(
            "source_scan",
            [sys.executable, SOURCE_TOOL, "scan", "--input", fixture / "paper.pdf",
             "--work", work / "source", "--out", index],
            [0],
            lambda: (len(read_json(index).get("documents", [])) == 1, "index must contain the synthetic paper"),
        )
        run_check(
            "source_check_positive",
            [sys.executable, SOURCE_TOOL, "check", "--index", index, "--plan", plan, "--out", source_report],
            [0], report_predicate(source_report),
        )

        negative_plan = fixture / "quote-mismatch-plan.json"
        bad_plan = read_json(plan)
        bad_plan["slides"][0]["evidence"][0]["quote"] = "Deliberately absent synthetic quote for negative testing."
        write_json(negative_plan, bad_plan)
        negative_report = work / "quote-mismatch-report.json"
        run_check(
            "source_check_quote_mismatch_negative",
            [sys.executable, SOURCE_TOOL, "check", "--index", index,
             "--plan", negative_plan, "--out", negative_report],
            [1],
            lambda: (
                read_json(negative_report).get("passed") is False
                and any(item.get("code") == "quote_mismatch" for item in read_json(negative_report).get("failures", [])),
                "negative plan must fail with a quote_mismatch failure",
            ),
        )

        fields = work / "contract-fields.json"
        result_path = work / "result-contract.json"
        write_json(fields, {"status": "partial"})
        if result_path.exists():
            result_path.unlink()

        def contract_predicate():
            case = read_json(fixture / "case.example.json")
            result = read_json(result_path)
            contract = case["output_contract"]
            required = set(contract["required"]) | set(contract["properties"])
            return (
                required.issubset(result)
                and result.get("case_id") == case["case_id"]
                and result.get("run_status", {}).get("status") == "partial"
                and set(result.get("run_status", {}).get("null_reasons", {})) == required - {"status"}
                and all(result.get(name) is None for name in required - {"status"}),
                "result must contain every contract field, null reasons, and partial run_status",
            )

        run_check(
            "result_contract_partial",
            [sys.executable, DECK_TOOL, "result", "--case", fixture / "case.example.json",
             "--fields", fields, "--out", result_path,
             "--status", "partial", "--reason", "selftest contract check only"],
            [0], contract_predicate,
        )
    else:
        for name in ("source_scan", "source_check_positive", "source_check_quote_mismatch_negative", "result_contract_partial"):
            checks.append({"name": name, "passed": False, "detail": "not run: fixture generation failed", "exit_code": None})

    template_report = work / "template-inspect.json"
    deck = work / "selftest-deck.pptx"
    build_report = work / "build.json"
    inspect_ok = run_check(
        "deck_inspect_real_template",
        [sys.executable, DECK_TOOL, "inspect", "--pptx", args.template.resolve(), "--out", template_report],
        [0],
        lambda: (read_json(template_report).get("slide_count") is not None, "inspect must report real template structure"),
    )
    build_ok = False
    if generated and inspect_ok:
        build_ok = run_check(
            "deck_build_new",
            [sys.executable, DECK_TOOL, "build", "--plan", plan,
             "--template", args.template.resolve(), "--out", deck,
             "--report", build_report, "--mode", "new"],
            [0],
            lambda: (
                read_json(build_report).get("slide_count") == 4
                and Path(read_json(build_report).get("evidence_map", "")).is_file(),
                "build must produce exactly four slides and a deck evidence map",
            ),
        )
    else:
        checks.append({"name": "deck_build_new", "passed": False, "detail": "not run: fixture or template inspection failed", "exit_code": None})

    render_report = work / "render.json"
    render_ok = False
    if args.render:
        if build_ok:
            render_ok = run_check(
                "deck_render_pdf_and_all_png",
                [sys.executable, DECK_TOOL, "render", "--pptx", deck,
                 "--outdir", work / "render", "--report", render_report],
                [0],
                lambda: (
                    read_json(render_report).get("passed") is True
                    and read_json(render_report).get("pdf_pages") == 4
                    and len(read_json(render_report).get("png", [])) == 4
                    and all(Path(item).is_file() for item in read_json(render_report).get("png", [])),
                    "render must pass with a four-page PDF and four existing PNGs",
                ),
            )
        else:
            checks.append({"name": "deck_render_pdf_and_all_png", "passed": False, "detail": "not run: build failed", "exit_code": None})

    verify_report = work / "deck-verify.json"
    if build_ok and (not args.render or render_ok):
        verify_command = [sys.executable, DECK_TOOL, "verify", "--pptx", deck,
                          "--plan", plan, "--out", verify_report]
        if args.render:
            verify_command.extend(["--render-report", render_report])
        run_check(
            "deck_verify_structure" + ("_and_render" if args.render else ""),
            verify_command, [0], report_predicate(verify_report),
        )
    else:
        checks.append({
            "name": "deck_verify_structure" + ("_and_render" if args.render else ""),
            "passed": False,
            "detail": "not run: required build/render stage failed",
            "exit_code": None,
        })

    report = {
        "format": "paper-to-academic-slides-selftest-v1",
        "passed": bool(checks) and all(item["passed"] for item in checks),
        "render_requested": args.render,
        "template": str(args.template.resolve()),
        "work": str(work),
        "checks": checks,
        "commands": commands,
        "note": "Synthetic self-test only; not an official score or a substitute for human visual review.",
    }
    report_path = work / "selftest-report.json"
    write_json(report_path, report)
    print(json.dumps({"passed": report["passed"], "report": str(report_path)}, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
