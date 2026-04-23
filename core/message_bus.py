"""
Inter-agent messaging system.

Agents communicate through typed messages on a shared bus.  The bus
supports both synchronous dispatch (for pipeline ordering) and async
pub/sub (for event-driven feedback loops like the Auditor triggering
a re-scan).
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable, Coroutine

from pydantic import BaseModel, Field
import structlog

logger = structlog.get_logger(__name__)


class MessageType(str, Enum):
    """Categories of inter-agent messages."""
    # Pipeline data flow
    DISCOVERY_RESULT = "discovery_result"
    PARSED_DATA = "parsed_data"
    ENERGY_DATA = "energy_data"
    INFERENCE_RESULT = "inference_result"
    AUDIT_RESULT = "audit_result"

    # Control flow
    PIPELINE_START = "pipeline_start"
    PIPELINE_COMPLETE = "pipeline_complete"
    RETRY_REQUESTED = "retry_requested"
    AGENT_ERROR = "agent_error"

    # Feedback loops
    LOW_CONFIDENCE = "low_confidence"
    ANOMALY_DETECTED = "anomaly_detected"
    DATA_CONFLICT = "data_conflict"
    GREENWASHING_FLAG = "greenwashing_flag"


class Message(BaseModel):
    """A typed message passed between agents."""

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    type: MessageType
    source_agent: str
    target_agent: str | None = None  # None = broadcast
    payload: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    correlation_id: str | None = None  # Links related messages in a pipeline run
    priority: int = 0  # Higher = more urgent

    class Config:
        use_enum_values = True


# Type alias for message handlers
MessageHandler = Callable[[Message], Coroutine[Any, Any, None]]


class MessageBus:
    """
    Central message bus for inter-agent communication.

    Supports:
    - Topic-based subscriptions (by MessageType)
    - Direct agent-to-agent messages
    - Broadcast messages
    - Message history for audit trails
    """

    def __init__(self, max_history: int = 1000):
        self._subscribers: dict[MessageType, list[MessageHandler]] = {}
        self._agent_handlers: dict[str, MessageHandler] = {}
        self._history: list[Message] = []
        self._max_history = max_history
        self._lock = asyncio.Lock()

    def subscribe(self, message_type: MessageType, handler: MessageHandler) -> None:
        """Subscribe a handler to a message type."""
        if message_type not in self._subscribers:
            self._subscribers[message_type] = []
        self._subscribers[message_type].append(handler)
        logger.debug("subscription_added", message_type=message_type.value)

    def register_agent(self, agent_name: str, handler: MessageHandler) -> None:
        """Register an agent's direct message handler."""
        self._agent_handlers[agent_name] = handler
        logger.debug("agent_registered", agent=agent_name)

    async def publish(self, message: Message) -> None:
        """Publish a message to all relevant subscribers."""
        async with self._lock:
            self._history.append(message)
            if len(self._history) > self._max_history:
                self._history = self._history[-self._max_history:]

        logger.info(
            "message_published",
            type=message.type,
            source=message.source_agent,
            target=message.target_agent,
            correlation_id=message.correlation_id,
        )

        tasks = []

        # Topic-based subscribers
        msg_type = MessageType(message.type) if isinstance(message.type, str) else message.type
        if msg_type in self._subscribers:
            for handler in self._subscribers[msg_type]:
                tasks.append(asyncio.create_task(handler(message)))

        # Direct target
        if message.target_agent and message.target_agent in self._agent_handlers:
            tasks.append(
                asyncio.create_task(
                    self._agent_handlers[message.target_agent](message)
                )
            )

        # Execute all handlers concurrently
        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for i, result in enumerate(results):
                if isinstance(result, Exception):
                    logger.error(
                        "handler_failed",
                        error=str(result),
                        message_id=message.id,
                    )

    def get_history(
        self,
        correlation_id: str | None = None,
        message_type: MessageType | None = None,
        limit: int = 50,
    ) -> list[Message]:
        """Query message history for audit trails."""
        filtered = self._history
        if correlation_id:
            filtered = [m for m in filtered if m.correlation_id == correlation_id]
        if message_type:
            filtered = [m for m in filtered if m.type == message_type.value]
        return filtered[-limit:]

    def clear_history(self) -> None:
        """Clear message history."""
        self._history.clear()
