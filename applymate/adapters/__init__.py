"""Adapter registry: one module per source."""
from __future__ import annotations

from .adp import AdpAdapter
from .adzuna import AdzunaAdapter
from .amazon import AmazonAdapter
from .aggregators import IndeedAdapter, JobBankAdapter, LinkedInAdapter
from .ashby import AshbyAdapter
from .bamboohr import BambooHRAdapter
from .base import Adapter, AdapterError, FetchContext
from .dayforce import DayforceAdapter
from .eightfold import EightfoldAdapter
from .gc_jobs import GcJobsAdapter
from .greenhouse import GreenhouseAdapter
from .html_jsonld import HtmlJsonLdAdapter, SitemapJsonLdAdapter
from .icims import IcimsAdapter
from .internlist import InternListAdapter
from .jobvite import JobviteAdapter
from .lever import LeverAdapter
from .oracle import OracleAdapter
from .smartrecruiters import SmartRecruitersAdapter
from .successfactors import SuccessFactorsAdapter
from .taleo import TaleoAdapter
from .ultipro import UltiProAdapter
from .workable import WorkableAdapter
from .workday import WorkdayAdapter

ADAPTERS: dict[str, type[Adapter]] = {a.name: a for a in [
    WorkdayAdapter, GreenhouseAdapter, LeverAdapter, AshbyAdapter, SmartRecruitersAdapter,
    IcimsAdapter, SuccessFactorsAdapter, OracleAdapter, EightfoldAdapter, TaleoAdapter,
    UltiProAdapter, DayforceAdapter, BambooHRAdapter, WorkableAdapter, JobviteAdapter, AdpAdapter,
    HtmlJsonLdAdapter, SitemapJsonLdAdapter, AmazonAdapter, GcJobsAdapter, JobBankAdapter, AdzunaAdapter, InternListAdapter,
    IndeedAdapter, LinkedInAdapter,
]}
AGGREGATORS = ("jobbank", "adzuna", "internlist", "indeed", "linkedin")


def get_adapter(name: str) -> Adapter:
    try:
        return ADAPTERS[name]()
    except KeyError:
        raise AdapterError(f"unknown ATS/source {name!r}") from None


__all__ = ["ADAPTERS", "AGGREGATORS", "Adapter", "AdapterError", "FetchContext", "get_adapter"]
