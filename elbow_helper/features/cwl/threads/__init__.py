"""CWL discussion rooms and retired status posts."""

from .board import CwlThreadBoardMixin
from .state import CwlThreadStateMixin
from .tasks import CwlThreadTasksMixin


class CwlThreadMixin(
    CwlThreadBoardMixin,
    CwlThreadTasksMixin,
    CwlThreadStateMixin,
):
    """Composed CWL thread feature."""
