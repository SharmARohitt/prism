"""Security tests for credential management.

Verifies that secrets are never exposed in logs, strings, or error messages.
"""

import os
import pytest

from prism.core.secrets import (
    GitHubCredentials,
    CoverityCredentials,
    BlackDuckCredentials,
    SecureCredentialLoader,
)


class TestCredentialsSecurity:
    """Test secure credential handling."""

    def test_github_credentials_repr_redacts_secrets(self):
        """GitHub credentials repr should never expose secret values."""
        creds = GitHubCredentials(
            app_id="123456",
            private_key="-----BEGIN RSA PRIVATE KEY-----\nMIIE...",
            webhook_secret="secret_webhook_key",
            personal_access_token="ghp_1234567890abcdefghijklmnopqrstuvwxyz"
        )
        
        repr_str = repr(creds)
        
        # Should NOT contain any actual secret values
        assert "-----BEGIN RSA PRIVATE KEY-----" not in repr_str
        assert "secret_webhook_key" not in repr_str
        assert "ghp_1234567890abcdefghijklmnopqrstuvwxyz" not in repr_str
        
        # Should show it was set but redacted
        assert "<redacted>" in repr_str
        assert "app_id='123456'" in repr_str

    def test_coverity_credentials_repr_redacts_secrets(self):
        """Coverity credentials repr should never expose token."""
        creds = CoverityCredentials(
            api_url="https://coverity.example.com/api",
            api_token="coverity_secret_token_12345"
        )
        
        repr_str = repr(creds)
        
        # Should NOT contain token value
        assert "coverity_secret_token_12345" not in repr_str
        # Should show redacted
        assert "<redacted>" in repr_str
        # Should show URL (not secret)
        assert "https://coverity.example.com/api" in repr_str

    def test_blackduck_credentials_repr_redacts_secrets(self):
        """Black Duck credentials repr should never expose token."""
        creds = BlackDuckCredentials(
            url="https://blackduck.example.com",
            api_token="blackduck_secret_token_12345"
        )
        
        repr_str = repr(creds)
        
        # Should NOT contain token value
        assert "blackduck_secret_token_12345" not in repr_str
        # Should show redacted
        assert "<redacted>" in repr_str
        # Should show URL (not secret)
        assert "https://blackduck.example.com" in repr_str

    def test_secure_credential_loader_reads_from_env(self, monkeypatch):
        """SecureCredentialLoader should read from environment only."""
        # Set environment variables (simulating deployment)
        monkeypatch.setenv("GITHUB_APP_ID", "app_123")
        monkeypatch.setenv("GITHUB_PRIVATE_KEY", "private_key_xyz")
        monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "webhook_secret_abc")
        monkeypatch.setenv("GITHUB_TOKEN", "token_def")
        
        creds = SecureCredentialLoader.load_github_credentials()
        
        assert creds.app_id == "app_123"
        assert creds.private_key == "private_key_xyz"
        assert creds.webhook_secret == "webhook_secret_abc"
        assert creds.personal_access_token == "token_def"

    def test_credentials_missing_returns_empty_strings(self, monkeypatch):
        """Missing credentials should return empty strings, not None."""
        # Clear environment
        monkeypatch.delenv("GITHUB_APP_ID", raising=False)
        monkeypatch.delenv("GITHUB_PRIVATE_KEY", raising=False)
        monkeypatch.delenv("GITHUB_WEBHOOK_SECRET", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        
        creds = SecureCredentialLoader.load_github_credentials()
        
        # Should be empty strings, not None
        assert creds.app_id == ""
        assert creds.private_key == ""
        assert creds.webhook_secret == ""
        assert creds.personal_access_token == ""

    def test_credential_validation_detects_incomplete_github(self):
        """Validation should warn about incomplete GitHub config."""
        incomplete = GitHubCredentials(
            app_id="123",
            private_key="key",
            webhook_secret="",  # Missing
            personal_access_token=""  # Missing
        )
        empty_coverity = CoverityCredentials("", "")
        empty_blackduck = BlackDuckCredentials("", "")
        
        warnings = SecureCredentialLoader.validate_credentials(
            incomplete, empty_coverity, empty_blackduck
        )
        
        # Should warn about missing values
        assert any("WEBHOOK_SECRET" in msg for msg in warnings.values())
        assert any("TOKEN" in msg for msg in warnings.values())

    def test_credential_validation_detects_mismatched_coverity(self):
        """Validation should warn about mismatched Coverity config."""
        empty_github = GitHubCredentials("", "", "", "")
        mismatched = CoverityCredentials(
            api_url="https://coverity.example.com",
            api_token=""  # URL set but token missing
        )
        empty_blackduck = BlackDuckCredentials("", "")
        
        warnings = SecureCredentialLoader.validate_credentials(
            empty_github, mismatched, empty_blackduck
        )
        
        # Should warn about mismatch
        assert any("COVERITY_API_URL" in msg for msg in warnings.values())

    def test_credential_str_does_not_leak_secrets(self):
        """String conversion of credentials should be safe."""
        creds = GitHubCredentials(
            app_id="123",
            private_key="secret_key_do_not_log",
            webhook_secret="secret_webhook",
            personal_access_token="secret_token"
        )
        
        # Convert to string (like logging would do)
        str_repr = str(creds)
        
        # Should not contain secrets
        assert "secret_key_do_not_log" not in str_repr
        assert "secret_webhook" not in str_repr
        assert "secret_token" not in str_repr

    def test_credential_format_safe_in_error_messages(self):
        """Credentials should be safe to include in error messages."""
        creds = BlackDuckCredentials(
            url="https://bd.example.com",
            api_token="bd_token_secret"
        )
        
        # Simulate including in error message (safe way)
        error_msg = f"Failed to connect to Black Duck: {creds}"
        
        # Token should not appear
        assert "bd_token_secret" not in error_msg
        # URL can appear (not secret)
        assert "bd.example.com" in error_msg

    def test_multiple_credential_objects_independent(self):
        """Different credential instances should be independent."""
        cred1 = GitHubCredentials("id1", "key1", "secret1", "token1")
        cred2 = GitHubCredentials("id2", "key2", "secret2", "token2")
        
        assert cred1.app_id == "id1"
        assert cred2.app_id == "id2"
        
        # Repr should be unique
        repr1 = repr(cred1)
        repr2 = repr(cred2)
        
        # Both should be redacted but different
        assert "<redacted>" in repr1
        assert "<redacted>" in repr2
        assert repr1 != repr2

    def test_env_var_whitespace_handled(self, monkeypatch):
        """Whitespace in environment variables should be preserved."""
        # Note: In production, secrets shouldn't have leading/trailing whitespace,
        # but this tests that the loader doesn't strip them
        monkeypatch.setenv("GITHUB_TOKEN", "  token_with_spaces  ")
        
        creds = SecureCredentialLoader.load_github_credentials()
        
        # Whitespace preserved (caller should handle)
        assert creds.personal_access_token == "  token_with_spaces  "

    def test_empty_vs_none_handling(self, monkeypatch):
        """Empty string credentials are treated as not configured."""
        creds = GitHubCredentials("", "", "", "")
        empty_coverity = CoverityCredentials("", "")
        empty_blackduck = BlackDuckCredentials("", "")
        
        warnings = SecureCredentialLoader.validate_credentials(
            creds, empty_coverity, empty_blackduck
        )
        
        # Empty configs should not warn (correctly unconfigured)
        # Only GitHub with no token would warn
        assert len(warnings) == 0 or all("not set" in msg for msg in warnings.values())
