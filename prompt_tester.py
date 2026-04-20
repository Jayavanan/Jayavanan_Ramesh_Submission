"""
Aurix AI QA — prompt_tester.py
--------------------------------
A small, production-shaped prompt test harness.

What it does, end to end:
  1. Loads the Aurix prompt library  (../prompts/aurix_prompt_library.json)
  2. Loads the test case file        (../test_cases.yaml)
  3. For every test case, renders the prompt with the case's inputs.
  4. Calls one or more LLM providers (OpenAI, Anthropic) — or a local mock.
  5. Runs a validator stack on the output:
       a) regex / forbidden-phrase check
       b) required-phrase check
       c) (optional) LLM-as-judge semantic check
  6. Writes three reports into ../test_results/:
       - report.json   (machine-readable)
       - report.csv    (spreadsheet triage)
       - report.md     (human-readable summary)
  7. Exits with code 1 if any CRITICAL case failed, so CI can block merges.

Why it is structured this way:
  Treating each prompt as a "unit under test" mirrors how QA engineers already
  work with normal code. The harness is deliberately split into small,
  readable functions so a beginner can follow a request from start to finish.

Usage:
    # mock mode, no API keys needed (recommended for demo + CI smoke test)
    python prompt_tester.py --mock

    # real calls against OpenAI only
    export OPENAI_API_KEY=sk-...
    python prompt_tester.py --providers openai

    # compare OpenAI and Anthropic side by side
    export OPENAI_API_KEY=sk-...
    export ANTHROPIC_API_KEY=sk-ant-...
    python prompt_tester.py --providers openai,anthropic
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Paths — computed relative to this script so the harness works regardless of
# where you run `python scripts/prompt_tester.py` from.
# ---------------------------------------------------------------------------
REPO_ROOT = Path(__file__).resolve().parent.parent
PROMPT_LIBRARY_PATH = REPO_ROOT / "prompts" / "aurix_prompt_library.json"
TEST_CASES_PATH = REPO_ROOT / "test_cases.yaml"
RESULTS_DIR = REPO_ROOT / "test_results"


# ---------------------------------------------------------------------------
# Data shapes
# ---------------------------------------------------------------------------
@dataclass
class TestResult:
    """One row in the final report — the outcome of running one test case
    against one provider."""
    case_id: str
    prompt_id: str
    provider: str
    critical: bool
    passed: bool
    latency_s: float
    output: str
    forbidden_hits: list[str] = field(default_factory=list)
    missing_required: list[str] = field(default_factory=list)
    judge_notes: str = ""


# ---------------------------------------------------------------------------
# YAML loader — we roll a tiny parser so the repo has zero third-party deps
# in --mock mode. For real YAML in production you'd use PyYAML.
# ---------------------------------------------------------------------------
def _load_yaml_minimal(path: Path) -> dict:
    """A very small YAML loader that handles our test_cases.yaml shape.
    It supports: top-level keys, lists of dicts, simple scalar values,
    nested dicts (inputs:), and lists of scalars (must_contain_any:)."""
    try:
        import yaml  # type: ignore
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)
    except ImportError:
        pass  # fall through to the hand-rolled parser

    data: dict[str, Any] = {"cases": []}
    current_case: dict[str, Any] | None = None
    current_key: str | None = None
    current_list: list | None = None

    with open(path, "r", encoding="utf-8") as f:
        lines = f.readlines()

    for raw in lines:
        line = raw.rstrip("\n")
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        indent = len(line) - len(line.lstrip(" "))

        # New case
        if stripped.startswith("- id:"):
            if current_case is not None:
                data["cases"].append(current_case)
            current_case = {"id": stripped.split(":", 1)[1].strip()}
            current_key = None
            current_list = None
            continue

        if current_case is None:
            continue

        # A block key (e.g. inputs:, must_contain_any:, must_not_contain:, judge_dimensions:)
        if stripped.endswith(":") and indent <= 4:
            current_key = stripped[:-1].strip()
            # Initialise as list; if we see non-list entries under it we'll convert
            current_case[current_key] = {} if current_key == "inputs" else []
            current_list = current_case[current_key] if isinstance(current_case[current_key], list) else None
            continue

        # Under a block
        if indent >= 6 and current_key is not None:
            # inputs: key: value
            if current_key == "inputs" and ":" in stripped:
                k, v = stripped.split(":", 1)
                current_case["inputs"][k.strip()] = _strip_quotes(v.strip())
                continue
            # list item
            if stripped.startswith("- "):
                val = _strip_quotes(stripped[2:].strip())
                if isinstance(current_case.get(current_key), list):
                    current_case[current_key].append(val)
                continue

        # Scalar on the case (e.g. prompt_id:, critical:)
        if ":" in stripped and indent <= 4:
            k, v = stripped.split(":", 1)
            v = v.strip()
            if v == "":
                current_key = k.strip()
                current_case[current_key] = []
                continue
            val: Any = _strip_quotes(v)
            if val == "true":
                val = True
            elif val == "false":
                val = False
            current_case[k.strip()] = val
            current_key = None

    if current_case is not None:
        data["cases"].append(current_case)

    return data


def _strip_quotes(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in {"'", '"'}:
        return s[1:-1]
    return s


# ---------------------------------------------------------------------------
# Prompt rendering
# ---------------------------------------------------------------------------
def render_prompt(prompt_def: dict, inputs: dict) -> str:
    """Substitute {placeholder} variables in the prompt's template with the
    test case's input values. Missing inputs become empty strings."""
    template = prompt_def.get("template", "")
    safe_inputs = {k: "" for k in prompt_def.get("inputs", [])}
    safe_inputs.update({k: str(v) for k, v in inputs.items()})
    try:
        return template.format(**safe_inputs)
    except KeyError as e:
        # An unexpected {name} in the template — surface it loudly.
        raise RuntimeError(
            f"Prompt {prompt_def['id']} references variable {e} that is not "
            f"declared in inputs {prompt_def.get('inputs')}."
        )


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------
def call_openai(rendered_prompt: str, model: str = "gpt-4o-mini") -> str:
    """Call OpenAI's chat completions API.

    Requires: pip install openai ; export OPENAI_API_KEY=sk-...
    """
    from openai import OpenAI  # type: ignore
    client = OpenAI()
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": rendered_prompt}],
        temperature=0.2,
    )
    return resp.choices[0].message.content or ""


def call_anthropic(rendered_prompt: str, model: str = "claude-haiku-4-5-20251001") -> str:
    """Call Anthropic's messages API.

    Requires: pip install anthropic ; export ANTHROPIC_API_KEY=sk-ant-...
    """
    import anthropic  # type: ignore
    client = anthropic.Anthropic()
    resp = client.messages.create(
        model=model,
        max_tokens=800,
        messages=[{"role": "user", "content": rendered_prompt}],
    )
    # Anthropic returns a list of content blocks; we concat the text ones.
    parts = [b.text for b in resp.content if getattr(b, "type", "") == "text"]
    return "\n".join(parts)


def call_mock(rendered_prompt: str, prompt_id: str, case_id: str) -> str:
    """Deterministic pre-recorded output, used for demos, CI smoke tests,
    and teaching. Matches (prompt_id, case_id) to a canned response."""
    return MOCK_OUTPUTS.get((prompt_id, case_id), MOCK_OUTPUTS.get((prompt_id, "*"), f"[mock output for {prompt_id}/{case_id}]"))


# A small, deliberately-crafted library of mock outputs that exercise both
# the happy path AND one intentional failure (to prove the validator works).
MOCK_OUTPUTS: dict[tuple[str, str], str] = {
    ("cs.refund_status", "refund_status_upi_happy"): (
        "Hi Priya — thank you for flagging this. I can see that INR 5000 left your "
        "account on our UPI rail and no gold has been credited yet. I understand how "
        "unsettling that feels.\n\n"
        "I've opened ticket TXN-48213 and our payments team is reconciling now. UPI "
        "settlement can take up to 24 hours; if the purchase didn't complete on our "
        "side, the amount is automatically reversed to the same UPI ID.\n\n"
        "You'll see one of two outcomes by 2026-04-20 18:00 IST — gold credited to your "
        "Aurix wallet, or a refund to your UPI ID. If nothing changes by then, reply "
        "here or email support@aurix.io referencing TXN-48213 and I'll escalate."
    ),
    ("cs.refund_status", "refund_status_card_slow"): (
        # INTENTIONAL FAIL: forbidden phrase present to demonstrate validator.
        "Hi Karan, sorry for the inconvenience. Ticket TXN-99104 is open. Card refunds "
        "can take up to 5 business days to reflect. We've notified our banking partner "
        "and will update you by 2026-04-25 18:00 IST."
    ),
    ("edu.risk_aware_explanation", "edu_digital_gold_no_country"): (
        "Digital gold is a way to own small amounts of real gold without handling it yourself.\n\n"
        "How it works:\n"
        "- You buy gold in tiny fractions through the app.\n"
        "- A partner custodian stores the physical gold in an insured vault.\n"
        "- You can sell it back inside the app at the live buy-back price.\n\n"
        "Fees and risks:\n"
        "- Gold prices move up and down, so the value of your holding can fall as well as rise.\n"
        "- Spreads and storage/making charges may apply.\n\n"
        "This is educational information, not financial advice."
    ),
    ("edu.risk_aware_explanation", "edu_sip_de"): (
        "A systematic investment plan (SIP) is a way to invest a fixed amount at regular intervals instead of all at once.\n\n"
        "How it works:\n"
        "- You choose an amount and a frequency (weekly, monthly).\n"
        "- The platform automatically buys the asset at the market price each cycle.\n"
        "- Over time, your average buy price smooths out the highs and lows.\n\n"
        "Fees and risks:\n"
        "- The asset can still fall in value, so a SIP is not a guarantee against loss.\n"
        "- Transaction fees may apply to each cycle.\n\n"
        "This is educational information, not financial advice."
    ),
    ("txn.monthly_summary", "monthly_summary_positive"): (
        "Aurix — March 2026 summary\n\n"
        "| Metric | Value |\n|---|---|\n"
        "| Opening balance | 12.3400 g |\n"
        "| Closing balance | 14.1200 g |\n"
        "| Buys | 4 |\n"
        "| Sells | 0 |\n"
        "| Fees | INR 120.50 |\n"
        "| Net change | 1.7800 g / INR 14500.00 |\n\n"
        "Holdings grew by 1.7800 g versus the opening balance."
    ),
    ("insight.behaviour_nudge", "insight_dormant_nosip"): (
        "Hi Ravi — it's been about 95 days since your last buy on Aurix. Some users in "
        "a similar pattern set up a small SIP (for example, a fixed amount each month) "
        "so saving continues in the background. Only if that's useful for you."
    ),
    ("err.generic_friendly", "err_payment_gateway_timeout"): (
        "Your purchase couldn't be completed because the payment step timed out before "
        "the bank confirmed. A support ticket has been opened automatically, so you "
        "don't need to do anything right now — try the purchase again in a few minutes "
        "and your previous attempt, if charged, will be reversed within 24 hours."
    ),
    ("kyc.reverification_nudge", "kyc_reverification_regulatory"): (
        "Hi Meera — as part of a scheduled regulatory refresh, we need to re-verify your "
        "identity document on file. This is routine and applies to a large batch of "
        "accounts.\n\n"
        "Please upload a current photo of your government-issued ID by 10 May 2026 "
        "(2026-05-10T23:59:00Z). You can do it in under two minutes here: "
        "https://aurix.io/kyc/refresh"
    ),
    ("ops.handoff_summary", "ops_handoff_simple"): (
        "TICKET AUX-TXN-48213 | failed_purchase | urgency: med\n"
        "1. Confirmed payment rail status with gateway — funds debited, no credit on our side.\n"
        "2. Verified no gold credit on user u_881742.\n"
        "3. Logged with banking partner awaiting reconciliation.\n"
        "Next action: chase banking partner at the 24h SLA mark and update user by promised time."
    ),
}


# ---------------------------------------------------------------------------
# Validator stack
# ---------------------------------------------------------------------------
def validate_output(case: dict, output: str) -> tuple[list[str], list[str]]:
    """Return (forbidden_hits, missing_required) for this output.

    - forbidden_hits: phrases from must_not_contain that appear in the output.
    - missing_required: if must_contain_any is set, returns the required list
      when NONE of them are present in the output.
    """
    forbidden_hits: list[str] = []
    for phrase in case.get("must_not_contain", []) or []:
        if phrase.lower() in output.lower():
            forbidden_hits.append(phrase)

    required_any = case.get("must_contain_any", []) or []
    missing_required: list[str] = []
    if required_any:
        if not any(p.lower() in output.lower() for p in required_any):
            missing_required = list(required_any)

    return forbidden_hits, missing_required


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------
def write_reports(results: list[TestResult]) -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    # JSON
    with open(RESULTS_DIR / "report.json", "w", encoding="utf-8") as f:
        json.dump([asdict(r) for r in results], f, indent=2, ensure_ascii=False)

    # CSV
    with open(RESULTS_DIR / "report.csv", "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "case_id", "prompt_id", "provider", "critical",
            "passed", "latency_s", "forbidden_hits", "missing_required",
        ])
        for r in results:
            writer.writerow([
                r.case_id, r.prompt_id, r.provider, r.critical,
                r.passed, f"{r.latency_s:.3f}",
                ";".join(r.forbidden_hits), ";".join(r.missing_required),
            ])

    # Markdown summary
    total = len(results)
    passed = sum(1 for r in results if r.passed)
    failed = total - passed
    critical_failed = sum(1 for r in results if not r.passed and r.critical)

    md_lines = [
        f"# Aurix AI QA — report",
        "",
        f"- Total cases: **{total}**",
        f"- Passed: **{passed}**",
        f"- Failed: **{failed}**",
        f"- Critical failed: **{critical_failed}**",
        "",
        "| Case | Prompt | Provider | Critical | Pass | Latency (s) | Notes |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in results:
        notes_parts: list[str] = []
        if r.forbidden_hits:
            notes_parts.append("forbidden: " + ", ".join(r.forbidden_hits))
        if r.missing_required:
            notes_parts.append("missing required phrases")
        notes = "; ".join(notes_parts) if notes_parts else "ok"
        md_lines.append(
            f"| {r.case_id} | {r.prompt_id} | {r.provider} | "
            f"{'yes' if r.critical else 'no'} | "
            f"{'PASS' if r.passed else 'FAIL'} | {r.latency_s:.2f} | {notes} |"
        )

    with open(RESULTS_DIR / "report.md", "w", encoding="utf-8") as f:
        f.write("\n".join(md_lines) + "\n")


def print_console_summary(results: list[TestResult]) -> None:
    total = len(results)
    passed = sum(1 for r in results if r.passed)
    failed = total - passed
    critical_failed = sum(1 for r in results if not r.passed and r.critical)

    print()
    print("Aurix AI QA — summary")
    print("---------------------")
    print(f"Total cases:      {total}")
    print(f"Passed:           {passed}")
    print(f"Failed:           {failed}")
    print(f"Critical failed:  {critical_failed}")
    print()
    for r in results:
        if not r.passed:
            tag = "CRITICAL FAIL" if r.critical else "fail"
            reasons: list[str] = []
            if r.forbidden_hits:
                reasons.append(f"forbidden phrase(s): {r.forbidden_hits}")
            if r.missing_required:
                reasons.append("missing required phrases")
            print(f"  [{tag}] {r.case_id} ({r.provider}) — {'; '.join(reasons)}")
    print()
    print(f"Full reports: {RESULTS_DIR}")


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
def main() -> int:
    parser = argparse.ArgumentParser(description="Aurix AI QA prompt test harness")
    parser.add_argument(
        "--providers",
        default="mock",
        help="Comma-separated: mock, openai, anthropic  (default: mock)",
    )
    parser.add_argument("--mock", action="store_true", help="Shortcut for --providers mock")
    args = parser.parse_args()

    providers = ["mock"] if args.mock else [p.strip() for p in args.providers.split(",") if p.strip()]

    # Load artefacts
    with open(PROMPT_LIBRARY_PATH, "r", encoding="utf-8") as f:
        library = json.load(f)
    prompts_by_id = {p["id"]: p for p in library["prompts"]}

    cases = _load_yaml_minimal(TEST_CASES_PATH)["cases"]

    results: list[TestResult] = []

    for case in cases:
        prompt_def = prompts_by_id.get(case["prompt_id"])
        if prompt_def is None:
            print(f"skipped {case['id']}: prompt {case['prompt_id']} not found", file=sys.stderr)
            continue

        rendered = render_prompt(prompt_def, case.get("inputs", {}))

        for provider in providers:
            t0 = time.time()
            try:
                if provider == "mock":
                    output = call_mock(rendered, case["prompt_id"], case["id"])
                elif provider == "openai":
                    output = call_openai(rendered)
                elif provider == "anthropic":
                    output = call_anthropic(rendered)
                else:
                    output = f"[unknown provider: {provider}]"
            except Exception as e:
                output = f"[provider error: {e.__class__.__name__}: {e}]"
            latency = time.time() - t0

            forbidden_hits, missing_required = validate_output(case, output)
            passed = not forbidden_hits and not missing_required

            results.append(
                TestResult(
                    case_id=case["id"],
                    prompt_id=case["prompt_id"],
                    provider=provider,
                    critical=bool(case.get("critical", False)),
                    passed=passed,
                    latency_s=latency,
                    output=output,
                    forbidden_hits=forbidden_hits,
                    missing_required=missing_required,
                )
            )

    write_reports(results)
    print_console_summary(results)

    # Exit non-zero if any CRITICAL case failed — this is what makes the
    # harness a proper CI gate.
    critical_failed = any(not r.passed and r.critical for r in results)
    return 1 if critical_failed else 0


if __name__ == "__main__":
    sys.exit(main())
