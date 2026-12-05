"""Entry point of the agent container: `python -m app.agent` (REL-70, ADR-0019, ops-agent.md "Isolation").

It reads only DATABASE_URL, OLLAMA_URL, OLLAMA_MODEL and the AGENT_* settings, never the API key, and keeps running
with no model reachable: every run then completes on rules with `fallback_reason=model_unreachable`.
"""

import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path
from types import FrameType

import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.agent.runner import AgentConfig, AgentRunner
from app.core.logging import configure_logging
from app.explain.model import OllamaClient

HEARTBEAT_PATH = "/tmp/agent-heartbeat"  # noqa: S108 - container-local file, read by the health check
STARTUP_ATTEMPTS = 10


def main() -> int:
    configure_logging(None)
    log = logging.getLogger("relay.agent")
    config = AgentConfig.from_env()
    heartbeat = os.environ.get("AGENT_HEARTBEAT_PATH", HEARTBEAT_PATH)
    engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    model = OllamaClient(
        os.environ.get("OLLAMA_URL", "http://host.docker.internal:11434"),
        os.environ.get("OLLAMA_MODEL", "granite3.3:2b"),
        config.model_timeout_seconds,
    )
    stop = threading.Event()

    def request_stop(signum: int, _frame: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    runner = AgentRunner(sessionmaker(engine, expire_on_commit=False), model, config)
    try:
        for attempt in range(1, STARTUP_ATTEMPTS + 1):
            try:
                with engine.connect() as connection:
                    connection.execute(sa.text("SELECT 1"))
                break
            except Exception:
                log.warning("database not reachable yet", extra={"attempt": attempt})
                if attempt == STARTUP_ATTEMPTS:
                    log.exception("giving up: database unreachable at startup")
                    return 1
                time.sleep(2)
        Path(heartbeat).touch()
        log.info("agent started", extra={"model": model.name})
        runner.run(stop, heartbeat)
    except Exception:
        log.exception("agent stopped by an unrecoverable error")
        return 1
    finally:
        engine.dispose()
    log.info("agent stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
