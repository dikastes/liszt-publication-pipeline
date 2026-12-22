"""Portal publication pipeline.

Fetches the Edwoca statistics export, validates it, stores immutable
versioned snapshots and atomically activates the newest one for TYPO3.
"""

__version__ = "0.1.0"
