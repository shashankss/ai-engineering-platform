"""Wire contracts shared by the platform (backend/worker) and the agent services.

Pure Pydantic, no I/O. Agents never import backend internals; both sides depend on this package instead.
"""

__version__ = "0.1.0"
