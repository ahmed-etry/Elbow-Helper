"""CWL discussion thread registration and maintenance."""

from .board import CwlThreadBoardMixin
from .commands import CwlThreadCommandMixin
from .state import CwlThreadStateMixin
from .tasks import CwlThreadTasksMixin


class CwlThreadMixin(
    CwlThreadCommandMixin,
    CwlThreadBoardMixin,
    CwlThreadTasksMixin,
    CwlThreadStateMixin,
):
    """Composed CWL thread feature."""
