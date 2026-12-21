"""Notification channels.

The package holds the channel layer: the kind registry and capability
declarations, the unified action contract, delivery with bounded retries, and
the channel manager that plugs into the existing notification topics as a
communicator.

This module intentionally imports nothing so that the config models can import
the registry without pulling in the delivery and API layers.
"""
