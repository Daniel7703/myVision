"""Frame privacy transform stage.

The package holds the output side transform stage, the transform kind
registry, the region rules and the status reporting used by every output
surface adapter. Submodules are imported directly so that importing
``myVision.frame_privacy.kinds`` from config validation never pulls in the
stage or the status reporter.
"""
