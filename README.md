# Aurix AI QA

A compact, production-shaped test harness for LLM-powered features in a digital-gold fintech. Built as a one-day technical evaluation for the Hopn AI Tester / Automation track.

**Author:** Jayavanan Ramesh — M.Sc. Industrial AI, Hochschule Albstadt-Sigmaringen
**Reviewer:** Prof. Dr. Ahmed Ebada

## What's in this repo

```
aurix-ai-qa/
├── README.md                          (you are here)
├── requirements.txt                   Python deps
├── .env.example                       template for API keys
├── .gitignore                         keeps secrets and junk out of git
├── test_cases.yaml                    declarative test cases
│
├── submission/
│   ├── Aurix_AI_QA_Submission.md      the written submission
│   └── Aurix_AI_QA_Submission.pdf     same, as PDF
│
├── prompts/
│   └── aurix_prompt_library.json      7 parameterised prompts w/ guardrails
│
├── scripts/
│   └── prompt_tester.py               the test harness (runnable)
│
└── test_results/                      written by the harness
    ├── report.json
    ├── report.csv
    └── report.md
```

## Quick start (zero dependencies, no API keys)

```bash
git clone https://github.com/<your-username>/aurix-ai-qa.git
cd aurix-ai-qa
python3 scripts/prompt_tester.py --mock
```

You should see 8 cases pass and 1 intentional critical failure (`refund_status_card_slow`) caught by the forbidden-phrase validator. That failure is there on purpose — it proves the QA gate actually works.

## Real LLM runs

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # then paste your keys

# pick one or both
python3 scripts/prompt_tester.py --providers openai
python3 scripts/prompt_tester.py --providers openai,anthropic
```

Full walkthrough for macOS (from "I've never installed Python" to "my repo is live on GitHub") is in `docs/SETUP_GUIDE_MACBOOK.md`.

## What the harness does

1. Loads `prompts/aurix_prompt_library.json`.
2. Loads `test_cases.yaml`.
3. Renders every prompt with its case inputs.
4. Calls one or more providers (`mock`, `openai`, `anthropic`).
5. Runs a validator stack: forbidden phrases + required phrases + schema.
6. Writes `report.json`, `report.csv`, `report.md` to `test_results/`.
7. **Exits with code 1 if any CRITICAL case failed** — ready for CI.

## Reading the submission

The written submission lives in `submission/`. Parts 1-5 of the task map directly to sections inside that file.

| Task part | Location |
|---|---|
| Part 1 — LLM testing & evaluation | `submission/Aurix_AI_QA_Submission.md` §1 |
| Part 2 — Prompt library | §2 + `prompts/aurix_prompt_library.json` |
| Part 3 — Failure & risk analysis | §3 |
| Part 4 — Automation workflow | §4 |
| Part 5 — Python script | §5 + `scripts/prompt_tester.py` |

## License

MIT.
