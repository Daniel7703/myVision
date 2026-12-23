"""Offline, repeatable behavior benchmark for the GenAI provider clients.

The benchmark is an operations-only command line runner
(``python -m myVision.genai.benchmark``). It never starts the Frigate process,
never writes to the database, never registers a WebSocket topic and never
occupies the description worker pool. Importing this package has no runtime
side effects; every provider request happens only inside an explicit run.
"""

__all__: list[str] = []
