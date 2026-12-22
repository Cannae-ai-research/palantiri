"""Live on any chat provider Palantiri offers for typed tasks (Anthropic, AWS
Bedrock, OpenRouter, DeepSeek, Vercel AI Gateway), turn by turn.

It is :class:`AudioChatLive` with the model call swapped: the user's words are
written down first (Whisper on this Mac when downloaded, else a cloud
transcriber), the conversation and the newest screen go to the provider through
Palantiri's own adapters (palantiri.models.providers) with Live's tools, and the
reply comes back as text and tool calls. The listening, the tool loop and the
events are AudioChatLive's.
"""

from __future__ import annotations

import base64
import json
from typing import Any

from palantiri.live.audiochat import AudioChatLive
from palantiri.models.types import ImageBlock, Message, ModelRequest, TextBlock, ToolResultBlock, ToolSpec, ToolUseBlock

#: Providers Live runs this way: "<provider>:<model>" Live model ids.
PROVIDERS = ("anthropic", "bedrock", "openrouter", "deepseek", "vercel")
#: Providers whose models do not read images (DeepSeek's chat API).
BLIND = ("deepseek",)
#: Room for a short spoken answer and a few tool calls.
MAX_TOKENS = 1024


def is_provider_live(model: str) -> bool:
    provider, sep, rest = model.partition(":")
    return bool(sep and rest) and provider in PROVIDERS


class ProviderChatLive(AudioChatLive):
    """Live through a provider adapter (no audio in or out: words are written down)."""

    def __init__(self, spec: str, *, transcriber, voice: str = "marin", speak: bool = True, silence_ms: int = 600,
                 adapter=None):
        from palantiri.models.planner import PlannerModel

        self.planner = PlannerModel(spec)
        provider, model = self.planner.provider_id, self.planner.model
        super().__init__(model, base_url="http://unused.invalid", headers={}, voice=voice, speak=speak,
                         silence_ms=silence_ms, transcriber=transcriber)
        self._audio_out = False                  # written replies: these models do not speak
        self.sees = provider not in BLIND
        self.provider = provider
        self.name = f"{provider}:{model}"
        self.coordinate_space = self.planner.coordinate_space
        self._adapter = adapter

    def check(self) -> None:
        """Raises MissingKey when the provider's key is not saved."""
        self.planner.check_key()

    # -- the model call ------------------------------------------------------------------

    async def _call(self) -> dict[str, Any]:
        if self._adapter is None:
            self._adapter = self.planner._get_adapter()
        response = await self._adapter.complete(self.request())
        text, calls = [], []
        for block in response.message.content:
            if isinstance(block, TextBlock):
                text.append(block.text)
            elif isinstance(block, ToolUseBlock):
                calls.append({"id": block.id, "type": "function",
                              "function": {"name": block.name, "arguments": json.dumps(block.input)}})
        return {"content": "".join(text).strip() or None, **({"tool_calls": calls} if calls else {})}

    def _turns(self) -> list[Message]:
        msgs = to_messages(self._messages()[1:])           # [0] is the system message
        if not self.sees:
            for m in msgs:
                m.content = [b for b in m.content if not isinstance(b, ImageBlock)] or [TextBlock(text="(screen)")]
        return msgs

    def request(self) -> ModelRequest:
        req = ModelRequest(
            model=self.model,
            system=[TextBlock(text=self.instructions, cache=True)] if self.instructions else "",
            messages=self._turns(),
            tools=[ToolSpec(name=t["function"]["name"], description=t["function"]["description"],
                            input_schema=t["function"]["parameters"]) for t in self.tools],
            max_tokens=MAX_TOKENS,
            prompt_cache=True,
        )
        # Live answers fast: the least reasoning each provider allows.
        if self.provider in ("openai", "azure", "foundry"):
            req.reasoning_effort = "minimal"
        if self.provider == "openrouter":
            req.extra = {"reasoning": {"enabled": False}}
        elif self.provider == "deepseek":
            req.extra = {"thinking": {"type": "disabled"}}
        return req


async def transcriber(config=None):
    """Speech to text for these models: Whisper on this Mac when downloaded, else the
    cloud transcriber Live uses for any chat model. None when there is neither."""
    from palantiri.voice import endpoint as E
    from palantiri.voice.stt import WhisperSmallSTT

    if WhisperSmallSTT.available():
        return WhisperSmallSTT()
    cep = E.chat_endpoint(config)
    if cep is None:
        key = E.openai_key(config)
        if not key:
            return None
        cep = E.Endpoint("openai", E.openai_base(config), "", {"Authorization": f"Bearer {key}"})
    return await E.live_transcriber(cep, config)


NO_TRANSCRIBER = ("Live with this model needs speech to text. Download Whisper in Settings › Voice, "
                  "or add an OpenAI key in Settings › Models.")


def to_messages(chat: list[dict[str, Any]]) -> list[Message]:
    """AudioChatLive's history (Chat Completions shape) as the adapters' messages:
    tool results become user turns, consecutive turns of one role are merged, and
    the conversation starts with a user turn that is not a tool result."""
    out: list[Message] = []
    # A history cut at 40 entries may start mid-exchange: begin at the first user turn.
    start = next((i for i, m in enumerate(chat) if m.get("role") == "user"), len(chat))
    chat = chat[start:]

    def add(role: str, blocks: list) -> None:
        if not blocks:
            return
        if out and out[-1].role == role:
            out[-1].content.extend(blocks)
        else:
            out.append(Message(role=role, content=blocks))

    for m in chat:
        role = m.get("role")
        if role == "user":
            add("user", _user_blocks(m.get("content")))
        elif role == "assistant":
            blocks: list = []
            if m.get("content"):
                blocks.append(TextBlock(text=str(m["content"])))
            for c in m.get("tool_calls") or []:
                fn = c.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    args = {}
                blocks.append(ToolUseBlock(id=c.get("id", ""), name=fn.get("name", ""),
                                           input=args if isinstance(args, dict) else {}))
            add("assistant", blocks)
        elif role == "tool":
            add("user", [ToolResultBlock(tool_use_id=m.get("tool_call_id", ""),
                                         content=[TextBlock(text=str(m.get("content") or ""))])])
    # A history cut at 40 entries may start mid-exchange: drop until a plain user turn.
    while out and (out[0].role != "user" or any(isinstance(b, ToolResultBlock) for b in out[0].content)):
        out.pop(0)
    # Tool calls whose results were cut off are not replayed either.
    answered = {b.tool_use_id for m in out for b in m.content if isinstance(b, ToolResultBlock)}
    for m in out:
        if m.role == "assistant":
            m.content = [b for b in m.content if not isinstance(b, ToolUseBlock) or b.id in answered] \
                or [TextBlock(text="(done)")]
    return out


def _user_blocks(content: Any) -> list:
    if isinstance(content, str):
        return [TextBlock(text=content)] if content else []
    blocks: list = []
    for p in content or []:
        if p.get("type") == "text" and p.get("text"):
            blocks.append(TextBlock(text=p["text"]))
        elif p.get("type") == "image_url":
            url = str((p.get("image_url") or {}).get("url") or "")
            if url.startswith("data:") and ";base64," in url:
                media, data = url[5:].split(";base64,", 1)
                blocks.append(ImageBlock(media_type=media or "image/jpeg", data=data))
        elif p.get("type") == "input_audio":
            blocks.append(TextBlock(text="(a spoken request)"))
    return blocks


def jpeg_block(jpeg: bytes) -> ImageBlock:
    return ImageBlock(media_type="image/jpeg", data=base64.b64encode(jpeg).decode())
