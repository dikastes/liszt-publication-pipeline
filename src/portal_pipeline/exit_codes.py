"""Process exit codes for ``portal-publish``.

The values are part of the CLI contract and are documented in the README.
"""

from __future__ import annotations

EXIT_OK = 0
EXIT_CONFIG_ERROR = 1
EXIT_VALIDATION_ERROR = 1
EXIT_FETCH_ERROR = 2
EXIT_LOCKED = 3
EXIT_INTERNAL_ERROR = 4
