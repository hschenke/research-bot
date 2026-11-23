"""Research-Engine-Schicht: Öffentliche Exporte für Orchestrator, KI-Client und Web-Fetcher."""

from src.research.gemini_client import (
    BrainResearchGateway,
    GeminiInteractionsGateway,
    GroundedGeneration,
    ResearchLLMGateway,
    create_research_gateway,
    is_ai_brain_configured,
)
from src.research.orchestrator import ReportNotifier, ResearchOrchestrator
from src.research.web_fetcher import FetchedWebPage, SafeWebFetcher

__all__ = [
    "BrainResearchGateway",
    "FetchedWebPage",
    "GeminiInteractionsGateway",
    "GroundedGeneration",
    "ReportNotifier",
    "ResearchLLMGateway",
    "ResearchOrchestrator",
    "SafeWebFetcher",
    "create_research_gateway",
    "is_ai_brain_configured",
]
