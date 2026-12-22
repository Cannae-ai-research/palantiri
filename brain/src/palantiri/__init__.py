"""Palantiri brain by Cannae ai: plans, safety-checks and dispatches actions
for the Palantiri voice and screen agent."""

import os as _os

# No telemetry from bundled libraries. huggingface_hub reads this when it is
# first imported, so it is set here, before anything imports it.
_os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

__version__ = "0.1.0"
BRAIN_NAME = f"palantiri/{__version__}"
