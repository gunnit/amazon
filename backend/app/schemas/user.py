"""User and authentication schemas."""
from datetime import datetime
from typing import Literal, Optional, List
from uuid import UUID
from pydantic import BaseModel, EmailStr, Field

from app.models.user import UserRole


class UserUpdate(BaseModel):
    """Schema for updating a user."""
    email: Optional[EmailStr] = None
    full_name: Optional[str] = None
    password: Optional[str] = Field(None, min_length=8)


class UserResponse(BaseModel):
    """Schema for user response."""
    id: UUID
    email: EmailStr
    full_name: Optional[str]
    is_active: bool
    is_superuser: bool
    created_at: datetime

    model_config = {"from_attributes": True}


class UserLogin(BaseModel):
    """Schema for user login."""
    email: EmailStr
    password: str


class OrganizationUpdate(BaseModel):
    """Schema for updating an organization."""
    name: str = Field(..., min_length=1, max_length=255)


class OrganizationResponse(BaseModel):
    """Schema for organization response."""
    id: UUID
    name: str
    slug: str
    timezone: str = "UTC"
    created_at: datetime
    my_role: Optional[UserRole] = None

    model_config = {"from_attributes": True}


class OrganizationMemberResponse(BaseModel):
    """Schema for organization member response."""
    user_id: UUID
    organization_id: UUID
    role: UserRole
    user: UserResponse

    model_config = {"from_attributes": True}


class MemberCreate(BaseModel):
    """Schema for adding a member to the current organization."""
    email: EmailStr
    full_name: Optional[str] = None
    role: UserRole = UserRole.MEMBER


class MemberUpdate(BaseModel):
    """Schema for changing a member's role or activation."""
    role: Optional[UserRole] = None
    is_active: Optional[bool] = None


class MemberInviteResponse(BaseModel):
    """A member plus the link they use to set their own password."""
    user: UserResponse
    invite_link: str
    expires_in_days: int


class OrganizationApiKeysUpdate(BaseModel):
    """Schema for updating organization SP-API credentials."""
    sp_api_client_id: Optional[str] = None
    sp_api_client_secret: Optional[str] = None
    sp_api_aws_access_key: Optional[str] = None
    sp_api_aws_secret_key: Optional[str] = None
    sp_api_role_arn: Optional[str] = None
    advertising_client_id: Optional[str] = None
    advertising_client_secret: Optional[str] = None


class OrganizationApiKeysResponse(BaseModel):
    """Schema for organization SP-API credentials (masked)."""
    sp_api_client_id: Optional[str] = None
    sp_api_aws_access_key: Optional[str] = None
    sp_api_role_arn: Optional[str] = None
    advertising_client_id: Optional[str] = None
    has_client_secret: bool = False
    has_aws_secret_key: bool = False
    has_advertising_client_secret: bool = False


class PasswordChange(BaseModel):
    """Schema for changing password."""
    current_password: str
    new_password: str = Field(..., min_length=8)


class ForgotPasswordRequest(BaseModel):
    """Schema for requesting a password reset."""
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    """Schema for resetting a password with a token."""
    token: str
    new_password: str = Field(..., min_length=8)


class NotificationPreferences(BaseModel):
    """Schema for notification preferences."""
    daily_digest: bool = True
    alert_emails: bool = True
    sync_notifications: bool = False


class EmailDeliveryStatus(BaseModel):
    """Read model describing whether outbound email can actually be delivered."""
    status: Literal["configured", "missing_credentials", "error"]
    provider: str = "sendgrid"
    sender_verified: Optional[bool] = None
    email_issue: Optional[Literal[
        "missing_credentials", "sender_unverified", "access_denied", "credits_exhausted", "check_unavailable"
    ]] = None
    from_email: Optional[str] = None
    detail: Optional[str] = None


class Token(BaseModel):
    """Schema for JWT token response."""
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class TokenPayload(BaseModel):
    """Schema for JWT token payload."""
    sub: str  # user_id
    exp: int
    type: str  # access or refresh
