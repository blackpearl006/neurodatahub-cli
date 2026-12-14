"""Unit tests for auth module."""

from unittest.mock import patch

import pytest

from neurodatahub.auth import (
    AuthManager,
    AWSCredentialsAuth,
    BaseAuthenticator,
    CamCANAuth,
    HCPAuth,
    ManualAuth,
    NoAuthRequired,
)


class TestAuthenticators:
    """Test individual authenticator classes."""

    def test_base_authenticator_not_implemented(self, sample_dataset):
        auth = BaseAuthenticator(sample_dataset)
        with pytest.raises(NotImplementedError):
            auth.authenticate()
        with pytest.raises(NotImplementedError):
            auth.is_authenticated()

    def test_no_auth_required(self, sample_dataset):
        auth = NoAuthRequired(sample_dataset)
        assert auth.is_authenticated() is True
        assert auth.authenticate() is True

    def test_aws_credentials_auth_already_authenticated(self, sample_auth_dataset):
        auth = AWSCredentialsAuth(sample_auth_dataset)
        with (
            patch("neurodatahub.auth.has_aws_credentials", return_value=True),
            patch("neurodatahub.auth.display_success"),
        ):
            assert auth.is_authenticated() is True
            assert auth.authenticate() is True

    def test_aws_credentials_auth_missing_declined(self, sample_auth_dataset):
        auth = AWSCredentialsAuth(sample_auth_dataset)
        with (
            patch("neurodatahub.auth.has_aws_credentials", return_value=False),
            patch("neurodatahub.auth.get_confirmation", return_value=False),
        ):
            assert auth.is_authenticated() is False
            assert auth.authenticate() is False

    def test_aws_credentials_auth_runs_configure(self, sample_auth_dataset):
        auth = AWSCredentialsAuth(sample_auth_dataset)
        with (
            patch("neurodatahub.auth.has_aws_credentials", side_effect=[False, True]),
            patch("neurodatahub.auth.get_confirmation", return_value=True),
            patch("subprocess.run") as mock_sub,
        ):
            assert auth.authenticate() is True
            mock_sub.assert_called_once_with(["aws", "configure"], check=True)

    def test_hcp_auth_delegates_to_aws_credentials(self):
        ds = {
            "id": "HCP_1200",
            "name": "HCP",
            "auth_required": True,
            "download_method": "aws_credentials",
        }
        auth = HCPAuth(ds)
        with (
            patch("neurodatahub.auth.has_aws_credentials", side_effect=[False, True]),
            patch("neurodatahub.auth.display_success"),
        ):
            assert auth.is_authenticated() is False
            assert auth.authenticate() is True

    def test_camcan_auth(self):
        ds = {"id": "CAMCAN", "name": "CamCAN", "auth_required": True}
        auth = CamCANAuth(ds)
        with patch("neurodatahub.auth.get_confirmation", return_value=True):
            assert auth.authenticate() is True
            assert auth.is_authenticated() is True

    def test_manual_auth(self, sample_auth_dataset):
        auth = ManualAuth(sample_auth_dataset)
        with patch("neurodatahub.auth.get_confirmation", return_value=True):
            assert auth.authenticate() is True
            assert auth.is_authenticated() is True


class TestAuthManager:
    """Test AuthManager routing."""

    def test_get_authenticator_routing(self):
        mgr = AuthManager()
        assert isinstance(
            mgr.get_authenticator({"id": "HBN", "auth_required": False}),
            NoAuthRequired,
        )
        assert isinstance(
            mgr.get_authenticator(
                {
                    "id": "HCP_1200",
                    "auth_required": True,
                    "download_method": "aws_credentials",
                }
            ),
            HCPAuth,
        )
        assert isinstance(
            mgr.get_authenticator(
                {"id": "CAMCAN", "auth_required": True, "download_method": "special"}
            ),
            CamCANAuth,
        )
        assert isinstance(
            mgr.get_authenticator(
                {
                    "id": "CUSTOM_AWS",
                    "auth_required": True,
                    "download_method": "aws_credentials",
                }
            ),
            AWSCredentialsAuth,
        )
        assert isinstance(
            mgr.get_authenticator(
                {"id": "ADNI", "auth_required": True, "download_method": "ida_loni"}
            ),
            ManualAuth,
        )
