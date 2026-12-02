from __future__ import annotations

from typing import Optional


class BillingError(Exception):
    """Base exception for CiteReady billing operations."""


class UnknownPlanError(ValueError, BillingError):
    """Raised when an unknown plan_id is requested."""


class WebhookSignatureError(ValueError, BillingError):
    """Raised when Stripe-Signature verification or payload validation fails."""


class SimulatorDisabledError(PermissionError, BillingError):
    """Raised when local checkout simulator is invoked while STRIPE_SECRET_KEY is active."""


class StripeAPIError(RuntimeError, BillingError):
    """Raised when a live Stripe REST API call fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        error_type: str = "",
        error_code: str = "",
        param: Optional[str] = None,
        raw_body: str = "",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_type = error_type
        self.error_code = error_code
        self.param = param
        self.raw_body = raw_body
