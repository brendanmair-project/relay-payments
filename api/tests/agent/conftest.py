"""Agent tests commit for real on relay_test: they reuse the committing fixtures and empty the incident tables.

CASCADE also empties the agent tables, which reference incidents. TRUNCATE does not fire the append-only trigger.
"""

from collections.abc import Iterator

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from tests.api.conftest import api_key  # noqa: F401
from tests.services.conftest import clean_holds, clean_tables, correlation, engine, factory  # noqa: F401

TRUNCATE = text("TRUNCATE incidents, incident_detector_state, incident_payments, incident_summaries CASCADE")


@pytest.fixture(autouse=True)
def clean_agent(engine: Engine) -> Iterator[None]:  # noqa: F811
    with engine.begin() as connection:
        connection.execute(TRUNCATE)
    yield
    with engine.begin() as connection:
        connection.execute(TRUNCATE)
