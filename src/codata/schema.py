from __future__ import annotations

SCHEMA = """
CREATE TABLE IF NOT EXISTS rounds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    category TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    pages INTEGER NOT NULL DEFAULT 1,
    max_creators INTEGER,
    platform TEXT NOT NULL DEFAULT 'xhs',
    provider TEXT NOT NULL DEFAULT 'auto',
    provider_fallback INTEGER NOT NULL DEFAULT 1,
    collection_mode TEXT NOT NULL DEFAULT 'pages',
    started_at TEXT,
    finished_at TEXT,
    cost_tokens INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    archived_at TEXT,
    latest_run_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS keywords (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    word TEXT NOT NULL UNIQUE,
    category TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS round_keywords (
    round_id INTEGER NOT NULL,
    keyword_id INTEGER NOT NULL,
    pages INTEGER,
    PRIMARY KEY (round_id, keyword_id)
);

CREATE TABLE IF NOT EXISTS notes (
    platform TEXT NOT NULL,
    note_id TEXT NOT NULL,
    author_id TEXT,
    title TEXT,
    desc TEXT,
    note_type TEXT,
    published_at INTEGER,
    liked INTEGER NOT NULL DEFAULT 0,
    collected INTEGER NOT NULL DEFAULT 0,
    comments INTEGER NOT NULL DEFAULT 0,
    shares INTEGER NOT NULL DEFAULT 0,
    url TEXT,
    hashtags TEXT,
    raw_json TEXT,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    PRIMARY KEY (platform, note_id)
);

CREATE TABLE IF NOT EXISTS note_hits (
    round_id INTEGER NOT NULL,
    platform TEXT NOT NULL,
    note_id TEXT NOT NULL,
    keyword TEXT NOT NULL,
    page INTEGER,
    rank INTEGER,
    last_run_id INTEGER,
    PRIMARY KEY (round_id, platform, note_id, keyword)
);

CREATE TABLE IF NOT EXISTS creators (
    platform TEXT NOT NULL,
    user_id TEXT NOT NULL,
    red_id TEXT,
    nickname TEXT,
    avatar TEXT,
    fans INTEGER,
    follows INTEGER,
    liked INTEGER,
    collected INTEGER,
    posted INTEGER,
    interaction INTEGER,
    desc TEXT,
    tags_json TEXT,
    ip_location TEXT,
    verify_info TEXT,
    profile_url TEXT,
    fetched_at TEXT,
    created_at TEXT,
    raw_json TEXT,
    follow_up_user_id INTEGER,
    followed_at TEXT,
    cooperation_status TEXT,
    cooperation_updated_at TEXT,
    cooperation_count INTEGER NOT NULL DEFAULT 0,
    cooperation_last_completed_at TEXT,
    cooperation_case_id INTEGER,
    cooperation_reset_at TEXT,
    PRIMARY KEY (platform, user_id)
);

CREATE TABLE IF NOT EXISTS creator_rounds (
    round_id INTEGER NOT NULL,
    platform TEXT NOT NULL,
    user_id TEXT NOT NULL,
    source_keywords TEXT,
    source_labels TEXT,
    sample_notes INTEGER NOT NULL DEFAULT 0,
    sample_likes INTEGER NOT NULL DEFAULT 0,
    sample_collected INTEGER NOT NULL DEFAULT 0,
    sample_comments INTEGER NOT NULL DEFAULT 0,
    sample_interactions INTEGER NOT NULL DEFAULT 0,
    top_note_id TEXT,
    auto_tags TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    match_direction TEXT,
    tags_manual TEXT,
    remark TEXT,
    data_round TEXT,
    tier_label TEXT,
    account_id TEXT,
    target_new INTEGER NOT NULL DEFAULT 0,
    owner_user_id INTEGER,
    claimed_at TEXT,
    cooperation_platform TEXT,
    raw_title TEXT,
    created_at TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (round_id, platform, user_id)
);

CREATE TABLE IF NOT EXISTS cooperation_cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL,
    user_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    status TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    status_updated_at TEXT NOT NULL,
    completed_at TEXT,
    closed_at TEXT,
    created_by INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (platform, user_id, seq)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_cooperation_cases_one_open
ON cooperation_cases (platform, user_id)
WHERE status IN ('not_contacted', 'contacted', 'negotiating', 'cooperating');
CREATE INDEX IF NOT EXISTS idx_cooperation_cases_creator
ON cooperation_cases (platform, user_id, seq DESC);
CREATE INDEX IF NOT EXISTS idx_cooperation_cases_status
ON cooperation_cases (status);

CREATE TABLE IF NOT EXISTS cooperation_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    status_from TEXT,
    status_to TEXT,
    note TEXT,
    metadata TEXT,
    actor_user_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cooperation_events_case
ON cooperation_events (case_id, id);

CREATE TABLE IF NOT EXISTS cooperation_attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL,
    event_id INTEGER,
    original_name TEXT NOT NULL,
    storage_key TEXT NOT NULL,
    content_type TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'other',
    description TEXT NOT NULL DEFAULT '',
    uploaded_by INTEGER,
    created_at TEXT NOT NULL,
    deleted_at TEXT,
    deleted_by INTEGER
);

CREATE INDEX IF NOT EXISTS idx_cooperation_attachments_case
ON cooperation_attachments (case_id, id);
CREATE INDEX IF NOT EXISTS idx_cooperation_attachments_event
ON cooperation_attachments (event_id);

CREATE TABLE IF NOT EXISTS cooperation_works (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL,
    platform TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    published_at TEXT,
    note TEXT NOT NULL DEFAULT '',
    created_by INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    deleted_by INTEGER
);

CREATE INDEX IF NOT EXISTS idx_cooperation_works_case
ON cooperation_works (case_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_cooperation_works_active_url
ON cooperation_works (case_id, url)
WHERE deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL DEFAULT 'xhs',
    nickname TEXT,
    account_id TEXT,
    platform_handle TEXT,
    identity_status TEXT NOT NULL DEFAULT 'unverified',
    identity_confidence TEXT NOT NULL DEFAULT '',
    identity_provider TEXT NOT NULL DEFAULT '',
    identity_checked_at TEXT,
    identity_note TEXT NOT NULL DEFAULT '',
    profile_url TEXT,
    raw_title TEXT,
    source TEXT NOT NULL DEFAULT 'manual',
    source_round_id INTEGER,
    owner_user_id INTEGER,
    status TEXT NOT NULL DEFAULT 'unverified',
    legacy_user_id TEXT,
    raw_json TEXT,
    created_by INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    converted_platform TEXT,
    converted_user_id TEXT,
    converted_at TEXT,
    conversion_lock TEXT,
    conversion_locked_at TEXT,
    matched_platform TEXT,
    matched_user_id TEXT,
    matched_round_id INTEGER,
    matched_at TEXT,
    match_confidence TEXT
);

CREATE TABLE IF NOT EXISTS lead_identity_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    old_user_id TEXT,
    new_user_id TEXT,
    old_handle TEXT,
    new_handle TEXT,
    provider TEXT,
    confidence TEXT,
    status TEXT NOT NULL,
    note TEXT,
    actor_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lead_rounds (
    lead_id INTEGER NOT NULL,
    round_id INTEGER NOT NULL,
    source_keywords TEXT,
    raw_title TEXT,
    data_round TEXT,
    top_note_id TEXT,
    sample_notes INTEGER NOT NULL DEFAULT 0,
    sample_likes INTEGER NOT NULL DEFAULT 0,
    sample_collected INTEGER NOT NULL DEFAULT 0,
    sample_comments INTEGER NOT NULL DEFAULT 0,
    sample_interactions INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (lead_id, round_id)
);

CREATE TABLE IF NOT EXISTS lead_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER NOT NULL,
    provider TEXT,
    query TEXT,
    candidate_user_id TEXT,
    candidate_nickname TEXT,
    candidate_profile_url TEXT,
    confidence TEXT,
    status TEXT NOT NULL,
    error TEXT,
    cost INTEGER NOT NULL DEFAULT 0,
    cost_native REAL NOT NULL DEFAULT 0,
    cost_currency TEXT NOT NULL DEFAULT 'token',
    round_id INTEGER,
    created_by INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_leads_status_owner ON leads (status, owner_user_id);
CREATE INDEX IF NOT EXISTS idx_leads_platform ON leads (platform, status);
CREATE INDEX IF NOT EXISTS idx_leads_round ON leads (source_round_id);
CREATE INDEX IF NOT EXISTS idx_leads_updated ON leads (updated_at);
CREATE INDEX IF NOT EXISTS idx_leads_account ON leads (platform, account_id);
CREATE INDEX IF NOT EXISTS idx_leads_profile ON leads (platform, profile_url);
CREATE INDEX IF NOT EXISTS idx_lead_rounds_round ON lead_rounds (round_id, lead_id);
CREATE INDEX IF NOT EXISTS idx_lead_attempts_lead ON lead_attempts (lead_id, id);
CREATE INDEX IF NOT EXISTS idx_lead_identity_events_lead ON lead_identity_events (lead_id, id);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    round_id INTEGER,
    status TEXT NOT NULL DEFAULT 'pending',
    stage TEXT,
    progress_done INTEGER NOT NULL DEFAULT 0,
    progress_total INTEGER NOT NULL DEFAULT 0,
    cost INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    pid INTEGER,
    created_by INTEGER,
    cancelled_by INTEGER,
    cancelled_at TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    heartbeat_at TEXT
);

CREATE TABLE IF NOT EXISTS api_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    round_id INTEGER,
    job_id INTEGER,
    platform TEXT,
    provider TEXT NOT NULL DEFAULT 'dataflow',
    kind TEXT,
    path TEXT,
    params TEXT,
    code INTEGER,
    cost INTEGER NOT NULL DEFAULT 0,
    cost_native REAL NOT NULL DEFAULT 0,
    cost_currency TEXT NOT NULL DEFAULT 'token',
    estimated_cost INTEGER NOT NULL DEFAULT 0,
    attempt INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'ok',
    error TEXT,
    duration_ms INTEGER,
    raw_file TEXT,
    ts TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notes_author ON notes (platform, author_id);
CREATE INDEX IF NOT EXISTS idx_note_hits_round ON note_hits (round_id, platform, note_id);
CREATE INDEX IF NOT EXISTS idx_creator_rounds_round ON creator_rounds (round_id, platform, user_id);
CREATE INDEX IF NOT EXISTS idx_creator_rounds_status ON creator_rounds (round_id, platform, status);
CREATE INDEX IF NOT EXISTS idx_creator_rounds_direction ON creator_rounds (round_id, platform, match_direction);
CREATE INDEX IF NOT EXISTS idx_creator_rounds_data_round ON creator_rounds (round_id, platform, data_round);
CREATE INDEX IF NOT EXISTS idx_creator_rounds_tier ON creator_rounds (round_id, platform, tier_label);
CREATE INDEX IF NOT EXISTS idx_creator_rounds_updated ON creator_rounds (round_id, platform, updated_at);
CREATE INDEX IF NOT EXISTS idx_creators_fans ON creators (platform, fans);
CREATE INDEX IF NOT EXISTS idx_api_calls_round ON api_calls (round_id);
CREATE INDEX IF NOT EXISTS idx_api_calls_ts ON api_calls (ts);
CREATE INDEX IF NOT EXISTS idx_creator_rounds_likes ON creator_rounds (round_id, sample_likes);
CREATE INDEX IF NOT EXISTS idx_creator_rounds_account ON creator_rounds (platform, account_id);
CREATE INDEX IF NOT EXISTS idx_creators_red_id ON creators (platform, red_id);
CREATE INDEX IF NOT EXISTS idx_jobs_round ON jobs (round_id);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT,
    auth_source TEXT NOT NULL DEFAULT 'password',
    external_id TEXT,
    role TEXT NOT NULL DEFAULT 'member',
    disabled INTEGER NOT NULL DEFAULT 0,
    can_collect INTEGER NOT NULL DEFAULT 0,
    can_edit_leads INTEGER NOT NULL DEFAULT 0,
    can_send_email INTEGER NOT NULL DEFAULT 0,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    csrf_token TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    ip TEXT,
    user_agent TEXT
);

CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions (user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions (expires_at);


CREATE TABLE IF NOT EXISTS email_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL DEFAULT 'personal',
    owner_user_id INTEGER,
    label TEXT NOT NULL DEFAULT '',
    from_name TEXT NOT NULL DEFAULT '',
    from_email TEXT NOT NULL,
    reply_to TEXT NOT NULL DEFAULT '',
    host TEXT NOT NULL,
    port INTEGER NOT NULL,
    security TEXT NOT NULL DEFAULT 'starttls',
    username TEXT NOT NULL,
    password_encrypted TEXT NOT NULL,
    key_fingerprint TEXT NOT NULL DEFAULT '',
    auth_method TEXT NOT NULL DEFAULT 'password',
    oauth_tenant_id TEXT NOT NULL DEFAULT '',
    oauth_client_id TEXT NOT NULL DEFAULT '',
    daily_limit INTEGER NOT NULL DEFAULT 0,
    min_interval_seconds INTEGER NOT NULL DEFAULT 60,
    template_subject TEXT NOT NULL DEFAULT '',
    template_body TEXT NOT NULL DEFAULT '',
    sender_title TEXT NOT NULL DEFAULT '',
    sender_wechat TEXT NOT NULL DEFAULT '',
    sender_contact_name TEXT NOT NULL DEFAULT '',
    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    window_start TEXT NOT NULL DEFAULT '09:00',
    window_end TEXT NOT NULL DEFAULT '18:00',
    weekdays TEXT NOT NULL DEFAULT '[1,2,3,4,5]',
    jitter_seconds INTEGER NOT NULL DEFAULT 30,
    auto_mark_contacted INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_test_at TEXT,
    last_test_error TEXT,
    auth_failed_at TEXT,
    auth_error TEXT NOT NULL DEFAULT '',
    created_by INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_email_accounts_owner ON email_accounts (owner_user_id);
CREATE TABLE IF NOT EXISTS email_template (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    subject TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    updated_by INTEGER,
    updated_at TEXT NOT NULL DEFAULT ''
);

INSERT OR IGNORE INTO email_template (id) VALUES (1);
CREATE TABLE IF NOT EXISTS email_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT 'shared',
    owner_user_id INTEGER,
    is_default INTEGER NOT NULL DEFAULT 0,
    created_by INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_email_templates_owner
ON email_templates (owner_user_id, is_default, updated_at);


CREATE TABLE IF NOT EXISTS email_signature (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    enabled INTEGER NOT NULL DEFAULT 0,
    brand_name TEXT NOT NULL DEFAULT '',
    tagline TEXT NOT NULL DEFAULT '',
    website TEXT NOT NULL DEFAULT '',
    contact_email TEXT NOT NULL DEFAULT '',
    contact_phone TEXT NOT NULL DEFAULT '',
    contact_wechat TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    footer_text TEXT NOT NULL DEFAULT '',
    accent_color TEXT NOT NULL DEFAULT '#1c1917',
    logo_path TEXT NOT NULL DEFAULT '',
    logo_content_type TEXT NOT NULL DEFAULT '',
    updated_by INTEGER,
    updated_at TEXT NOT NULL DEFAULT ''
);

INSERT OR IGNORE INTO email_signature (id) VALUES (1);

CREATE INDEX IF NOT EXISTS idx_email_accounts_scope ON email_accounts (scope, enabled);

CREATE TABLE IF NOT EXISTS creator_emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL,
    user_id TEXT NOT NULL,
    email TEXT NOT NULL,
    email_normalized TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual',
    is_primary INTEGER NOT NULL DEFAULT 0,
    last_sent_at TEXT,
    created_by INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (platform, user_id, email_normalized)
);

CREATE INDEX IF NOT EXISTS idx_creator_emails_creator
ON creator_emails (platform, user_id);
CREATE INDEX IF NOT EXISTS idx_creator_emails_email
ON creator_emails (email_normalized);
CREATE UNIQUE INDEX IF NOT EXISTS idx_creator_emails_primary
ON creator_emails (platform, user_id) WHERE is_primary = 1;


CREATE TABLE IF NOT EXISTS email_campaigns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT '',
    account_id INTEGER NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'draft',
    scheduled_start TEXT,
    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    window_start TEXT NOT NULL DEFAULT '09:00',
    window_end TEXT NOT NULL DEFAULT '18:00',
    weekdays TEXT NOT NULL DEFAULT '[1,2,3,4,5]',
    interval_seconds INTEGER NOT NULL DEFAULT 60,
    jitter_seconds INTEGER NOT NULL DEFAULT 30,
    daily_limit INTEGER NOT NULL DEFAULT 20,
    auto_mark_contacted INTEGER NOT NULL DEFAULT 1,
    created_by INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    paused_reason TEXT NOT NULL DEFAULT '',
    policy_mode TEXT NOT NULL DEFAULT 'campaign'
);

CREATE INDEX IF NOT EXISTS idx_email_campaigns_status
ON email_campaigns (status, scheduled_start);
CREATE INDEX IF NOT EXISTS idx_email_campaigns_creator
ON email_campaigns (created_by, id);

CREATE TABLE IF NOT EXISTS email_recipients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL,
    creator_platform TEXT NOT NULL,
    creator_user_id TEXT NOT NULL,
    creator_nickname TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL,
    email_normalized TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    manual_retries INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    last_attempt_at TEXT,
    claimed_at TEXT,
    sent_at TEXT,
    sent_date TEXT,
    message_id TEXT NOT NULL DEFAULT '',
    error_code TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (campaign_id, creator_platform, creator_user_id)
);

CREATE INDEX IF NOT EXISTS idx_email_recipients_sent_date
ON email_recipients (sent_date);
CREATE INDEX IF NOT EXISTS idx_email_recipients_claimed
ON email_recipients (status, claimed_at);

CREATE TABLE IF NOT EXISTS email_creator_state (
    platform TEXT NOT NULL,
    user_id TEXT NOT NULL,
    recipient_id INTEGER,
    campaign_id INTEGER,
    status TEXT NOT NULL,
    error_code TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    manual_retries INTEGER NOT NULL DEFAULT 0,
    sent_at TEXT,
    sent_date TEXT,
    next_attempt_at TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (platform, user_id)
);
CREATE INDEX IF NOT EXISTS idx_email_creator_state_status
ON email_creator_state (status);
CREATE INDEX IF NOT EXISTS idx_email_creator_state_recipient
ON email_creator_state (recipient_id);
CREATE INDEX IF NOT EXISTS idx_email_creator_state_campaign
ON email_creator_state (campaign_id);
CREATE INDEX IF NOT EXISTS idx_email_recipients_campaign
ON email_recipients (campaign_id, status, id);
CREATE INDEX IF NOT EXISTS idx_email_recipients_due
ON email_recipients (status, next_attempt_at);

CREATE TABLE IF NOT EXISTS email_campaign_skips (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL,
    creator_platform TEXT NOT NULL,
    creator_user_id TEXT NOT NULL,
    email_normalized TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (campaign_id, creator_platform, creator_user_id, email_normalized, reason)
);

CREATE INDEX IF NOT EXISTS idx_email_campaign_skips_campaign
ON email_campaign_skips (campaign_id, id);

CREATE TABLE IF NOT EXISTS round_cost_totals (
    round_id INTEGER PRIMARY KEY,
    total INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_cost_totals (
    job_id INTEGER PRIMARY KEY,
    round_id INTEGER,
    total INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS email_suppressions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL,
    email_normalized TEXT NOT NULL UNIQUE,
    reason TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual',
    created_by INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_email_suppressions_email
ON email_suppressions (email_normalized);


CREATE TABLE IF NOT EXISTS email_worker_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    owner TEXT NOT NULL DEFAULT '',
    heartbeat_at TEXT,
    last_tick_at TEXT,
    last_error TEXT NOT NULL DEFAULT ''
);



CREATE INDEX IF NOT EXISTS idx_email_recipients_email_sent
ON email_recipients (email_normalized, status, sent_at);
CREATE INDEX IF NOT EXISTS idx_email_recipients_creator_sent
ON email_recipients (creator_platform, creator_user_id, status, sent_at);
CREATE INDEX IF NOT EXISTS idx_email_recipients_creator_latest
ON email_recipients (creator_platform, creator_user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_creator_emails_primary_order
ON creator_emails (platform, user_id, is_primary DESC, id);

CREATE TABLE IF NOT EXISTS email_unsubscribe_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,
    email TEXT NOT NULL,
    email_normalized TEXT NOT NULL,
    creator_platform TEXT NOT NULL DEFAULT '',
    creator_user_id TEXT NOT NULL DEFAULT '',
    campaign_id INTEGER,
    recipient_id INTEGER,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_email_unsubscribe_email
ON email_unsubscribe_tokens (email_normalized, expires_at);

CREATE TABLE IF NOT EXISTS backfill_attempts (
    platform TEXT NOT NULL,
    user_id TEXT NOT NULL,
    status TEXT NOT NULL,
    query TEXT,
    matched_user_id TEXT,
    error TEXT,
    attempted_at TEXT NOT NULL,
    PRIMARY KEY (platform, user_id)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    action TEXT NOT NULL,
    target TEXT,
    ip TEXT,
    user_agent TEXT,
    details TEXT,
    ts TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log (ts);
CREATE INDEX IF NOT EXISTS idx_audit_action_ts ON audit_log (action, ts);
CREATE INDEX IF NOT EXISTS idx_audit_target ON audit_log (target, id);

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL,
    app_version TEXT NOT NULL,
    checksum TEXT NOT NULL,
    duration_ms INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS creator_round_sources (
    round_id INTEGER NOT NULL,
    platform TEXT NOT NULL,
    user_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (round_id, platform, user_id, kind, value)
);

CREATE INDEX IF NOT EXISTS idx_crs_creator_kind
ON creator_round_sources (platform, user_id, kind, value);
CREATE INDEX IF NOT EXISTS idx_crs_round_kind
ON creator_round_sources (round_id, kind, value);
CREATE INDEX IF NOT EXISTS idx_crs_kind_value
ON creator_round_sources (kind, value);

CREATE TRIGGER IF NOT EXISTS trg_creator_round_sources_insert
AFTER INSERT ON creator_rounds
BEGIN
    DELETE FROM creator_round_sources
    WHERE round_id = NEW.round_id AND platform = NEW.platform AND user_id = NEW.user_id;
    INSERT OR IGNORE INTO creator_round_sources (round_id, platform, user_id, kind, value)
    SELECT NEW.round_id, NEW.platform, NEW.user_id, 'keyword', TRIM(je.value)
    FROM json_each(CASE WHEN json_valid(NEW.source_keywords)
                        THEN NEW.source_keywords ELSE '[]' END) AS je
    WHERE TRIM(COALESCE(je.value, '')) != '';
    INSERT OR IGNORE INTO creator_round_sources (round_id, platform, user_id, kind, value)
    SELECT NEW.round_id, NEW.platform, NEW.user_id, 'label', TRIM(je.value)
    FROM json_each(CASE WHEN json_valid(NEW.source_labels)
                        THEN NEW.source_labels ELSE '[]' END) AS je
    WHERE TRIM(COALESCE(je.value, '')) != '';
END;

CREATE TRIGGER IF NOT EXISTS trg_creator_round_sources_update
AFTER UPDATE OF round_id, platform, user_id, source_keywords, source_labels ON creator_rounds
BEGIN
    DELETE FROM creator_round_sources
    WHERE round_id = OLD.round_id AND platform = OLD.platform AND user_id = OLD.user_id;
    INSERT OR IGNORE INTO creator_round_sources (round_id, platform, user_id, kind, value)
    SELECT NEW.round_id, NEW.platform, NEW.user_id, 'keyword', TRIM(je.value)
    FROM json_each(CASE WHEN json_valid(NEW.source_keywords)
                        THEN NEW.source_keywords ELSE '[]' END) AS je
    WHERE TRIM(COALESCE(je.value, '')) != '';
    INSERT OR IGNORE INTO creator_round_sources (round_id, platform, user_id, kind, value)
    SELECT NEW.round_id, NEW.platform, NEW.user_id, 'label', TRIM(je.value)
    FROM json_each(CASE WHEN json_valid(NEW.source_labels)
                        THEN NEW.source_labels ELSE '[]' END) AS je
    WHERE TRIM(COALESCE(je.value, '')) != '';
END;

CREATE TRIGGER IF NOT EXISTS trg_creator_round_sources_delete
AFTER DELETE ON creator_rounds
BEGIN
    DELETE FROM creator_round_sources
    WHERE round_id = OLD.round_id AND platform = OLD.platform AND user_id = OLD.user_id;
END;
"""
