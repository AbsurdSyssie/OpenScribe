from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


CaptureActivitySource = Literal["whole_file", "vad", "live_chunk", "dictation", "quick_action"]


class CaptureActivityStart(BaseModel):
    transcript_id: UUID
    source: CaptureActivitySource


class CaptureActivityDetail(BaseModel):
    id: UUID
    lease_expires_at: datetime
