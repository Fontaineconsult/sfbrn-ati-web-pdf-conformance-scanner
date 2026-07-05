"""Domain models (plain dataclasses) shared across all layers."""

from pdfscan.models.document import (
    DISPOSITION_ENTRY_STATUS,
    Disposition,
    DocStatus,
    Document,
)
from pdfscan.models.failure import Failure
from pdfscan.models.owner import Person, SiteOwner
from pdfscan.models.pdf import DiscoveredPdf, PdfFile
from pdfscan.models.report import PdfReport, ReportRule
from pdfscan.models.site import Site, SiteConfig

__all__ = [
    "Site",
    "SiteConfig",
    "DiscoveredPdf",
    "PdfFile",
    "PdfReport",
    "ReportRule",
    "Failure",
    "SiteOwner",
    "Person",
    "Document",
    "DocStatus",
    "Disposition",
    "DISPOSITION_ENTRY_STATUS",
]
