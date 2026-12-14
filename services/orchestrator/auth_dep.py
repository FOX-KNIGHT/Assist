"""Shared Bearer token verification dependency for FastAPI routes."""

import hmac
import os

from fastapi import HTTPException, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

dashboard_bearer = HTTPBearer(auto_error=False)


def verify_api_key(credentials: HTTPAuthorizationCredentials = Security(dashboard_bearer)):
    if not credentials:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Missing Bearer Token")

    expected_key = os.environ.get("DASHBOARD_API_KEY")
    if not expected_key:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Server not configured with DASHBOARD_API_KEY",
        )

    if not hmac.compare_digest(credentials.credentials, expected_key):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Could not validate Bearer Token")
    return credentials.credentials
