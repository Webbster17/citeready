from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


class SSRFError(ValueError):
    """Raised when a URL or redirect target violates SSRF protection rules."""


class FetchError(Exception):
    """Structured network/DNS/TLS fetch failure."""

    def __init__(self, error_type: str, message: str) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.message = message


@dataclass
class FetchResult:
    url: str
    final_url: str
    origin: str
    http_status: int = 0
    ttfb_ms: int = 0
    total_ms: int = 0
    wire_bytes: int = 0
    decoded_bytes: int = 0
    headers: Dict[str, str] = field(default_factory=dict)
    header_list: List[Tuple[str, str]] = field(default_factory=list)
    content_type: str = ""
    encoding: str = "utf-8"
    body_bytes: bytes = b""
    body_text: str = ""
    redirect_chain: List[Dict[str, Any]] = field(default_factory=list)
    truncated: bool = False
    decompression_error: bool = False
    waf_detected: bool = False
    waf_provider: str = ""
    error_type: str = ""
    error: str = ""


@dataclass
class RobotsResult:
    found: bool
    http_status: int
    raw_text: str
    bot_statuses: Dict[str, str]
    blocked_bots: List[str]
    allowed_bots: List[str]
    sitemaps: List[str]
    has_wildcard_disallow_all: bool = False
    explicit_ai_rules: bool = False
    error_type: str = ""


@dataclass
class LlmsResult:
    found: bool
    http_status: int
    is_html_soft_404: bool = False
    byte_length: int = 0
    word_count: int = 0
    title: str = ""
    summary: str = ""
    sections: List[str] = field(default_factory=list)
    links: List[Dict[str, str]] = field(default_factory=list)
    raw_text: str = ""
    error_type: str = ""


@dataclass
class SitemapResult:
    found: bool
    sitemap_url: str
    http_status: int
    sitemap_type: str = "missing"
    url_count: int = 0
    lastmod_count: int = 0
    sample_urls: List[str] = field(default_factory=list)
    parse_error: str = ""


@dataclass
class HtmlExtraction:
    html_lang: str = ""
    title: str = ""
    title_count: int = 0
    meta_description: str = ""
    meta_description_count: int = 0
    meta_robots: List[str] = field(default_factory=list)
    viewport: str = ""
    canonical_urls: List[str] = field(default_factory=list)
    og_tags: Dict[str, str] = field(default_factory=dict)
    og_site_name: str = ""
    headings: List[Tuple[int, str]] = field(default_factory=list)
    h1_texts: List[str] = field(default_factory=list)
    skipped_headings: int = 0
    has_main_landmark: bool = False
    has_skip_link: bool = False
    json_ld_objects: List[Dict[str, Any]] = field(default_factory=list)
    json_ld_types: List[str] = field(default_factory=list)
    json_ld_errors: List[str] = field(default_factory=list)
    json_ld_blocks_count: int = 0
    internal_links: List[Dict[str, str]] = field(default_factory=list)
    external_links: List[str] = field(default_factory=list)
    tel_links: List[str] = field(default_factory=list)
    mailto_links: List[str] = field(default_factory=list)
    social_links: List[str] = field(default_factory=list)
    forms_count: int = 0
    lead_forms_count: int = 0
    cta_candidates: List[Dict[str, Any]] = field(default_factory=list)
    cta_above_fold: bool = False
    pixels: Dict[str, bool] = field(default_factory=dict)
    img_total: int = 0
    img_with_alt: int = 0
    img_missing_alt: int = 0
    img_empty_alt: int = 0
    form_controls_total: int = 0
    form_controls_labeled: int = 0
    form_controls_unlabeled: int = 0
    empty_links_count: int = 0
    empty_buttons_count: int = 0
    viewport_zoom_locked: bool = False
    viewport_max_scale: Optional[float] = None
    visible_text: str = ""
    visible_word_count: int = 0
    text_to_html_ratio: float = 0.0
    answer_capsules: int = 0
    question_headings: int = 0
    is_spa_shell: bool = False
    malformed_html: bool = False
    script_tag_count: int = 0
    faqs: List[Dict[str, str]] = field(default_factory=list)
    first_paragraph: str = ""
    addresses: List[str] = field(default_factory=list)
    opening_hours: List[str] = field(default_factory=list)
    logo_url: str = ""


@dataclass
class SiteScanBundle:
    target_url: str
    final_url: str
    origin: str
    fetch: FetchResult
    html: Optional[HtmlExtraction] = None
    robots: Optional[RobotsResult] = None
    llms: Optional[LlmsResult] = None
    sitemap: Optional[SitemapResult] = None
    internal_link_probes: Dict[str, int] = field(default_factory=dict)
    subpages: List[Dict[str, Any]] = field(default_factory=list)
