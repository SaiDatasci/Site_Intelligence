"""
Hakase Site Intelligence — isolated sub-package.

Boundary rule (enforced by tests/site_intelligence/test_boundary.py):
this package must never import anything from the legacy ``api`` package.
Only the legacy code may import from here, and only at agreed switchover points.

Layers (dependency direction flows downward only):

    models/      canonical domain schemas — no I/O, no dependencies on other layers
    delivery/    API contracts and link building — depends on models only
    (later)      acquisition/, normalization/, storage/, aggregation/, scoring/, ml/
"""

ENGINE_VERSION = "0.1.0"

__all__ = ["ENGINE_VERSION"]
