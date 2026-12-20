# TODO

- Support `stream: true` and tool calls on `/v1/chat/completions` (needs agents that allow tools without letting a prompt read `/data`). ClaudeBridge's FreeModels source `opencode` strips both today (`_text_only` in `ClaudeBridge/src/freemodels.py`); remove that adapter when this lands.
