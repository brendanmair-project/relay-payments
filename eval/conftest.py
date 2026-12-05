"""pytest setup for the agent evaluation (REL-74, ADR-0019 decision 9).

deepeval sends telemetry unless told not to. The opt-out is set here, before deepeval is imported anywhere, and a test
asserts it. The scorer needs no network and no API key: every metric is plain Python.
"""

import os
import sys
from pathlib import Path

os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] = "1"

HERE = Path(__file__).resolve().parent
for path in (HERE, HERE.parent / "scripts", HERE.parent / "simulator"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
