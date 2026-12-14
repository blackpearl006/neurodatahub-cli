"""Authentication handlers for different dataset sources."""

import subprocess
from typing import Any, Dict, Type

from rich.console import Console

from .utils import (
    display_error,
    display_info,
    display_success,
    get_confirmation,
    has_aws_credentials,
)

console = Console()


class BaseAuthenticator:
    """Base class for authentication handlers."""

    def __init__(self, dataset: Dict[str, Any]):
        self.dataset = dataset
        self.dataset_name = dataset.get("name", "Unknown Dataset")

    def authenticate(self) -> bool:
        """Perform authentication. Should be implemented by subclasses."""
        raise NotImplementedError

    def is_authenticated(self) -> bool:
        """Check if already authenticated. Should be implemented by subclasses."""
        raise NotImplementedError


class AWSCredentialsAuth(BaseAuthenticator):
    """Authentication handler for datasets requiring AWS credentials."""

    def authenticate(self) -> bool:
        """Guide user through AWS credentials setup."""
        if self.is_authenticated():
            display_success("AWS credentials already configured")
            return True

        display_info("AWS credentials required for this dataset")
        display_info("You need to obtain AWS access keys from the dataset provider")

        if not get_confirmation("Do you have AWS access keys for this dataset?"):
            display_info("Please obtain access keys from the dataset provider first")
            return False

        display_info("Configuring AWS credentials...")
        display_info("You can also manually run 'aws configure' to set up credentials")

        try:
            subprocess.run(["aws", "configure"], check=True)
            return self.is_authenticated()
        except (subprocess.CalledProcessError, FileNotFoundError):
            display_error(
                "Failed to run 'aws configure'. Please set up AWS CLI manually."
            )
            return False

    def is_authenticated(self) -> bool:
        """Check if AWS credentials are configured."""
        return has_aws_credentials()


class NoAuthRequired(BaseAuthenticator):
    """Handler for datasets that don't require authentication."""

    def authenticate(self) -> bool:
        return True

    def is_authenticated(self) -> bool:
        return True


class ManualAuth(BaseAuthenticator):
    """Handler for datasets requiring manual authentication steps."""

    def __init__(self, dataset: Dict[str, Any], instructions: str = ""):
        super().__init__(dataset)
        self.instructions = instructions

    def authenticate(self) -> bool:
        """Display manual authentication instructions."""
        display_info(f"Manual authentication required for {self.dataset_name}")

        if self.instructions:
            console.print(self.instructions)
        else:
            website = self.dataset.get("website", "")
            if website:
                display_info(f"Please visit: {website}")
                display_info(
                    "Follow the website instructions to gain access to this dataset"
                )

        return get_confirmation("Have you completed the authentication steps?")

    def is_authenticated(self) -> bool:
        """For manual auth, ask user for their authentication status."""
        return get_confirmation(
            f"Do you have access to {self.dataset_name}?", default=False
        )


class HCPAuth(BaseAuthenticator):
    """Authentication handler for Human Connectome Project."""

    def authenticate(self) -> bool:
        """Guide user through HCP ConnectomeDB AWS key setup without Selenium."""
        if self.is_authenticated():
            display_success("AWS credentials already configured for HCP")
            return True

        display_info("Human Connectome Project requires ConnectomeDB AWS credentials")
        display_info("1. Log in at: https://db.humanconnectome.org/")
        display_info("2. Enable Amazon S3 access and generate your AWS access keys")

        return AWSCredentialsAuth(self.dataset).authenticate()

    def is_authenticated(self) -> bool:
        """Check if AWS credentials are configured."""
        return has_aws_credentials()


class CamCANAuth(BaseAuthenticator):
    """Authentication handler for CamCAN dataset."""

    def authenticate(self) -> bool:
        """Guide user through CamCAN access process."""
        display_info("CamCAN dataset requires special access approval")

        instructions = """
To access the CamCAN dataset, you need to:

1. Visit: https://camcan-archive.mrc-cbu.cam.ac.uk/dataaccess/index.php
2. Read and accept the Data Use Agreement
3. Submit an access request with your research proposal
4. Wait for approval from the CamCAN team
5. Follow their specific download instructions

This process typically takes several days to weeks for approval.
"""

        console.print(instructions)

        return get_confirmation(
            "Have you received approval and download instructions from CamCAN?"
        )

    def is_authenticated(self) -> bool:
        return get_confirmation(
            "Do you have approved access to CamCAN dataset?", default=False
        )


class AuthManager:
    """Manages authentication for different dataset types."""

    def __init__(self) -> None:
        self.authenticators: Dict[str, Type[BaseAuthenticator]] = {
            "aws_credentials": AWSCredentialsAuth,
            "hcp_special": HCPAuth,
            "camcan_special": CamCANAuth,
            "no_auth": NoAuthRequired,
            "manual": ManualAuth,
        }

    def get_authenticator(self, dataset: Dict[str, Any]) -> BaseAuthenticator:
        """Get the appropriate authenticator for a dataset."""
        if not dataset.get("auth_required", False):
            return NoAuthRequired(dataset)

        download_method = dataset.get("download_method", "manual")
        dataset_id = dataset.get("id", "").upper()

        if dataset_id == "HCP_1200" or "HCP" in dataset_id:
            return HCPAuth(dataset)
        elif dataset_id == "CAMCAN":
            return CamCANAuth(dataset)
        elif download_method == "aws_credentials":
            return AWSCredentialsAuth(dataset)
        elif download_method == "ida_loni":
            return ManualAuth(dataset, "Please use the IDA-LONI interactive workflow")
        else:
            return ManualAuth(dataset)

    def authenticate_dataset(self, dataset: Dict[str, Any]) -> bool:
        """Authenticate access to a specific dataset."""
        authenticator = self.get_authenticator(dataset)

        try:
            return authenticator.authenticate()
        except Exception as e:
            display_error(f"Authentication failed: {e}")
            return False

    def check_authentication_status(self, dataset: Dict[str, Any]) -> bool:
        """Check if a dataset is already authenticated."""
        authenticator = self.get_authenticator(dataset)
        return authenticator.is_authenticated()


# Global authentication manager instance
auth_manager = AuthManager()
