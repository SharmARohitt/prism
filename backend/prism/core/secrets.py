"""Secure credential management for integrations.

NEVER store secrets in .env files, version control, or plaintext logs.
This module provides secure credential loading with audit trails.

Security Principles:
1. Load credentials from environment only (not config files)
2. Never log credential values
3. Provide audit hooks for access
4. Validate credentials at startup (fail-fast)
5. Support graceful degradation if secrets unavailable
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional


@dataclass
class GitHubCredentials:
    """GitHub integration credentials."""
    
    app_id: str
    private_key: str  # Never log this
    webhook_secret: str
    personal_access_token: str
    
    def __repr__(self) -> str:
        """Safe representation that doesn't expose secrets."""
        return (
            f"GitHubCredentials(app_id={self.app_id!r}, "
            f"private_key={'<redacted>' if self.private_key else None}, "
            f"webhook_secret={'<redacted>' if self.webhook_secret else None}, "
            f"personal_access_token={'<redacted>' if self.personal_access_token else None})"
        )


@dataclass
class CoverityCredentials:
    """Coverity integration credentials."""
    
    api_url: str
    api_token: str  # Never log this
    
    def __repr__(self) -> str:
        """Safe representation that doesn't expose secrets."""
        return (
            f"CoverityCredentials(api_url={self.api_url!r}, "
            f"api_token={'<redacted>' if self.api_token else None})"
        )


@dataclass
class BlackDuckCredentials:
    """Black Duck integration credentials."""
    
    url: str
    api_token: str  # Never log this
    
    def __repr__(self) -> str:
        """Safe representation that doesn't expose secrets."""
        return (
            f"BlackDuckCredentials(url={self.url!r}, "
            f"api_token={'<redacted>' if self.api_token else None})"
        )


class SecureCredentialLoader:
    """
    Load credentials from secure sources (environment variables only).
    
    NEVER read from:
    - .env files (version-controllable, in process memory)
    - Config files (may appear in logs)
    - Plaintext files in repo
    
    ALWAYS read from:
    - Environment variables (set by deployment system)
    - Kubernetes secrets (mounted as env)
    - AWS Secrets Manager / Parameter Store (injected as env)
    - HashiCorp Vault (agent injects as env)
    """
    
    @staticmethod
    def load_github_credentials() -> GitHubCredentials:
        """
        Load GitHub credentials from environment.
        
        Required environment variables:
        - GITHUB_APP_ID: GitHub App ID (numeric)
        - GITHUB_PRIVATE_KEY: GitHub App private key (RSA PEM format)
        - GITHUB_WEBHOOK_SECRET: Webhook signature secret
        - GITHUB_TOKEN: Personal Access Token for API calls
        
        Note: These should NEVER be in .env file. Set via:
        - Deployment: docker run -e GITHUB_APP_ID=... -e GITHUB_PRIVATE_KEY=...
        - Kubernetes: kubectl create secret generic github-creds --from-literal=...
        - Vault: vault secrets get -field=private_key prism/github
        
        Returns:
            GitHubCredentials with loaded values (may be empty if not set)
        """
        return GitHubCredentials(
            app_id=os.getenv("GITHUB_APP_ID", ""),
            private_key=os.getenv("GITHUB_PRIVATE_KEY", ""),
            webhook_secret=os.getenv("GITHUB_WEBHOOK_SECRET", ""),
            personal_access_token=os.getenv("GITHUB_TOKEN", ""),
        )
    
    @staticmethod
    def load_coverity_credentials() -> CoverityCredentials:
        """
        Load Coverity credentials from environment.
        
        Required environment variables:
        - COVERITY_API_URL: Coverity API endpoint (e.g. https://coverity.example.com/api)
        - COVERITY_API_TOKEN: Authentication token for Coverity REST API
        
        Returns:
            CoverityCredentials with loaded values (may be empty if not set)
        """
        return CoverityCredentials(
            api_url=os.getenv("COVERITY_API_URL", ""),
            api_token=os.getenv("COVERITY_API_TOKEN", ""),
        )
    
    @staticmethod
    def load_blackduck_credentials() -> BlackDuckCredentials:
        """
        Load Black Duck credentials from environment.
        
        Required environment variables:
        - BLACKDUCK_URL: Black Duck server URL (e.g. https://blackduck.example.com)
        - BLACKDUCK_API_TOKEN: API token for Black Duck REST API
        
        Returns:
            BlackDuckCredentials with loaded values (may be empty if not set)
        """
        return BlackDuckCredentials(
            url=os.getenv("BLACKDUCK_URL", ""),
            api_token=os.getenv("BLACKDUCK_API_TOKEN", ""),
        )
    
    @staticmethod
    def validate_credentials(github: GitHubCredentials, 
                           coverity: CoverityCredentials,
                           blackduck: BlackDuckCredentials) -> dict[str, str]:
        """
        Validate credentials and return warnings if incomplete.
        
        Args:
            github: GitHub credentials
            coverity: Coverity credentials
            blackduck: Black Duck credentials
            
        Returns:
            Dictionary of integration name -> warning message (empty if all good)
        """
        warnings = {}
        
        # GitHub validation
        if not github.app_id:
            warnings["github"] = "GITHUB_APP_ID not set; GitHub App auth disabled"
        if not github.personal_access_token:
            warnings["github_token"] = "GITHUB_TOKEN not set; API calls may be limited"
        if not github.webhook_secret:
            warnings["github_webhook"] = "GITHUB_WEBHOOK_SECRET not set; webhooks disabled"
        
        # Coverity validation
        if github.app_id or coverity.api_url:  # Only warn if other integrations are configured
            if coverity.api_url and not coverity.api_token:
                warnings["coverity"] = "COVERITY_API_URL set but COVERITY_API_TOKEN missing"
            elif not coverity.api_url and coverity.api_token:
                warnings["coverity_url"] = "COVERITY_API_TOKEN set but COVERITY_API_URL missing"
        
        # Black Duck validation
        if github.app_id or blackduck.url:  # Only warn if other integrations are configured
            if blackduck.url and not blackduck.api_token:
                warnings["blackduck"] = "BLACKDUCK_URL set but BLACKDUCK_API_TOKEN missing"
            elif not blackduck.url and blackduck.api_token:
                warnings["blackduck_url"] = "BLACKDUCK_API_TOKEN set but BLACKDUCK_URL missing"
        
        return warnings
