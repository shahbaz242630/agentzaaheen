"""One OpenAI-compatible interface to the models (local by default, ADR-023).

What it does (so far):
    :class:`FactChat` answers a dashboard question from the facts on screen
    with one model (F05). It may be given read-only tools from a closed list
    and a short skill catalogue (F06, ADR-027/029): the model asks for a tool
    with a plain-text block (``tools``), at most a few times, and every result
    goes back tagged trusted or untrusted. Its answer is text plus the list of
    tools it used.

    The model map (F10, ADR-033): :class:`ModelGate` clears every model call
    first. A role may use only models at or below its pack's level; a cloud
    call is refused if any prompt part is customer data or looks like it,
    and must fit under its use's monthly cap and the USD 180 total
    (:class:`SpendLedger`). Costs come from the API's token counts and the
    pinned price table (``model_map``). The customer-data check also refuses
    any of our own customers' names (``KnownNames``), and fails closed with no
    name list. :class:`CloudAsk` is the only way to Claude: it clears the call,
    sends it through ``core.net.ClaudeClient`` (given as a ``ClaudeDoor``) and
    records its cost; a refused or failed call is never answered by a weaker model.

Public interface:
    ``FactChat``, ``ChatReply``, ``ChatModel``, ``MAX_ANSWER_CHARS``, ``Tool``, ``SYSTEM_PROMPT``,
    ``build_messages``, ``catalogue``; ``ModelGate``, ``Clearance``,
    ``Refusal``, ``PromptPart``, ``SpendLedger``, ``SpendBook``, ``MemoryBook``, ``StoreBook``,
    ``Use``, ``month_bounds``, ``Usage``, ``MODELS``, ``CAPS_USD``, ``TOTAL_STOP_USD``; ``KnownNames``,
    ``NamePrint``, ``PrintKind``, ``Printer``, ``prints_of``, ``names_a_service``,
    ``NameSource``, ``FixedNames``, ``StoreNames``, ``KeyedPrinter``, ``part_from``;
    ``NameKey``, ``HeldNames`` (the key in use now, swapped without a restart, G24);
    ``CloudAsk``, ``ClaudeDoor``, ``Answer``; ``HostedAsk``, ``Hosted``, ``LevelHosts``, ``DoorReply``,
    ``ModelEntry``, ``Price`` (a level's own host, ADR-046 slice 6); ``MissBook``, ``MemoryMisses``,
    ``StoreMisses`` (runs that did not run, for the briefing); ``GatedCloudModel``, ``key_in_text``,
    ``CLAUDE_CHAT``, ``GPT_CHAT`` (the chat on Claude or GPT with the owner's key, V1-REVIEW item 7).

How to test:
    ``uv run pytest tests/unit/test_llm_chat.py tests/unit/test_llm_tools.py`` (a fake model; no server).
    ``uv run pytest tests/unit/test_model_map.py tests/unit/test_model_gate.py``
    ``uv run pytest tests/unit/test_cloud_check.py tests/unit/test_cloud_ask.py``.

Must never:
    Give a model a tool that acts, or a tool or argument outside the closed
    lists (actions are proposals, ADR-021 aside); pass untrusted text to a
    model without the untrusted tag; send customer data to a cloud model;
    talk HTTP itself (the model is reached only through ``core.net``).
"""

from agentzaaheen.core.llm_gateway.ask import (
    Answer,
    ClaudeDoor,
    CloudAsk,
    DoorReply,
    Hosted,
    HostedAsk,
    LevelHosts,
    MemoryMisses,
    MissBook,
    StoreMisses,
)
from agentzaaheen.core.llm_gateway.chat import (
    MAX_ANSWER_CHARS,
    SYSTEM_PROMPT,
    ChatModel,
    ChatReply,
    Exchange,
    FactChat,
    Inspect,
    SteadyFacts,
    build_messages,
    remembered,
)
from agentzaaheen.core.llm_gateway.cloud_chat import CLAUDE_CHAT, GPT_CHAT, GatedCloudModel, key_in_text
from agentzaaheen.core.llm_gateway.cloud_check import (
    Found,
    KnownNames,
    NamePrint,
    Printer,
    PrintKind,
    PromptPart,
    customer_details_in,
    names_a_service,
    part_from,
    prints_of,
)
from agentzaaheen.core.llm_gateway.model_map import MODELS, ModelEntry, Price, Usage
from agentzaaheen.core.llm_gateway.report import ThinkingEstimate, claude_lines, thinking_estimate
from agentzaaheen.core.llm_gateway.route import (
    Clearance,
    FixedNames,
    HeldNames,
    KeyedPrinter,
    ModelGate,
    NameKey,
    NameSource,
    Refusal,
    StoreNames,
)
from agentzaaheen.core.llm_gateway.spend import (
    CAPS_USD,
    TOTAL_STOP_USD,
    MemoryBook,
    SpendBook,
    SpendLedger,
    StoreBook,
    Use,
    month_bounds,
)
from agentzaaheen.core.llm_gateway.tools import Tool, ToolCall, catalogue

__all__ = [
    "CAPS_USD",
    "CLAUDE_CHAT",
    "GPT_CHAT",
    "MAX_ANSWER_CHARS",
    "MODELS",
    "SYSTEM_PROMPT",
    "TOTAL_STOP_USD",
    "Answer",
    "ChatModel",
    "ChatReply",
    "ClaudeDoor",
    "Clearance",
    "CloudAsk",
    "DoorReply",
    "Exchange",
    "FactChat",
    "FixedNames",
    "Found",
    "GatedCloudModel",
    "HeldNames",
    "Hosted",
    "HostedAsk",
    "Inspect",
    "KeyedPrinter",
    "KnownNames",
    "LevelHosts",
    "MemoryBook",
    "MemoryMisses",
    "MissBook",
    "ModelEntry",
    "ModelGate",
    "NameKey",
    "NamePrint",
    "NameSource",
    "Price",
    "PrintKind",
    "Printer",
    "PromptPart",
    "Refusal",
    "SpendBook",
    "SpendLedger",
    "SteadyFacts",
    "StoreBook",
    "StoreMisses",
    "StoreNames",
    "ThinkingEstimate",
    "Tool",
    "ToolCall",
    "Usage",
    "Use",
    "build_messages",
    "catalogue",
    "claude_lines",
    "customer_details_in",
    "key_in_text",
    "month_bounds",
    "names_a_service",
    "part_from",
    "prints_of",
    "remembered",
    "thinking_estimate",
]
