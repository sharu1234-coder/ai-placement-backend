import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class Company(Base):
    """TALVIORA AI M4 -- a student's own CRM-style record of one employer they are tracking.

    Not a shared directory: two students who both apply to the same real employer get two
    separate rows, each their own to edit and delete, the same way job_listings' manually
    entered rows are the student's own text rather than shared content. There is no dedupe by
    name, because "name collision" is not the same fact as "same employer" (two different
    companies can share a name, and this table does not try to resolve that).
    """

    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("student_profiles.id"), nullable=False, index=True)

    name: Mapped[str] = mapped_column(String(300), nullable=False)
    website: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    industry: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Naive UTC -- see app/models/saved_job.py's class docstring for why this is the corrected
    # form (every new M4 table uses it; aware-default is not carried forward from older tables).
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
    )
