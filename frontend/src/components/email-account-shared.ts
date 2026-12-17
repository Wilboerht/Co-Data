import type { EmailAccountInput } from "@/shared/types";

export const SMTP_PRESETS = [
  { value: "aliyun_qiye", label: "阿里企业邮箱（默认）", host: "smtp.qiye.aliyun.com", port: 465, security: "ssl", auth_method: "password" },
  { value: "qq", label: "QQ 邮箱", host: "smtp.qq.com", port: 465, security: "ssl", auth_method: "password" },
  { value: "163", label: "163 邮箱", host: "smtp.163.com", port: 465, security: "ssl", auth_method: "password" },
  { value: "gmail", label: "Gmail", host: "smtp.gmail.com", port: 465, security: "ssl", auth_method: "password" },
  {
    value: "outlook",
    label: "Microsoft 365（企业邮箱，OAuth）",
    host: "smtp.office365.com",
    port: 587,
    security: "starttls",
    auth_method: "microsoft_oauth",
  },
  { value: "custom", label: "自定义 SMTP", host: "", port: 587, security: "starttls", auth_method: "password" },
] as const;

export const DEFAULT_SMTP_PRESET = SMTP_PRESETS[0];

export function smtpPresetForAccount(account: {
  host: string;
  port: number;
  security: string;
  auth_method: string;
}) {
  const matched = SMTP_PRESETS.find(
    (item) =>
      item.value !== "custom" &&
      item.host === account.host &&
      item.port === account.port &&
      item.security === account.security &&
      item.auth_method === account.auth_method,
  );
  return matched?.value ?? "custom";
}

export const WEEKDAYS = [
  { value: 1, label: "一" },
  { value: 2, label: "二" },
  { value: 3, label: "三" },
  { value: 4, label: "四" },
  { value: 5, label: "五" },
  { value: 6, label: "六" },
  { value: 7, label: "日" },
];

export const DEFAULT_TIMEZONE =
  Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Shanghai";

export function weekdayPreset(days: number[]): string {
  const key = [...new Set(days)].sort((a, b) => a - b).join(",");
  if (key === "1,2,3,4,5") return "workdays";
  if (key === "1,2,3,4,5,6,7") return "everyday";
  if (key === "1,2,3,4,5,6") return "mon_sat";
  if (key === "6,7") return "weekend";
  return "custom";
}

export function summarizeWeekdays(days: number[]): string {
  const sorted = [...new Set(days)].sort((a, b) => a - b);
  if (!sorted.length) return "未选择发送日";
  if (sorted.join(",") === "1,2,3,4,5") return "工作日";
  if (sorted.join(",") === "1,2,3,4,5,6,7") return "每天";
  return sorted
    .map(
      (day) => `周${WEEKDAYS.find((item) => item.value === day)?.label || day}`,
    )
    .join("、");
}

export function emptyAccountForm(scope: string): EmailAccountInput {
  return {
    scope,
    label: "",
    from_name: "",
    from_email: "",
    reply_to: "",
    host: DEFAULT_SMTP_PRESET.host,
    port: DEFAULT_SMTP_PRESET.port,
    security: DEFAULT_SMTP_PRESET.security,
    username: "",
    password: "",
    auth_method: DEFAULT_SMTP_PRESET.auth_method,
    oauth_tenant_id: "",
    oauth_client_id: "",
    daily_limit: 0,
    min_interval_seconds: 60,
    sender_title: "",
    sender_wechat: "",
    sender_contact_name: "",
    timezone: DEFAULT_TIMEZONE,
    window_start: "09:00",
    window_end: "18:00",
    weekdays: [1, 2, 3, 4, 5],
    auto_mark_contacted: true,
  };
}
