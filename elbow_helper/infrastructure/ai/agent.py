"""Provider-neutral contracts for multi-round tool-assisted generation."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from typing import Mapping
from typing import Protocol
from typing import Sequence


@dataclass(frozen=True, slots=True)
class AgentImage:
    mime_type: str
    data: bytes
    label: str
    source_url: str | None = None


@dataclass(frozen=True, slots=True)
class AgentToolDefinition:
    """A callable capability described to a text-generation provider."""

    name: str
    description: str
    parameters: Mapping[str, Any]
    usage_note: str = ""


@dataclass(frozen=True, slots=True)
class AgentToolCall:
    """One tool invocation requested by the model."""

    call_id: str
    name: str
    arguments: str


@dataclass(frozen=True, slots=True)
class AgentToolResult:
    """Result returned to the model for one requested tool invocation."""

    call_id: str
    content: str
    images: tuple[AgentImage, ...] = ()


@dataclass(frozen=True, slots=True)
class AgentUsage:
    """Provider-reported token usage; None means unreported, not free."""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    prompt_cache_hit_tokens: int | None = None
    prompt_cache_miss_tokens: int | None = None


class AgentReasoningEffort(StrEnum):
    """Provider-neutral reasoning budget for one agent generation."""

    NONE = "none"
    LOW = "low"
    HIGH = "high"
    MAX = "max"


@dataclass(frozen=True, slots=True)
class AgentStep:
    """One model response, either requesting tools or completing the answer."""

    content: str
    tool_calls: tuple[AgentToolCall, ...]
    usage: AgentUsage
    provider_request_id: str | None = None
    model_identity: str | None = None
    provider_duration_ms: int | None = None
    output_limit_reached: bool = False


class AgentSession(Protocol):
    """A provider-owned conversation that preserves tool-call continuation state."""

    @property
    def context_window_tokens(self) -> int | None: ...

    def replace_tools(self, tools: Sequence[AgentToolDefinition]) -> None: ...

    async def advance(
        self,
        tool_results: Sequence[AgentToolResult] = (),
        *,
        allow_tools: bool = True,
        reasoning_effort: AgentReasoningEffort = AgentReasoningEffort.HIGH,
        max_output_tokens: int | None = None,
        continuation_instruction: str | None = None,
        timeout_seconds: float | None = None,
    ) -> AgentStep: ...


class AgentModel(Protocol):
    """Contract consumed by features that need multi-round tool use."""

    @property
    def configured(self) -> bool: ...

    @property
    def supports_images(self) -> bool: ...

    async def transcribe_audio(self, data: bytes) -> tuple[str, int]:
        """Return the transcript and duration in milliseconds for one PCM WAV clip."""
        ...

    def create_agent_session(
        self,
        *,
        system_prompt: str,
        prompt: str,
        tools: Sequence[AgentToolDefinition],
        max_output_tokens: int | None = None,
        images: Sequence[AgentImage] = (),
        image_failure_fallback: bool = True,
        prior_messages: Sequence[Mapping[str, Any]] = (),
        sent_reasoning_effort: str | None = None,
        prompt_cache_key: str | None = None,
    ) -> AgentSession | None: ...
