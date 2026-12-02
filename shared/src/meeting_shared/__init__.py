"""Technical shared kernel for the meeting adviser.

Only cross-cutting infrastructure with no domain semantics lives here. Domain
objects (errors, state machines, contracts) stay in their owning service.
"""

from importlib.metadata import version

__version__ = version('meeting-shared')
