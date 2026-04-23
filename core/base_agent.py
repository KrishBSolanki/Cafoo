"""
Abstract base class for all CarbonEmit agents.

Every agent has:
- A name and role description
- Access to memory, message bus, and tools
- Structured execute/handle_error lifecycle
- Built-in logging and decision tracking
"""

from __future__ import annotations

import abc
import time
from typing import Any

import structlog
from core.memory import MemoryStore
from core.message_bus import MessageBus, Message, MessageType
from core.exceptions import CarbonEmitError


logger = structlog.get_logger(__name__)


class BaseAgent(abc.ABC):
    """
    Base class for all pipeline agents.

    Subclasses must implement:
    - execute()       → main logic
    - handle_error()  → error recovery strategy
    """

    name: str = "base_agent"
    description: str = "Base agent"

    def __init__(self, memory: MemoryStore, bus: MessageBus):
        self.memory = memory
        self.bus = bus
        self.logger = structlog.get_logger(agent=self.name)
        self._metrics: dict[str, Any] = {
            "invocations": 0,
            "errors": 0,
            "total_time_ms": 0,
        }

        # Register on message bus
        self.bus.register_agent(self.name, self.on_message)

    # ── Abstract Methods ───────────────────────────────────────────

    @abc.abstractmethod
    async def execute(self, context: dict[str, Any]) -> dict[str, Any]:
        """
        Main execution logic.

        Args:
            context: Pipeline context with run_id, company, year, and
                     accumulated data from previous agents.

        Returns:
            Updated context dict with this agent's contributions.
        """
        ...

    async def handle_error(self, error: Exception, context: dict[str, Any]) -> dict[str, Any] | None:
        """
        Error recovery strategy. Override for custom behavior.

        Returns:
            Partial result if recovery is possible, None if not.
        """
        self.logger.error("unhandled_error", error=str(error), error_type=type(error).__name__)
        return None

    # ── Lifecycle ──────────────────────────────────────────────────

    async def run(self, context: dict[str, Any]) -> dict[str, Any]:
        """
        Full lifecycle: pre-check → execute → post-validate → emit.
        Wraps execute() with metrics, logging, and error handling.
        """
        self._metrics["invocations"] += 1
        start = time.monotonic()

        self.logger.info("agent_started", company=context.get("company"),
                         year=context.get("year"), run_id=context.get("run_id"))

        try:
            result = await self.execute(context)

            elapsed_ms = (time.monotonic() - start) * 1000
            self._metrics["total_time_ms"] += elapsed_ms

            self.logger.info("agent_completed", elapsed_ms=f"{elapsed_ms:.0f}",
                             run_id=context.get("run_id"))
            return result

        except CarbonEmitError as e:
            self._metrics["errors"] += 1
            self.logger.warning("agent_known_error", error=str(e), error_type=type(e).__name__)

            recovery = await self.handle_error(e, context)
            if recovery is not None:
                self.logger.info("agent_recovered", run_id=context.get("run_id"))
                return recovery
            raise

        except Exception as e:
            self._metrics["errors"] += 1
            self.logger.error("agent_unexpected_error", error=str(e), error_type=type(e).__name__)
            raise CarbonEmitError(str(e), agent=self.name) from e

    # ── Message Handling ───────────────────────────────────────────

    async def on_message(self, message: Message) -> None:
        """Handle incoming messages. Override for custom subscriptions."""
        self.logger.debug("message_received", type=message.type, source=message.source_agent)

    async def emit(self, msg_type: MessageType, payload: dict,
                   target: str | None = None, correlation_id: str | None = None) -> None:
        """Convenience method to publish a message from this agent."""
        await self.bus.publish(Message(
            type=msg_type,
            source_agent=self.name,
            target_agent=target,
            payload=payload,
            correlation_id=correlation_id,
        ))

    # ── Decision Logging ───────────────────────────────────────────

    def log_decision(self, run_id: str, decision: str,
                     reasoning: str | None = None, inputs: dict | None = None) -> None:
        """Log an explicit decision for the audit trail."""
        self.memory.log_decision(run_id, self.name, decision, reasoning, inputs)

    def log_assumption(self, run_id: str, assumption: str,
                       basis: str | None = None, impact: str | None = None) -> None:
        """Log an assumption that affects the output."""
        self.memory.log_assumption(run_id, self.name, assumption, basis, impact)

    # ── Utilities ──────────────────────────────────────────────────

    @property
    def metrics(self) -> dict[str, Any]:
        return dict(self._metrics)

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} name={self.name}>"
