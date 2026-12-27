"""
Local privacy policy evaluation and event sanitization for the LifeLog daemon.

Evaluates collected events before they reach the local cache or central server.
Supports:
- App name denylists (case-insensitive, exact or glob patterns)
- URL domain denylists (exact domain and subdomain matching)
- Window title regex exclusions
- Private/incognito browsing detection
- URL query string stripping
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Pattern, Tuple
from urllib.parse import urlsplit, urlunsplit

log = logging.getLogger(__name__)

# Indicators in window titles or app names that signal private/incognito sessions
DEFAULT_PRIVATE_BROWSING_TITLE_MARKERS: Tuple[str, ...] = (
    "incognito",
    "inprivate",
    "private browsing",
    "private window",
    "(private)",
    "tor browser",
)

DEFAULT_PRIVATE_BROWSING_APPS: Tuple[str, ...] = (
    "tor browser",
    "torbrowser",
)


@dataclass
class PrivacyPolicy:
    """User-configurable privacy filtering and sanitization rules."""

    deny_apps: List[str] = field(default_factory=list)
    deny_domains: List[str] = field(default_factory=list)
    deny_title_patterns: List[str] = field(default_factory=list)
    block_private_browsing: bool = True
    strip_url_query_params: bool = True
    strip_url_fragments: bool = False


class PrivacyFilter:
    """Evaluates and sanitizes events against a PrivacyPolicy."""

    def __init__(self, policy: Optional[PrivacyPolicy] = None):
        self.policy = policy or PrivacyPolicy()
        self._deny_apps_lower: List[str] = [
            app.strip().lower() for app in self.policy.deny_apps if app and app.strip()
        ]
        self._deny_domains_lower: List[str] = [
            self._normalize_domain(d) for d in self.policy.deny_domains if d and d.strip()
        ]
        self._compiled_title_patterns: List[Pattern[str]] = []
        for pattern_str in self.policy.deny_title_patterns:
            if not pattern_str:
                continue
            try:
                self._compiled_title_patterns.append(re.compile(pattern_str, re.IGNORECASE))
            except re.error as exc:
                log.warning("Invalid regex in privacy deny_title_patterns skipped: %s", exc)

    @staticmethod
    def _normalize_domain(domain: str) -> str:
        d = domain.strip().lower()
        if "://" in d:
            parsed = urlsplit(d)
            d = (parsed.hostname or "").lower()
        return d.lstrip(".").rstrip(".")

    @staticmethod
    def _extract_hostname(url: str) -> Optional[str]:
        if not url or not isinstance(url, str):
            return None
        candidate = url.strip()
        if not candidate:
            return None
        if "://" not in candidate:
            candidate = f"http://{candidate}"
        try:
            parsed = urlsplit(candidate)
            return parsed.hostname.lower() if parsed.hostname else None
        except ValueError:
            return None

    def is_app_denied(self, app: Optional[str]) -> bool:
        if not app or not self._deny_apps_lower:
            return False
        app_lower = app.strip().lower()
        for denied in self._deny_apps_lower:
            if any(ch in denied for ch in ("*", "?", "[")):
                if fnmatch.fnmatch(app_lower, denied):
                    return True
            elif app_lower == denied:
                return True
        return False

    def is_domain_denied(self, url: Optional[str]) -> bool:
        if not url or not self._deny_domains_lower:
            return False
        hostname = self._extract_hostname(url)
        if not hostname:
            return False
        for denied in self._deny_domains_lower:
            if not denied:
                continue
            if hostname == denied or hostname.endswith(f".{denied}"):
                return True
        return False

    def is_title_denied(self, title: Optional[str]) -> bool:
        if not title or not self._compiled_title_patterns:
            return False
        for pattern in self._compiled_title_patterns:
            if pattern.search(title):
                return True
        return False

    def is_private_browsing(
        self,
        app: Optional[str],
        title: Optional[str],
        raw_data: Optional[Dict[str, Any]] = None,
    ) -> bool:
        if not self.policy.block_private_browsing:
            return False

        if raw_data:
            for flag_key in ("incognito", "private", "in_private", "private_browsing"):
                if raw_data.get(flag_key) is True:
                    return True

        if app and app.strip().lower() in DEFAULT_PRIVATE_BROWSING_APPS:
            return True

        if title:
            title_lower = title.lower()
            for marker in DEFAULT_PRIVATE_BROWSING_TITLE_MARKERS:
                if marker in title_lower:
                    return True

        return False

    def sanitize_url(self, url: Optional[str]) -> Optional[str]:
        if not url or not isinstance(url, str):
            return url
        if not self.policy.strip_url_query_params and not self.policy.strip_url_fragments:
            return url
        try:
            parts = urlsplit(url)
            query = "" if self.policy.strip_url_query_params else parts.query
            fragment = "" if self.policy.strip_url_fragments else parts.fragment
            return urlunsplit((parts.scheme, parts.netloc, parts.path, query, fragment))
        except ValueError:
            return url

    def evaluate_and_sanitize(
        self,
        app: Optional[str],
        title: Optional[str],
        url: Optional[str],
        raw_data: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, Optional[str], Optional[str], Optional[str], Optional[str]]:
        """
        Evaluates an event against the privacy policy.

        Returns:
            (allowed, app, title, sanitized_url, rejection_reason)
            Never returns or logs raw sensitive fields in rejection_reason.
        """
        if self.is_private_browsing(app, title, raw_data):
            return False, None, None, None, "private_browsing"
        if self.is_app_denied(app):
            return False, None, None, None, "denied_app"
        if self.is_domain_denied(url):
            return False, None, None, None, "denied_domain"
        if self.is_title_denied(title):
            return False, None, None, None, "denied_title_pattern"

        sanitized_url = self.sanitize_url(url)
        return True, app, title, sanitized_url, None


def _parse_csv_env(env_var: str) -> List[str]:
    raw = os.getenv(env_var, "")
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def load_privacy_policy(config_path: Optional[str] = None) -> PrivacyPolicy:
    """
    Loads PrivacyPolicy from a JSON file (if it exists) and merges optional
    environment variable overrides.
    """
    policy_data: Dict[str, Any] = {}
    resolved_path = config_path or os.getenv("PRIVACY_CONFIG_PATH", "")
    if resolved_path:
        path = Path(resolved_path)
        if path.exists():
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    loaded = json.load(fh)
                if isinstance(loaded, dict):
                    policy_data = loaded
                else:
                    log.warning("Privacy policy file at %s must contain a JSON object.", path)
            except (OSError, json.JSONDecodeError) as exc:
                log.error("Failed to load privacy policy from %s: %s", path, exc)

    deny_apps = list(policy_data.get("deny_apps", [])) + _parse_csv_env("PRIVACY_DENY_APPS")
    deny_domains = list(policy_data.get("deny_domains", [])) + _parse_csv_env("PRIVACY_DENY_DOMAINS")
    deny_title_patterns = list(policy_data.get("deny_title_patterns", [])) + _parse_csv_env(
        "PRIVACY_DENY_TITLE_REGEX"
    )

    block_private_env = os.getenv("PRIVACY_BLOCK_PRIVATE_BROWSING")
    if block_private_env is not None:
        block_private = block_private_env.strip().lower() == "true"
    else:
        block_private = bool(policy_data.get("block_private_browsing", True))

    strip_query_env = os.getenv("PRIVACY_STRIP_URL_QUERY")
    if strip_query_env is not None:
        strip_query = strip_query_env.strip().lower() == "true"
    else:
        strip_query = bool(policy_data.get("strip_url_query_params", True))

    strip_fragments_env = os.getenv("PRIVACY_STRIP_URL_FRAGMENTS")
    if strip_fragments_env is not None:
        strip_fragments = strip_fragments_env.strip().lower() == "true"
    else:
        strip_fragments = bool(policy_data.get("strip_url_fragments", False))

    return PrivacyPolicy(
        deny_apps=deny_apps,
        deny_domains=deny_domains,
        deny_title_patterns=deny_title_patterns,
        block_private_browsing=block_private,
        strip_url_query_params=strip_query,
        strip_url_fragments=strip_fragments,
    )
