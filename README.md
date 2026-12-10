# Night Watch - Real-Time Fraud Decision Engine

FastAPI service implementing Byte City Bank's Night Watch fraud decision engine.

## Architecture
- **Validator & Sequencer (`app/validator.py`, `app/sequencer.py`)**: Strict schema/type validation, SHA-256 payload fingerprinting (ignoring `received_at`), per-session sequential pump with out-of-order buffering and gap-timeout recovery.
- **Deterministic Data & Ledger Layer (`app/time_utils.py`, `app/features.py`, `app/ledger.py`)**: Asia/Dhaka (`UTC+6`) time bucketing, all 49 sliding-window features, all 8 built-in facts, and full hold-capacity / freeze / internal-transfer / analyst-verdict accounting.
- **Rule Engine & Processor (`app/rule_engine.py`, `app/processor.py`)**: Priority + ID ordered evaluation, strict JSON type & missing-fact semantics, strictest-decision conflict resolution (`DECLINE > HOLD > APPROVE`) with winning-decision reason codes.
- **English-to-AST Compiler (`app/compiler_prompt.py`, `app/compiler.py`)**: Background async compilation on `SESSION_START` and `RULES_UPDATE` with SHA-256 rule caching, AST linting + retry, generation-guarded updates, and deterministic fallback.

## Running Locally
    pip install -r requirements.txt
    export LLM_PROVIDER=gemini
    export LLM_MODEL=gemini-3-flash-preview
    export LLM_API_KEY=<your-key>
    uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1

## Testing
    python -m pytest tests/test_phase1.py tests/test_phase2.py tests/test_night0_replay.py -q
    python scripts/replay_live.py https://<your-deployed-url>

## AI Tool Disclosure
AI coding assistants (Gemini, Claude, and DeepSeek) were used during development for architecture planning, code generation, and test debugging. At runtime, the service uses the Gemini API (`gemini-3-flash-preview` with `gemini-3.5-flash-lite` fallback) exclusively to compile natural-language rules on `SESSION_START` and `RULES_UPDATE`.
