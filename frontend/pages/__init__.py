"""orbit Frontend Pages Package"""
from frontend.pages.data_ingestion import DataIngestionPage
from frontend.pages.database import DataBasePage
from frontend.pages.etl import ETLPage
from frontend.pages.login import LoginPage
from frontend.pages.profiling import ProfilingPage
from frontend.pages.transformation import TransformationPage
from frontend.pages.user import UserPage
from frontend.pages.welcome import WelcomePage
from frontend.pages.ai_analytics import AIAnalyticsPage

__all__ = [
    "AIAnalyticsPage",
    "DataBasePage",
    "DataIngestionPage",
    "ETLPage",
    "LoginPage",
    "ProfilingPage",
    "TransformationPage",
    "UserPage",
    "WelcomePage",
]
