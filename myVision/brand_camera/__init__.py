"""Brand camera providers.

The package holds the static provider registry, the account and binding state
file, the camera creation helpers and the first batch provider adapters. The
registry and error modules stay free of Frigate imports so that config
validation and credential redaction can read the declarations without an
import cycle.
"""
