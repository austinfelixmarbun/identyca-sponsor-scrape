from typing import List, Literal, Optional
from pydantic import BaseModel, Field

TierNormalised = Literal[
  "title", "platinum", "gold", "silver", "bronze",
    "partner", "exhibitor", "media", "other"
]

NameMethod = Literal[
    "alt_text", "caption", "link_domain", "filename", "vision", "ocr", "manual"
]

class EventInfo(BaseModel):
  name: str
  url: str
  start_date: Optional[str] = None
  end_date: Optional[str] = None
  city: Optional[str] = None
  country: Optional[str] = None
  scraped_at: str

class SponsorRecord(BaseModel):
  name: str
  tier_raw: Optional[str] = None
  tier_normalised: TierNormalised = "other"
  website: Optional[str] = None
  logo_source_url: Optional[str] = None
  logo_file: Optional[str] = None
  source_page_url: str
  name_method: NameMethod
  confidence_score: float = Field(..., ge=0.0, le=1.0)
  need_review: bool = False
  sponsor_value_score: int = Field(..., ge=0, le=100)
  score_reasons: List[str] = Field(default_factory=list)

class ConferenceOutput(BaseModel):
  event: EventInfo
  sponsors: List[SponsorRecord]
  warnings: List[str] = Field(default_factory=list)