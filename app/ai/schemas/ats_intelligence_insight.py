from typing import List

from pydantic import BaseModel, Field


class GeneratedAtsInsight(BaseModel):
    """One grounded insight sentence for an existing ATS Intelligence recommendation. `id`
    must echo one of the recommendation ids the prompt supplied -- the service drops any
    entry whose id it did not ask about, so the model cannot attach prose to a recommendation
    it invented."""

    id: str
    insight: str = Field(max_length=300)


class GeneratedAtsIntelligenceInsights(BaseModel):
    insights: List[GeneratedAtsInsight] = Field(default_factory=list)
