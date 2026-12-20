"""Pure helpers that render tool-calling prompts and parse tool calls out of a reply.

The prompt format matches the OpenCode CLI's expectations.  The parser turns
tagged <tool_call> blocks back into OpenAI-style tool_calls so the service can
return them to the client.
"""
import json
import re
import secrets

_TOOL_OPEN = "<tool_call>"
_TOOL_CLOSE = "</tool_call>"


def _reject_constant(value: str):
    raise ValueError(f"invalid JSON constant: {value}")


def _content_to_text(content) -> str:
    """Flatten a message-content value (str, list of dicts, or anything else) to text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, dict):
                parts.append(p.get("text", ""))
            elif p is not None:
                parts.append(str(p))
        return "".join(parts)
    return str(content)


def _flatten_messages(messages: list[dict]) -> list[str]:
    """Mirror runner.flatten: every line starts with a role label, never '-'."""
    out = []
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        out.append(f"{str(m.get('role', 'user')).capitalize()}: {content}")
    return out


def _tool_result_label(m: dict) -> str:
    """R6: tool-role messages are rendered as 'Tool result (<name or id>): <content>'."""
    name = m.get("name") or m.get("tool_call_id") or "tool"
    content = _content_to_text(m.get("content", ""))
    return f"Tool result ({name}): {content}"


def _assistant_tool_call_block(m: dict) -> str:
    """Render an assistant message that carries tool_calls in the tagged form."""
    text = _content_to_text(m.get("content", ""))
    parts = []
    if text:
        parts.append(text)
    for tc in m.get("tool_calls") or []:
        fn = tc.get("function", {})
        name = fn.get("name", "unknown")
        args = fn.get("arguments", "{}")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (json.JSONDecodeError, TypeError):
                pass
        block = json.dumps({"name": name, "arguments": args}, ensure_ascii=False)
        parts.append(f"<tool_call>{block}</tool_call>")
    return "\n".join(f"Assistant: {line}" for part in parts for line in part.split("\n"))


def _tools_block(tools: list[dict], tool_choice=None) -> str:
    """The system block declaring tools, one line, so it never starts with '-' (R7)."""
    declared = []
    for t in tools:
        fn = t.get("function", {})
        entry = {"name": fn.get("name", "unknown")}
        if fn.get("description"):
            entry["description"] = fn["description"]
        if fn.get("parameters"):
            entry["parameters"] = fn["parameters"]
        declared.append(entry)
    rule = ""
    if tool_choice == "required":
        rule = "Call at least one tool before answering."
    elif isinstance(tool_choice, dict):
        fn_name = tool_choice.get("function", {}).get("name")
        if fn_name:
            rule = f"Call the tool '{fn_name}' before answering."
        else:
            raise ValueError("tool_choice name must be a non-empty string")
    elif tool_choice not in ("auto", None):
        raise ValueError(f"invalid tool_choice: {tool_choice!r}")
    return ("System: Available tools. To call a tool, use one block per call in this exact format: "
            '<tool_call>{"name":"tool_name","arguments":{}}</tool_call>. '
            f"Tools: {json.dumps(declared, ensure_ascii=False)}. {rule}").rstrip()


def validate_tools(tools, tool_choice) -> None:
    """Raise ValueError early on malformed tools or tool_choice (spec R3)."""
    seen = set()
    if tools is not None:
        if not isinstance(tools, list):
            raise ValueError("tools must be a list")
        for t in tools:
            if not isinstance(t, dict):
                raise ValueError(f"each tool must be a dict, got {type(t).__name__}")
            if t.get("type") != "function":
                raise ValueError(f"tool type must be 'function', got {t.get('type')!r}")
            fn = t.get("function")
            if not isinstance(fn, dict):
                raise ValueError("tool 'function' field must be a dict")
            name = fn.get("name")
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
                raise ValueError(f"invalid tool function name: {name!r}")
            if "description" in fn and not isinstance(fn["description"], str):
                raise ValueError("tool 'function.description' must be a string")
            if "parameters" in fn and not isinstance(fn["parameters"], dict):
                raise ValueError("tool 'function.parameters' must be an object")
            if "strict" in fn and fn["strict"] is not None and not isinstance(fn["strict"], bool):
                raise ValueError("tool 'function.strict' must be a boolean or null")
            if name in seen:
                raise ValueError(f"duplicate tool name: {name!r}")
            seen.add(name)

    if tool_choice is None or tool_choice in ("auto", "none"):
        return
    if tool_choice == "required":
        if not seen:
            raise ValueError("tool_choice 'required' needs at least one tool")
        return
    if isinstance(tool_choice, dict) and tool_choice.get("type") == "function":
        fn = tool_choice.get("function")
        if isinstance(fn, dict) and isinstance(fn.get("name"), str) and fn["name"] in seen:
            return
    raise ValueError("tool_choice must be 'auto', 'none', 'required', or name a declared function")


def render_messages(messages: list[dict], tools: list[dict] | None, tool_choice) -> str:
    """Build the full prompt string for the CLI.

    With tools=None the result equals runner.flatten(messages).
    With tools present a system block is prepended describing each tool and
    the tool_choice rule (R9).
    """
    validate_tools(tools, tool_choice)

    lines = _flatten_messages(messages)
    if tools is None:
        return "\n\n".join(lines)

    # Replace tool-role and assistant-with-tool_calls lines with their tagged forms
    rendered = []
    for i, m in enumerate(messages):
        role = m.get("role")
        if role == "tool":
            rendered.append(_tool_result_label(m).replace("\n", "\nTool: "))
        elif role == "assistant" and m.get("tool_calls"):
            rendered.append(_assistant_tool_call_block(m))
        else:
            label = str(m.get("role", "user")).capitalize()
            rendered.append(lines[i].replace("\n", f"\n{label}: "))

    if tools and tool_choice != "none":
        parts = [_tools_block(tools, tool_choice)] + rendered
    else:
        parts = rendered

    return "\n\n".join(parts)


def parse_reply(text: str, tools: list[dict]) -> tuple[str, list[dict]]:
    """Split valid tagged tool calls from text, leaving invalid blocks untouched."""
    valid_names = set()
    for tool in tools or []:
        if isinstance(tool, dict) and isinstance(tool.get("function"), dict):
            name = tool["function"].get("name")
            if isinstance(name, str):
                valid_names.add(name)
    decoder = json.JSONDecoder(parse_constant=_reject_constant)
    content_parts: list[str] = []
    tool_calls: list[dict] = []
    last = pos = 0

    while (start := text.find(_TOOL_OPEN, pos)) >= 0:
        json_start = start + len(_TOOL_OPEN)
        while json_start < len(text) and text[json_start].isspace():
            json_start += 1
        try:
            block, end = decoder.raw_decode(text, json_start)
            while end < len(text) and text[end].isspace():
                end += 1
            if not text.startswith(_TOOL_CLOSE, end):
                raise ValueError("missing tool call closing tag")
            end += len(_TOOL_CLOSE)
        except (ValueError, RecursionError):
            close = text.find(_TOOL_CLOSE, json_start)
            if close < 0:
                break
            pos = close + len(_TOOL_CLOSE)
            continue

        assert text[end - len(_TOOL_CLOSE):end] == _TOOL_CLOSE
        pos = end
        if not isinstance(block, dict):
            continue
        name, args = block.get("name"), block.get("arguments")
        if not isinstance(name, str) or name not in valid_names or not isinstance(args, dict):
            continue
        try:
            arguments = json.dumps(args, ensure_ascii=False, allow_nan=False)
        except (ValueError, RecursionError):
            continue
        content_parts.append(text[last:start])
        tool_calls.append({
            "id": "call_" + secrets.token_hex(8),
            "type": "function",
            "function": {"name": name, "arguments": arguments},
        })
        last = end

    content_parts.append(text[last:])
    return "".join(content_parts), tool_calls
