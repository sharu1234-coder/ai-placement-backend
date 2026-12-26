import datetime
from typing import List, Optional

from pydantic import BaseModel


class PendingNotificationRead(BaseModel):
    id: int
    # mission_completed | weakness_improved | evidence_verified | readiness_milestone |
    # reminder_created | reminder_completed | reminder_cancelled
    kind: str
    title: str
    body: str
    # The id of what `kind` is about (an application_reminders.id for the reminder_* kinds);
    # null for every other kind. Additive: a client that predates it ignores the field.
    reference_id: Optional[int] = None
    created_at: datetime.datetime

    model_config = {"from_attributes": True}


class AcknowledgeNotificationsRequest(BaseModel):
    ids: List[int]
