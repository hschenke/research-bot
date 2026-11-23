"""Research-Engine-Schicht: Öffentliche Exporte für AI-Brain-Gateway und Single-Pass-Orchestrator."""

from src.research.brain_client import is_ai_brain_configured
from src.research.brain_gateway import (
    BrainResearchGateway,
    GroundedGeneration,
    ResearchLLMGateway,
    create_research_gateway,
)
from src.research.orchestrator import ReportNotifier, ResearchOrchestrator

__all__ = [
    "BrainResearchGateway",
    "GroundedGeneration",
    "ReportNotifier",
    "ResearchLLMGateway",
    "ResearchOrchestrator",
    "create_research_gateway",
    "is_ai_brain_configured",
]
