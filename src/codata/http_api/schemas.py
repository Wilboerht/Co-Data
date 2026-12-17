# ruff: noqa
from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, Field, StringConstraints

KeywordText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]

class UpdateCreatorRequest(BaseModel):
    status: str | None = Field(None, max_length=40)
    cooperation_status: str | None = Field(None, max_length=40)
    match_direction: str | None = Field(None, max_length=100)
    tags_manual: str | None = Field(None, max_length=500)
    remark: str | None = Field(None, max_length=2000)
    expected_updated_at: str | None = Field(None, max_length=40)
    expected_status: str | None = Field(None, max_length=40)
    expected_cooperation_status: str | None = Field(None, max_length=40)
    expected_cooperation_updated_at: str | None = Field(None, max_length=40)

class BatchItem(BaseModel):
    platform: str = Field(min_length=1, max_length=20)
    user_id: str = Field(min_length=1, max_length=100)
    expected_updated_at: str | None = Field(None, max_length=40)
    expected_status: str | None = Field(None, max_length=40)
    expected_cooperation_status: str | None = Field(None, max_length=40)
    expected_cooperation_updated_at: str | None = Field(None, max_length=40)

class BatchUpdateRequest(UpdateCreatorRequest):
    items: list[BatchItem] = Field(max_length=500)
    set_owner: bool = False
    owner_user_id: int | None = None

class BatchClaimRequest(BaseModel):
    items: list[BatchItem] = Field(min_length=1, max_length=500)

class CooperationUpdateRequest(BaseModel):
    status: str = Field(max_length=40)
    expected_status: str | None = Field(None, max_length=40)
    expected_updated_at: str | None = Field(None, max_length=40)

class CooperationBatchItem(BaseModel):
    platform: str = Field(min_length=1, max_length=20)
    user_id: str = Field(min_length=1, max_length=100)
    expected_status: str | None = Field(None, max_length=40)
    expected_updated_at: str | None = Field(None, max_length=40)

class CooperationBatchRequest(BaseModel):
    status: str = Field(max_length=40)
    items: list[CooperationBatchItem] = Field(min_length=1, max_length=500)

class CooperationCaseCreateRequest(BaseModel):
    platform: str = Field(min_length=1, max_length=20)
    user_id: str = Field(min_length=1, max_length=100)
    status: str | None = Field(None, max_length=40)
    note: str | None = Field(None, max_length=5000)

class CooperationCaseStatusRequest(BaseModel):
    status: str = Field(min_length=1, max_length=40)
    note: str | None = Field(None, max_length=5000)
    expected_updated_at: str | None = Field(None, max_length=60)

class CooperationCaseSummaryRequest(BaseModel):
    summary: str = Field("", max_length=5000)
    expected_updated_at: str | None = Field(None, max_length=60)

class CooperationCaseNoteRequest(BaseModel):
    note: str = Field(min_length=1, max_length=5000)

class CooperationWorkRequest(BaseModel):
    platform: str = Field("", max_length=40)
    url: str = Field(min_length=1, max_length=2000)
    title: str = Field("", max_length=500)
    published_at: str = Field("", max_length=40)
    note: str = Field("", max_length=2000)

class CooperationCompleteRequest(BaseModel):
    note: str | None = Field(None, max_length=5000)
    expected_updated_at: str | None = Field(None, max_length=60)
    works: list[CooperationWorkRequest] = Field(default_factory=list, max_length=50)

class CooperationCorrectionRequest(BaseModel):
    status: str = Field(min_length=1, max_length=40)
    note: str = Field(min_length=1, max_length=5000)

class LeadCreateRequest(BaseModel):
    platform: str = Field("xhs", min_length=1, max_length=20)
    nickname: str = Field("", max_length=200)
    account_id: str = Field("", max_length=200)
    platform_handle: str = Field("", max_length=200)
    profile_url: str = Field("", max_length=2000)
    raw_title: str = Field("", max_length=500)
    source: str = Field("manual", max_length=30)
    source_round_id: int | None = None
    owner_user_id: int | None = None
    raw_json: dict[str, Any] | None = None

class LeadUpdateRequest(BaseModel):
    platform: str | None = Field(None, min_length=1, max_length=20)
    nickname: str | None = Field(None, max_length=200)
    account_id: str | None = Field(None, max_length=200)
    platform_handle: str | None = Field(None, max_length=200)
    profile_url: str | None = Field(None, max_length=2000)
    raw_title: str | None = Field(None, max_length=500)
    source: str | None = Field(None, max_length=30)
    source_round_id: int | None = None
    owner_user_id: int | None = None
    status: str | None = Field(None, max_length=30)
    expected_updated_at: str | None = Field(None, max_length=80)

class LeadVerifyRequest(BaseModel):
    provider: str = Field("auto", min_length=1, max_length=20)
    account_id: str | None = Field(None, max_length=200)
    platform_handle: str | None = Field(None, max_length=200)
    profile_url: str | None = Field(None, max_length=2000)
    apply: bool = False
    confirm_mismatch: bool = False

class LeadBulkRequest(BaseModel):
    items: list[LeadCreateRequest] = Field(min_length=1, max_length=500)

class LeadAssignRequest(BaseModel):
    owner_user_id: int | None = None

class CreatorAssignRequest(BaseModel):
    owner_user_id: int | None = None

class LeadConvertRequest(BaseModel):
    account_id: str = Field("", max_length=200)
    platform_handle: str = Field("", max_length=200)
    profile_url: str = Field("", max_length=2000)
    fetch: bool = True
    provider: str = Field("auto", min_length=1, max_length=20)
    confirm_mismatch: bool = False

class CreateRoundRequest(BaseModel):
    keywords: list[KeywordText] = Field(min_length=1, max_length=50)
    category: str | None = Field(None, max_length=40)
    pages: int = Field(1, ge=1, le=20)
    max_creators: int | None = Field(20, ge=0, le=500)
    name: str | None = Field(None, max_length=100)
    platform: str = Field("xhs", min_length=1, max_length=20)
    provider: str = Field("auto", min_length=1, max_length=20)
    provider_fallback: bool = True
    collection_mode: str = Field("pages", pattern="^(pages|target_new)$")
    refresh_users: bool = False
    start: bool = True

class RunRoundRequest(BaseModel):
    refresh_users: bool = False
    force: bool = False
    provider: str | None = Field(None, min_length=1, max_length=20)

class PurgeRoundRequest(BaseModel):
    confirm_name: str = Field(min_length=1, max_length=100)

class DeleteCooperationCaseRequest(BaseModel):
    confirm: bool = False

class KeywordCreateRequest(BaseModel):
    word: KeywordText
    category: str | None = Field(None, max_length=40)
    enabled: bool = True

class KeywordUpdateRequest(BaseModel):
    category: str | None = Field(None, max_length=40)
    enabled: bool | None = None

class DataflowTokenRequest(BaseModel):
    token: str = Field(min_length=1, max_length=4000)
    verify: bool = True

class RnoteTokenRequest(BaseModel):
    token: str = Field(min_length=1, max_length=4000)
    verify: bool = True

class EmailPublicUrlRequest(BaseModel):
    public_url: str = Field(default="", max_length=500)

class ProviderTokenRequest(BaseModel):
    token: str = Field(min_length=1, max_length=4000)
    verify: bool = True

class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)

class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=1, max_length=200)

class UserCreateRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)
    role: str = Field(default="member", max_length=20)
    can_collect: bool = False
    can_edit_leads: bool = False
    can_send_email: bool = False

class UserUpdateRequest(BaseModel):
    role: str | None = Field(None, max_length=20)
    disabled: bool | None = None
    can_collect: bool | None = None
    can_edit_leads: bool | None = None
    can_send_email: bool | None = None

class UserResetPasswordRequest(BaseModel):
    new_password: str = Field(min_length=1, max_length=200)

class EmailAccountCreateRequest(BaseModel):
    scope: str = Field(default="personal", max_length=20)
    label: str = Field(default="", max_length=80)
    from_name: str = Field(default="", max_length=80)
    from_email: str = Field(min_length=3, max_length=254)
    reply_to: str = Field(default="", max_length=254)
    host: str = Field(default="smtp.qiye.aliyun.com", min_length=1, max_length=253)
    port: int = Field(default=465, ge=1, le=65535)
    security: str = Field(default="ssl", max_length=20)
    username: str = Field(default="", max_length=200)
    password: str = Field(min_length=1, max_length=500)
    auth_method: str = Field(default="password", max_length=30)
    oauth_tenant_id: str = Field(default="", max_length=100)
    oauth_client_id: str = Field(default="", max_length=100)
    daily_limit: int = Field(default=0, ge=0, le=500)
    min_interval_seconds: int = Field(default=60, ge=1, le=3600)
    template_subject: str = Field(default="", max_length=200)
    template_body: str = Field(default="", max_length=20000)
    sender_title: str = Field(default="", max_length=80)
    sender_wechat: str = Field(default="", max_length=80)
    sender_contact_name: str = Field(default="", max_length=80)
    timezone: str = Field(default="Asia/Shanghai", max_length=64)
    window_start: str = Field(default="09:00", max_length=5)
    window_end: str = Field(default="18:00", max_length=5)
    weekdays: list[int] = Field(default_factory=lambda: [1, 2, 3, 4, 5])
    jitter_seconds: int = Field(default=30, ge=0, le=600)
    auto_mark_contacted: bool = True

class EmailAccountUpdateRequest(BaseModel):
    label: str | None = Field(None, max_length=80)
    from_name: str | None = Field(None, max_length=80)
    from_email: str | None = Field(None, max_length=254)
    reply_to: str | None = Field(None, max_length=254)
    host: str | None = Field(None, max_length=253)
    port: int | None = Field(None, ge=1, le=65535)
    security: str | None = Field(None, max_length=20)
    username: str | None = Field(None, max_length=200)
    password: str | None = Field(None, max_length=500)
    auth_method: str | None = Field(None, max_length=30)
    oauth_tenant_id: str | None = Field(None, max_length=100)
    oauth_client_id: str | None = Field(None, max_length=100)
    daily_limit: int | None = Field(None, ge=0, le=500)
    min_interval_seconds: int | None = Field(None, ge=1, le=3600)
    template_subject: str | None = Field(None, max_length=200)
    template_body: str | None = Field(None, max_length=20000)
    sender_title: str | None = Field(None, max_length=80)
    sender_wechat: str | None = Field(None, max_length=80)
    sender_contact_name: str | None = Field(None, max_length=80)
    timezone: str | None = Field(None, max_length=64)
    window_start: str | None = Field(None, max_length=5)
    window_end: str | None = Field(None, max_length=5)
    weekdays: list[int] | None = None
    jitter_seconds: int | None = Field(None, ge=0, le=600)
    auto_mark_contacted: bool | None = None
    enabled: bool | None = None

class EmailAccountTestRequest(BaseModel):
    send_test_to: str = Field(default="", max_length=254)

class EmailTemplateCreateRequest(BaseModel):
    name: str = Field(default="", max_length=80)
    subject: str = Field(default="", max_length=200)
    body: str = Field(default="", max_length=20000)
    scope: str = Field(default="personal", max_length=20)
    is_default: bool = False

class EmailTemplateRecordUpdateRequest(BaseModel):
    name: str = Field(default="", max_length=80)
    subject: str = Field(default="", max_length=200)
    body: str = Field(default="", max_length=20000)

class EmailTemplateUpdateRequest(BaseModel):
    subject: str = Field(default="", max_length=200)
    body: str = Field(default="", max_length=20000)

class EmailTemplateTestRequest(BaseModel):
    account_id: int = Field(ge=1)
    to_email: str = Field(min_length=3, max_length=254)
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20000)

class EmailSignatureUpdateRequest(BaseModel):
    enabled: bool = True
    brand_name: str = Field(default="", max_length=120)
    tagline: str = Field(default="", max_length=200)
    website: str = Field(default="", max_length=500)
    contact_email: str = Field(default="", max_length=254)
    contact_phone: str = Field(default="", max_length=60)
    contact_wechat: str = Field(default="", max_length=80)
    address: str = Field(default="", max_length=300)
    footer_text: str = Field(default="", max_length=300)
    accent_color: str = Field(default="#1c1917", max_length=7)

class CreatorEmailCreateRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    label: str = Field(default="", max_length=80)
    is_primary: bool = False

class EmailRecipientInput(BaseModel):
    platform: str = Field(min_length=1, max_length=20)
    user_id: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=254)
    nickname: str = Field(default="", max_length=120)





class EmailSuppressionCreateRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    reason: str = Field(default="", max_length=200)

class EmailOutboxRecipient(BaseModel):
    platform: str = Field(min_length=1, max_length=40)
    user_id: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=254)
    nickname: str = Field(default="", max_length=120)

class EmailOutboxSendRequest(BaseModel):
    account_id: int
    template_id: int | None = None
    recipients: list[EmailOutboxRecipient] = Field(min_length=1, max_length=200)

class EmailRetryRequest(BaseModel):
    confirm_unknown: bool = False

class EmailUnknownResolveRequest(BaseModel):
    delivered: bool
