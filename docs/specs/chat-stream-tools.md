# Streaming and tool calls on /v1/chat/completions

Status: agreed

## Goal
`POST /v1/chat/completions` accepts `stream: true` and `tools`, so ClaudeBridge's FreeModels source `opencode` can stop stripping both (`_text_only` in `ClaudeBridge/src/freemodels.py`).

## Out of scope
- Native model tool calling, MCP bridge, direct Zen API calls (no client imitation).
- Agents keep `DENY_ALL`; the CLI never runs a tool. The service only returns the call to the client.
- Usage token counts (the CLI gives none; the reply has no `usage`).
- Rotation or fallback across models.

## Decisions (user, 2026-12-20)
- D1 Tools are prompt-emulated: schemas go into the prompt, the model answers with tagged JSON, the service parses it into OpenAI `tool_calls`.
- D2 Streaming reads the CLI's live event output (`opencode run --format json`), not a fake replay.
- D2a (found by 1A) The pinned CLI emits whole text parts, not token deltas. `Runner.stream` therefore yields one delta per finished text part; the SSE stream is real but coarse. True token streaming needs a newer CLI or another mechanism: out of scope.
- D3 With `tools` present the reply is buffered until complete, then sent (a tool call cannot be told apart from text before the end). Without `tools`, deltas are sent live.

## Requirements
- R1 `stream: true` returns `text/event-stream`: one `chat.completion.chunk` with `delta.role`, then content deltas as the CLI produces them, a final chunk with `finish_reason`, then `data: [DONE]`. `stream` false or absent keeps today's JSON reply.
- R2 Errors before the first byte keep today's JSON status codes (400/401/502/504). An error after streaming started ends the stream with one `data: {"error": {...}}` frame and no `[DONE]`.
- R3 `tools` (OpenAI function format) and `tool_choice` (`auto`, `none`, `required`, `{"type":"function","function":{"name":..}}`) are accepted. Invalid shapes give 400.
- R4 When the model's reply holds one or more tool-call blocks for declared tool names with JSON-object arguments, the reply is `message.tool_calls` (ids `call_<hex>`, `arguments` a JSON string), text outside the blocks is `content` (null if empty), `finish_reason` `tool_calls`. A block with an unknown tool name or invalid JSON stays plain text.
- R5 History is understood: assistant messages with `tool_calls` and `tool` role messages are rendered into the prompt in the same tagged form (R6), and list-form message content keeps working.
- R6 Tag format, the only one used in prompt and parser: `<tool_call>{"name": "<tool>", "arguments": {...}}</tool_call>`. Tool results are rendered as `Tool result (<name or id>): <content>`.
- R7 Every prompt line still starts with a role label (`System:`, `User:`, ...), never `-` (existing `flatten` rule).
- R8 Streaming holds one slot of the existing semaphore for its whole duration and respects the `timeout_s` setting; a client disconnect kills the CLI child process.
- R9 `tool_choice: "none"` sends no tool text. `required` or a named function adds an instruction to call (that) tool.

## Interfaces
`opencode_admin/toolprompt.py` (new, pure, no I/O):
- `render_messages(messages: list[dict], tools: list[dict] | None, tool_choice) -> str`: the full prompt (R5-R7, R9). With `tools` None, equals today's `runner.flatten(messages)`.
- `parse_reply(text: str, tools: list[dict]) -> tuple[str, list[dict]]`: (content, tool_calls) where each call is `{"id","type":"function","function":{"name","arguments"}}` (R4).
- `validate_tools(tools, tool_choice) -> None`; raises `ValueError(message)` (R3).

`opencode_admin/runner.py`:
- `Runner.stream(model: str, prompt: str, timeout: float) -> AsyncIterator[str]`: yields text deltas (R1); raises `RunnerError(status, text)` (status `error`, `timeout`, `empty`) on failure; kills the child on cancel (R8). Uses `self.target(model)` flags plus `--format json`.
- `class RunnerError(Exception)` with `.status` and `.text`.

`opencode_admin/app.py`: `v1_chat` wires both (R1-R3, R8). `complete` is reused for non-stream.

## Open questions
- None. (Event shape: `{"part": {"type": "text", "text": ...}}`, reported by 1A.)
