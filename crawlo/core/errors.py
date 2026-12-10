"""Backward-compatible alias for :mod:`crawlo.errors`.

Exception definitions (ErrorClassifier, CrawloException, Failure) moved to the
shared top-level module so lower layers do not need to depend on
``crawlo.core``. Importing from this path still works.
"""

from crawlo.errors import *  # noqa: F401,F403
from crawlo.errors import __all__  # noqa: F401
