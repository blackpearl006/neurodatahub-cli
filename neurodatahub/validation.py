"""Dataset configuration validation for NeuroDataHub CLI."""

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse


class DatasetValidator:
    """Validate dataset configurations and structured source entries."""

    REQUIRED_FIELDS = {
        "name",
        "category",
        "description",
        "auth_required",
        "download_method",
        "source",
    }

    VALID_CATEGORIES = {"indi", "openneuro", "independent", "rbc", "ida"}

    VALID_DOWNLOAD_METHODS = {
        "aws_s3",
        "aws_credentials",
        "aria2c",
        "datalad",
        "ida_loni",
        "special",
    }

    VALID_SOURCE_TYPES = {"openneuro", "s3", "http", "datalad", "ida_loni", "manual"}

    SIZE_PATTERN = re.compile(r"~?(\d+(?:\.\d+)?)\s*(MB|GB|TB)", re.IGNORECASE)

    def __init__(self) -> None:
        """Initialize dataset validator."""
        self.errors: List[str] = []
        self.warnings: List[str] = []

    def validate_dataset(self, dataset_id: str, dataset_data: Dict[str, Any]) -> bool:
        """Validate a single dataset configuration.

        Args:
            dataset_id: Dataset identifier
            dataset_data: Dataset configuration

        Returns:
            True if valid (zero errors), False otherwise
        """
        self.errors = []
        self.warnings = []

        missing_fields = self.REQUIRED_FIELDS - set(dataset_data.keys())
        if missing_fields:
            self.errors.append(f"Missing required fields: {missing_fields}")

        self._validate_dataset_id(dataset_id)
        self._validate_name(dataset_data.get("name"))
        self._validate_category(dataset_data.get("category"))
        self._validate_description(dataset_data.get("description"))
        self._validate_size(dataset_data.get("size"))
        self._validate_auth_required(dataset_data.get("auth_required"))
        self._validate_download_method(dataset_data.get("download_method"))
        self._validate_source(dataset_data.get("source"))
        self._validate_website(dataset_data.get("website"))
        self._validate_publication(dataset_data.get("publication"))

        self._validate_auth_consistency(dataset_data)
        self._validate_source_method_consistency(dataset_data)

        return len(self.errors) == 0

    def _validate_dataset_id(self, dataset_id: str) -> None:
        """Validate dataset ID format."""
        if not dataset_id:
            self.errors.append("Dataset ID cannot be empty")
            return

        if not isinstance(dataset_id, str):
            self.errors.append("Dataset ID must be a string")
            return

        if not re.match(r"^[A-Z0-9_-]+$", dataset_id):
            self.errors.append(
                f"Dataset ID '{dataset_id}' must be uppercase "
                "alphanumeric with '_' or '-'"
            )

        if len(dataset_id) > 50:
            self.warnings.append(
                f"Dataset ID '{dataset_id}' is very long ({len(dataset_id)} chars)"
            )

    def _validate_name(self, name: Optional[str]) -> None:
        """Validate dataset name."""
        if not name:
            self.errors.append("Dataset name is required")
            return

        if not isinstance(name, str):
            self.errors.append("Dataset name must be a string")
            return

        if len(name.strip()) == 0:
            self.errors.append("Dataset name cannot be empty")

        if len(name) > 200:
            self.warnings.append(f"Dataset name is very long ({len(name)} chars)")

    def _validate_category(self, category: Optional[str]) -> None:
        """Validate dataset category."""
        if not category:
            self.errors.append("Dataset category is required")
            return

        if category not in self.VALID_CATEGORIES:
            self.errors.append(
                f"Invalid category '{category}'. "
                f"Must be one of: {self.VALID_CATEGORIES}"
            )

    def _validate_description(self, description: Optional[str]) -> None:
        """Validate dataset description."""
        if not description:
            self.errors.append("Dataset description is required")
            return

        if not isinstance(description, str):
            self.errors.append("Dataset description must be a string")
            return

        if len(description.strip()) == 0:
            self.errors.append("Dataset description cannot be empty")

        if len(description) < 10:
            self.warnings.append("Dataset description is very short")

        if len(description) > 1000:
            self.warnings.append(
                f"Dataset description is very long ({len(description)} chars)"
            )

    def _validate_size(self, size: Optional[str]) -> None:
        """Validate dataset size format."""
        if not size:
            return

        if not isinstance(size, str):
            self.errors.append("Dataset size must be a string")
            return

        match = self.SIZE_PATTERN.match(size)
        if not match:
            self.errors.append(
                f"Invalid size format '{size}'. Expected format: '~100GB' or '2.5TB'"
            )
            return

        value = float(match.group(1))
        unit = match.group(2).upper()
        multipliers = {"MB": 0.001, "GB": 1, "TB": 1000}
        size_gb = value * multipliers[unit]

        if size_gb < 0.001:
            self.warnings.append(f"Dataset size {size} seems very small")
        elif size_gb > 50000:
            self.warnings.append(f"Dataset size {size} seems very large")

    def _validate_auth_required(self, auth_required: Any) -> None:
        """Validate auth_required field."""
        if auth_required is None:
            self.errors.append("auth_required field is required")
            return

        if not isinstance(auth_required, bool):
            self.errors.append("auth_required must be a boolean (true/false)")

    def _validate_download_method(self, download_method: Optional[str]) -> None:
        """Validate download method."""
        if not download_method:
            self.errors.append("download_method is required")
            return

        if download_method not in self.VALID_DOWNLOAD_METHODS:
            self.errors.append(
                f"Invalid download_method '{download_method}'. "
                f"Must be one of: {self.VALID_DOWNLOAD_METHODS}"
            )

    def _validate_source(self, source: Any) -> None:
        """Validate structured source object."""
        if not isinstance(source, dict):
            self.errors.append("source must be an object")
            return

        source_type = source.get("type")
        if source_type not in self.VALID_SOURCE_TYPES:
            self.errors.append(
                f"Invalid source.type '{source_type}'. "
                f"Must be one of: {self.VALID_SOURCE_TYPES}"
            )
            return

        if source_type == "openneuro":
            accession = source.get("accession", "")
            if not isinstance(accession, str) or not re.match(r"^ds\d{6}$", accession):
                self.errors.append(
                    f"source.accession '{accession}' must match dsXXXXXX"
                )
            include = source.get("include")
            if include is not None and (
                not isinstance(include, list)
                or not all(isinstance(p, str) and p for p in include)
            ):
                self.errors.append("source.include must be a list of non-empty strings")

        elif source_type == "s3":
            uri = source.get("uri", "")
            if not isinstance(uri, str) or not uri.startswith("s3://"):
                self.errors.append(f"source.uri '{uri}' must start with 's3://'")
            if "no_sign_request" in source and not isinstance(
                source["no_sign_request"], bool
            ):
                self.errors.append("source.no_sign_request must be a boolean")
            include = source.get("include")
            if include is not None and (
                not isinstance(include, list)
                or not all(isinstance(p, str) and p for p in include)
            ):
                self.errors.append("source.include must be a list of non-empty strings")

        elif source_type == "http":
            urls = source.get("urls")
            if not isinstance(urls, list) or not urls:
                self.errors.append("source.urls must be a non-empty list of URLs")
            else:
                for u in urls:
                    if not isinstance(u, str) or not self._is_http_url(u):
                        self.errors.append(f"Invalid HTTP URL in source.urls: {u}")

        elif source_type == "datalad":
            repo = source.get("repository", "")
            if not isinstance(repo, str) or not repo.startswith(
                ("https://", "http://", "git@")
            ):
                self.errors.append(f"Invalid DataLad repository URL: {repo}")

        elif source_type == "ida_loni":
            ida_url = source.get("ida_url", "")
            if not isinstance(ida_url, str) or not self._is_http_url(ida_url):
                self.errors.append(f"Invalid source.ida_url: {ida_url}")

        elif source_type == "manual":
            url = source.get("url", "")
            if not isinstance(url, str) or not self._is_http_url(url):
                self.errors.append(f"Invalid source.url: {url}")

    def _is_http_url(self, url: str) -> bool:
        """Check whether a string is a valid HTTP or HTTPS URL."""
        try:
            parsed = urlparse(url)
            return parsed.scheme in {"http", "https"} and bool(parsed.netloc)
        except Exception:
            return False

    def _validate_website(self, website: Optional[str]) -> None:
        """Validate website URL."""
        if not website:
            return

        if not isinstance(website, str):
            self.errors.append("website must be a string")
            return

        try:
            parsed = urlparse(website)
            if not parsed.scheme or not parsed.netloc:
                self.errors.append(f"Invalid website URL: {website}")
            elif parsed.scheme not in ["http", "https"]:
                self.warnings.append(f"Website URL should use https: {website}")
        except Exception:
            self.errors.append(f"Invalid website URL: {website}")

    def _validate_publication(self, publication: Optional[str]) -> None:
        """Validate publication URL/DOI."""
        if not publication:
            return

        if not isinstance(publication, str):
            self.errors.append("publication must be a string")
            return

        if publication.startswith("http"):
            self._validate_website(publication)
        elif publication.startswith("10."):
            if not re.match(r"^10\.\d+/.+", publication):
                self.warnings.append(
                    f"Publication DOI format may be invalid: {publication}"
                )
        else:
            self.warnings.append(f"Publication should be a URL or DOI: {publication}")

    def _validate_auth_consistency(self, dataset_data: Dict[str, Any]) -> None:
        """Validate consistency between auth_required and download_method."""
        auth_required = dataset_data.get("auth_required", False)
        download_method = dataset_data.get("download_method", "")

        auth_methods = {"aws_credentials", "ida_loni"}
        no_auth_methods = {"aws_s3", "aria2c"}

        if auth_required and download_method in no_auth_methods:
            self.warnings.append(
                f"auth_required=true but download_method='{download_method}' "
                "typically doesn't require auth"
            )

        if not auth_required and download_method in auth_methods:
            self.warnings.append(
                f"auth_required=false but download_method='{download_method}' "
                "typically requires auth"
            )

    def _validate_source_method_consistency(self, dataset_data: Dict[str, Any]) -> None:
        """Validate consistency between source.type and download_method."""
        download_method = dataset_data.get("download_method", "")
        source = dataset_data.get("source")
        if not isinstance(source, dict):
            return

        source_type = source.get("type", "")
        expected_source_types = {
            "aws_s3": {"s3", "openneuro"},
            "aws_credentials": {"s3"},
            "aria2c": {"http"},
            "datalad": {"datalad"},
            "ida_loni": {"ida_loni"},
            "special": {"manual"},
        }

        allowed = expected_source_types.get(download_method)
        if allowed and source_type not in allowed:
            self.errors.append(
                f"source.type '{source_type}' is incompatible with "
                f"download_method '{download_method}'"
            )

        if download_method == "aws_credentials" and source.get(
            "no_sign_request", False
        ):
            self.errors.append(
                "aws_credentials cannot have source.no_sign_request=true"
            )


def validate_datasets_config(config_file: Path) -> Tuple[bool, List[str]]:
    """Validate entire datasets configuration file.

    Args:
        config_file: Path to datasets.json file

    Returns:
        Tuple of (is_valid, list_of_issues)
    """
    issues: List[str] = []

    try:
        with open(config_file, "r", encoding="utf-8") as f:
            config = json.load(f)
    except json.JSONDecodeError as e:
        return False, [f"Invalid JSON: {e}"]
    except Exception as e:
        return False, [f"Failed to read config file: {e}"]

    required_sections = {"datasets", "categories", "download_methods"}
    missing_sections = required_sections - set(config.keys())
    if missing_sections:
        issues.append(f"Missing required sections: {missing_sections}")

    validator = DatasetValidator()

    datasets = config.get("datasets", {})
    for dataset_id, dataset_data in datasets.items():
        if not validator.validate_dataset(dataset_id, dataset_data):
            issues.extend(
                [f"Dataset {dataset_id}: {error}" for error in validator.errors]
            )
            issues.extend(
                [f"Dataset {dataset_id}: {warning}" for warning in validator.warnings]
            )

    categories = config.get("categories", {})
    for category_id, category_data in categories.items():
        if category_id not in DatasetValidator.VALID_CATEGORIES:
            issues.append(f"Unknown category: {category_id}")

        if not isinstance(category_data, dict):
            issues.append(f"Category {category_id} must be an object")
            continue

        required_cat_fields = {"name", "description"}
        missing_cat_fields = required_cat_fields - set(category_data.keys())
        if missing_cat_fields:
            issues.append(
                f"Category {category_id} missing fields: {missing_cat_fields}"
            )

    methods = config.get("download_methods", {})
    for method_id, method_data in methods.items():
        if method_id not in DatasetValidator.VALID_DOWNLOAD_METHODS:
            issues.append(f"Unknown download method: {method_id}")

        if not isinstance(method_data, dict):
            issues.append(f"Download method {method_id} must be an object")
            continue

        required_method_fields = {"name", "description", "dependencies"}
        missing_method_fields = required_method_fields - set(method_data.keys())
        if missing_method_fields:
            issues.append(
                f"Download method {method_id} missing fields: {missing_method_fields}"
            )

    return len(issues) == 0, issues
