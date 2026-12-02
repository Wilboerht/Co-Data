from __future__ import annotations

from .connection import ConnectionMixin
from .users import UsersMixin
from .rounds import RoundsMixin
from .creators import CreatorsMixin
from .creators_import import CreatorsImportMixin
from .reviews import ReviewsMixin
from .cooperation import CooperationMixin
from .leads import LeadsMixin
from .leads_matching import LeadsMatchingMixin
from .costs import CostsMixin
from .audit import AuditMixin
from .backup import BackupMixin
from .maintenance import MaintenanceMixin
from .analytics import AnalyticsMixin

from .email_accounts import EmailAccountsMixin
from .email_campaigns import EmailCampaignsMixin
from .email_outbox import EmailOutboxMixin
from .email_templates import EmailTemplatesMixin
from .email_signature import EmailSignatureMixin
from .email_suppressions import EmailSuppressionsMixin


class Database(
    ConnectionMixin,
    EmailAccountsMixin,
    EmailCampaignsMixin,
    EmailOutboxMixin,
    EmailTemplatesMixin,
    EmailSignatureMixin,
    EmailSuppressionsMixin,
    UsersMixin,
    RoundsMixin,
    CreatorsMixin,
    CreatorsImportMixin,
    ReviewsMixin,
    CooperationMixin,
    LeadsMixin,
    LeadsMatchingMixin,
    CostsMixin,
    AuditMixin,
    BackupMixin,
    MaintenanceMixin,
    AnalyticsMixin,
):
    pass
