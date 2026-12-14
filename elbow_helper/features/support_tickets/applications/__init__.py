"""Leadership, CWL helper and internship applications."""

from .access import ApplicationAccessMixin
from .actions import ApplicationActionMixin
from .imports import ApplicationImportMixin
from .intake import ApplicationIntakeMixin
from .listing import ApplicationListMixin
from .reminders import ApplicationReminderMixin


class ApplicationsMixin(
    ApplicationIntakeMixin,
    ApplicationReminderMixin,
    ApplicationAccessMixin,
    ApplicationListMixin,
    ApplicationActionMixin,
    ApplicationImportMixin,
):
    """Application workflows composed from intake, access, views and follow-up."""
