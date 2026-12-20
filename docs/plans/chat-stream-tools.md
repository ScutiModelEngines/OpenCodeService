# Plan: streaming and tool calls

Spec: `docs/specs/chat-stream-tools.md`. Planner owns tests (`tests/test_core.py` additions) and README.

## Wave 1 (parallel, no shared files)
- 1A `opencode_admin/runner.py`: `RunnerError`, `Runner.stream`. Covers R1 (source), R8. Needs the real CLI to verify events.
- 1B `opencode_admin/toolprompt.py` (new): `render_messages`, `parse_reply`, `validate_tools`. Covers R3-R7, R9. Pure; no import from runner.
- review 1.

## Wave 2 (after review 1)
- 2A `opencode_admin/app.py`: `v1_chat` for stream, tools, errors. Covers R1-R4, R8. Imports 1A and 1B (on disk by then). `runner.flatten` stays for the Playground.
- review 2.

## After
Planner: tests, README, then ClaudeBridge follow-up (drop `_text_only` for `opencode`, in its own work).
