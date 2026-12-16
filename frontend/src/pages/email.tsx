import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import {
  ChevronDown,
  Eye,
  EyeOff,
  LoaderCircle,
  Pause,
  Pencil,
  Play,
  Plus,
  RotateCcw,
  RotateCw,
  Send,
  Trash2,
} from "lucide-react";
import { toast } from "sonner";
import { api } from "@/shared/api";
import { useAuth } from "@/shared/auth-context";
import { fmtDateTime, fmtNumber } from "@/shared/format";
import { useUnsavedGuard } from "@/shared/use-unsaved-guard";
import type {
  EmailAccount,
  EmailAccountInput,
  EmailOutboxItem,
} from "@/shared/types";
import { EmailSignatureSection } from "@/components/email-signature";
import { EmailTemplatesPanel } from "@/components/email-template";
import { EmptyState, ErrorState, Page, PageHeader, Section } from "@/components/page";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { MultiSelect } from "@/components/multi-select";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";

const SMTP_PRESETS = [
  { value: "qq", label: "QQ 邮箱", host: "smtp.qq.com", port: 465, security: "ssl", auth_method: "password" },
  { value: "163", label: "163 邮箱", host: "smtp.163.com", port: 465, security: "ssl", auth_method: "password" },
  { value: "aliyun_qiye", label: "阿里企业邮箱", host: "smtp.qiye.aliyun.com", port: 465, security: "ssl", auth_method: "password" },
  { value: "gmail", label: "Gmail", host: "smtp.gmail.com", port: 465, security: "ssl", auth_method: "password" },
  {
    value: "outlook",
    label: "Microsoft 365（企业邮箱）",
    host: "smtp.office365.com",
    port: 587,
    security: "starttls",
    auth_method: "microsoft_oauth",
  },
  { value: "custom", label: "自定义", host: "", port: 587, security: "starttls", auth_method: "password" },
] as const;

const BASE_PLATFORMS = [
  { value: "xhs", label: "小红书" },
  { value: "douyin", label: "抖音" },
];

const WEEKDAYS = [
  { value: 1, label: "一" },
  { value: 2, label: "二" },
  { value: 3, label: "三" },
  { value: 4, label: "四" },
  { value: 5, label: "五" },
  { value: 6, label: "六" },
  { value: 7, label: "日" },
];

const DEFAULT_TIMEZONE =
  Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Shanghai";

function weekdayPreset(days: number[]): string {
  const key = [...new Set(days)].sort((a, b) => a - b).join(",");
  if (key === "1,2,3,4,5") return "workdays";
  if (key === "1,2,3,4,5,6,7") return "everyday";
  if (key === "1,2,3,4,5,6") return "mon_sat";
  if (key === "6,7") return "weekend";
  return "custom";
}

function summarizeWeekdays(days: number[]): string {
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

const OUTBOX_STATUS: Record<
  string,
  { label: string; className: string }
> = {
  ready: { label: "可发送", className: "border-emerald-200 bg-emerald-50 text-emerald-700" },
  pending: { label: "待发送", className: "border-sky-200 bg-sky-50 text-sky-700" },
  sending: { label: "发送中", className: "border-violet-200 bg-violet-50 text-violet-700" },
  sent: { label: "已发送", className: "border-slate-200 bg-slate-50 text-slate-600" },
  failed: { label: "失败", className: "border-rose-200 bg-rose-50 text-rose-700" },
  unknown: { label: "待确认", className: "border-rose-200 bg-rose-50 text-rose-700" },
  skipped: { label: "已跳过", className: "border-amber-200 bg-amber-50 text-amber-700" },
  cooldown: { label: "冷却中", className: "border-amber-200 bg-amber-50 text-amber-700" },
  suppressed: { label: "已退订", className: "border-rose-200 bg-rose-50 text-rose-700" },
  missing_email: { label: "缺邮箱", className: "border-border bg-muted text-muted-foreground" },
  not_adopted: { label: "未采用", className: "border-slate-200 bg-slate-50 text-slate-600" },
};

const EMPTY_ACCOUNT: EmailAccountInput = {
  scope: "personal",
  label: "",
  from_name: "",
  from_email: "",
  reply_to: "",
  host: "",
  port: 587,
  security: "starttls",
  username: "",
  password: "",
  auth_method: "password",
  oauth_tenant_id: "",
  oauth_client_id: "",
  daily_limit: 0,
  min_interval_seconds: 60,
  sender_title: "",
  sender_wechat: "",
  timezone: DEFAULT_TIMEZONE,
  window_start: "09:00",
  window_end: "18:00",
  weekdays: [1, 2, 3, 4, 5],
  jitter_seconds: 30,
  auto_mark_contacted: true,
};

function accountStateBadge(account: EmailAccount) {
  if (!account.enabled) {
    return (
      <Badge variant="outline" className="border-border bg-muted font-normal text-muted-foreground">
        已停用
      </Badge>
    );
  }
  if (account.auth_error) {
    return (
      <Badge
        variant="outline"
        className="border-rose-200 bg-rose-50 font-normal text-rose-700"
        title={account.auth_error}
      >
        认证失败
      </Badge>
    );
  }
  if (account.last_test_error) {
    return (
      <Badge
        variant="outline"
        className="border-rose-200 bg-rose-50 font-normal text-rose-700"
        title={account.last_test_error}
      >
        测试失败
      </Badge>
    );
  }
  if (account.last_test_at) {
    return (
      <Badge
        variant="outline"
        className="border-emerald-200 bg-emerald-50 font-normal text-emerald-700"
      >
        可用
      </Badge>
    );
  }
  return (
    <Badge variant="outline" className="font-normal text-muted-foreground">
      未测试
    </Badge>
  );
}

function outboxBadge(status: string) {
  const item = OUTBOX_STATUS[status] ?? OUTBOX_STATUS.missing_email;
  return (
    <Badge variant="outline" className={item.className}>
      {item.label}
    </Badge>
  );
}

function outboxNote(item: EmailOutboxItem) {
  if (item.status === "unknown") {
    return item.error_message || "发送结果未知，请先人工确认是否已送达";
  }
  if (item.status === "failed") {
    return item.error_message || "发送失败，可重试";
  }
  if (item.status === "skipped") {
    return item.error_message || "已跳过";
  }
  if (item.status === "suppressed") {
    return "邮箱在退订名单";
  }
  if (item.status === "sent") {
    return item.last_sent_at
      ? `最近发送 ${fmtDateTime(item.last_sent_at)}`
      : "已发送";
  }
  if (item.status === "cooldown") {
    const reason = item.cooldown_reason === "creator" ? "达人" : "邮箱";
    return item.cooldown_until
      ? `${reason}冷却至 ${fmtDateTime(item.cooldown_until)}`
      : "冷却中";
  }
  if (item.status === "missing_email") {
    return "补充邮箱后可发送";
  }
  if (item.status === "not_adopted") {
    return "达人尚未采用；先在达人库标记已采用后才能发送";
  }
  if (item.status === "pending") {
    if (item.campaign_status === "paused") {
      return item.paused_reason || "活动已暂停，恢复后继续";
    }
    if (item.next_attempt_at) {
      return `下次自动重试：${fmtDateTime(item.next_attempt_at)}`;
    }
    return "等待 worker 按账号最新策略发送";
  }
  if (item.status === "sending") {
    return "SMTP 发送中";
  }
  return "符合发送条件";
}

function SuppressionSection() {
  const queryClient = useQueryClient();
  const [email, setEmail] = useState("");
  const [reason, setReason] = useState("");

  const query = useQuery({
    queryKey: ["email-suppressions"],
    queryFn: api.getEmailSuppressions,
  });
  const addMutation = useMutation({
    mutationFn: () =>
      api.addEmailSuppression({ email: email.trim(), reason: reason.trim() }),
    onSuccess: async () => {
      toast.success("已加入退订名单");
      setEmail("");
      setReason("");
      await queryClient.invalidateQueries({ queryKey: ["email-suppressions"] });
      await queryClient.invalidateQueries({ queryKey: ["email-outbox"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "添加失败"),
  });
  const deleteMutation = useMutation({
    mutationFn: (id: number) => api.deleteEmailSuppression(id),
    onSuccess: async () => {
      toast.success("已移出退订名单");
      await queryClient.invalidateQueries({ queryKey: ["email-suppressions"] });
      await queryClient.invalidateQueries({ queryKey: ["email-outbox"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "删除失败"),
  });

  const items = query.data?.items ?? [];
  return (
    <Section
      title="退订名单"
      description="名单内邮箱不会出现在可发送列表，发送前还会再次校验。"
      contentClassName="px-0"
    >
      <div className="flex flex-wrap items-end gap-2 px-4 pb-3">
        <div className="min-w-56 flex-1 space-y-2">
          <Label htmlFor="suppression-email">邮箱</Label>
          <Input
            id="suppression-email"
            type="email"
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            placeholder="name@example.com"
          />
        </div>
        <div className="w-48 space-y-2">
          <Label htmlFor="suppression-reason">原因</Label>
          <Input
            id="suppression-reason"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            placeholder="选填"
          />
        </div>
        <Button
          onClick={() => addMutation.mutate()}
          disabled={addMutation.isPending || !email.trim()}
        >
          添加
        </Button>
      </div>
      {query.isLoading ? (
        <Skeleton className="mx-4 h-20" />
      ) : query.error ? (
        <div className="p-4">
          <ErrorState
            message={query.error instanceof Error ? query.error.message : "加载退订邮箱失败"}
            action={
              <Button variant="outline" size="sm" onClick={() => void query.refetch()}>
                ??
              </Button>
            }
          />
        </div>
      ) : items.length === 0 ? (
        <p className="px-4 text-sm text-muted-foreground">暂无退订邮箱。</p>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>邮箱</TableHead>
              <TableHead>原因</TableHead>
              <TableHead>来源</TableHead>
              <TableHead>时间</TableHead>
              <TableHead className="text-right">操作</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {items.map((item) => (
              <TableRow key={item.id}>
                <TableCell>{item.email}</TableCell>
                <TableCell className="text-muted-foreground">
                  {item.reason || "—"}
                </TableCell>
                <TableCell className="text-muted-foreground">
                  {item.source || "—"}
                </TableCell>
                <TableCell className="text-xs text-muted-foreground">
                  {fmtDateTime(item.created_at)}
                </TableCell>
                <TableCell className="text-right">
                  <Button
                    size="icon-sm"
                    variant="ghost"
                    aria-label="移除退订邮箱"
                    onClick={() => {
                      if (window.confirm(`将 ${item.email} 移出退订名单？之后可再次被外联。`)) {
                        deleteMutation.mutate(item.id);
                      }
                    }}
                    disabled={deleteMutation.isPending}
                  >
                    <Trash2 />
                  </Button>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
    </Section>
  );
}

export function EmailPage() {
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";
  const canCollect = isAdmin || Boolean(user?.can_collect);
  const queryClient = useQueryClient();

  const [params, setParams] = useSearchParams();
  const requestedTab = params.get("tab");
  const initialTab =
    requestedTab === "accounts" || requestedTab === "templates"
      ? requestedTab
      : "outbox";
  const [tab, setTab] = useState<"outbox" | "accounts" | "templates">(initialTab);
  const [selectedAccountId, setSelectedAccountId] = useState(params.get("account") ?? "");
  const [accountDialogOpen, setAccountDialogOpen] = useState(false);
  const [editingAccount, setEditingAccount] = useState<EmailAccount | null>(null);
  const [accountForm, setAccountForm] = useState<EmailAccountInput>({
    ...EMPTY_ACCOUNT,
  });
  const [accountPreset, setAccountPreset] = useState("custom");
  const [accountAdvancedOpen, setAccountAdvancedOpen] = useState(false);
  const [accountWeekdayMode, setAccountWeekdayMode] = useState("workdays");
  const [selectedTemplateId, setSelectedTemplateId] = useState<number | null>(null);
  const [showAccountPassword, setShowAccountPassword] = useState(false);
  const [testRecipient, setTestRecipient] = useState("");
  const [accountDirty, setAccountDirty] = useState(false);
  const [templateDirty, setTemplateDirty] = useState(false);
  const [signatureDirty, setSignatureDirty] = useState(false);

  const [searchInput, setSearchInput] = useState(params.get("search") ?? "");
  const [search, setSearch] = useState((params.get("search") ?? "").trim());
  const [platform, setPlatform] = useState(params.get("platform") ?? "all");
  const [owner, setOwner] = useState(params.get("owner") ?? "all");
  const [roundId, setRoundId] = useState(params.get("round") ?? "all");
  const [status, setStatus] = useState(params.get("status") ?? "");
  const [page, setPage] = useState(Math.max(1, Number(params.get("page")) || 1));
  const [selected, setSelected] = useState<Record<string, EmailOutboxItem>>({});
  const [emailDrafts, setEmailDrafts] = useState<Record<string, string>>({});

  const lastUrlRef = useRef(params.toString());
  const syncingFromUrlRef = useRef(false);
  const syncingTimerRef = useRef<number | null>(null);
  const searchInitialized = useRef(false);
  const skipNextSearchSyncRef = useRef(false);
  const searchInputRef = useRef("");
  const [urlSyncTick, setUrlSyncTick] = useState(0);
  searchInputRef.current = searchInput;

  useEffect(() => {
    const serialized = params.toString();
    if (serialized === lastUrlRef.current) return;
    lastUrlRef.current = serialized;
    syncingFromUrlRef.current = true;
    if (syncingTimerRef.current !== null) {
      window.clearTimeout(syncingTimerRef.current);
    }
    syncingTimerRef.current = window.setTimeout(() => {
      syncingFromUrlRef.current = false;
      syncingTimerRef.current = null;
      setUrlSyncTick((value) => value + 1);
    }, 400);
    const nextTab = params.get("tab");
    setTab(
      nextTab === "accounts" || nextTab === "templates" ? nextTab : "outbox",
    );
    setSelectedAccountId(params.get("account") ?? "");
    const nextSearchInput = params.get("search") ?? "";
    if (nextSearchInput !== searchInputRef.current) {
      skipNextSearchSyncRef.current = true;
    }
    setSearchInput(nextSearchInput);
    setSearch((params.get("search") ?? "").trim());
    setPlatform(params.get("platform") ?? "all");
    setOwner(params.get("owner") ?? "all");
    setRoundId(params.get("round") ?? "all");
    setStatus(params.get("status") ?? "");
    setPage(Math.max(1, Number(params.get("page")) || 1));
    setSelected({});
  }, [params]);

  useEffect(() => {
    if (!searchInitialized.current) {
      searchInitialized.current = true;
      return;
    }
    if (skipNextSearchSyncRef.current) {
      skipNextSearchSyncRef.current = false;
      return;
    }
    const timer = window.setTimeout(() => {
      setSearch(searchInput.trim());
      setPage(1);
      setSelected({});
    }, 300);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    if (syncingFromUrlRef.current) return;
    const next = new URLSearchParams(params);
    const setOrDelete = (key: string, value: string) => {
      if (value) next.set(key, value);
      else next.delete(key);
    };
    setOrDelete("tab", tab === "outbox" ? "" : tab);
    setOrDelete("account", selectedAccountId);
    setOrDelete("search", search.trim());
    setOrDelete("platform", platform === "all" ? "" : platform);
    setOrDelete("owner", owner === "all" ? "" : owner);
    setOrDelete("round", roundId === "all" ? "" : roundId);
    setOrDelete("status", status);
    setOrDelete("page", page > 1 ? String(page) : "");
    if (next.toString() !== params.toString()) {
      lastUrlRef.current = next.toString();
      setParams(next, { replace: true });
    }
  }, [tab, selectedAccountId, search, platform, owner, roundId, status, page, params, setParams, urlSyncTick]);

  useEffect(
    () => () => {
      if (syncingTimerRef.current !== null) {
        window.clearTimeout(syncingTimerRef.current);
      }
    },
    [],
  );

  const accountsQuery = useQuery({
    queryKey: ["email-accounts"],
    queryFn: api.getEmailAccounts,
  });
  const settingsQuery = useQuery({
    queryKey: ["settings"],
    queryFn: api.getSettings,
    enabled: tab === "outbox" || tab === "accounts",
  });
  const templatesQuery = useQuery({
    queryKey: ["email-templates"],
    queryFn: api.listEmailTemplates,
    enabled: tab === "outbox" || tab === "templates",
  });
  const workerQuery = useQuery({
    queryKey: ["email-worker-status"],
    queryFn: api.getEmailWorkerStatus,
    refetchInterval: 10000,
    enabled: tab === "outbox",
  });
  const ownersQuery = useQuery({
    queryKey: ["creator-owners"],
    queryFn: api.getCreatorOwners,
    enabled: tab === "outbox",
  });
  const roundsQuery = useQuery({
    queryKey: ["rounds", false],
    queryFn: () => api.getRounds(false),
    enabled: tab === "outbox" && canCollect,
  });
  const outboxQuery = useQuery({
    queryKey: [
      "email-outbox",
      search,
      platform,
      owner,
      roundId,
      status,
      page,
    ],
    queryFn: () =>
      api.getEmailOutbox({
        search,
        platform: platform === "all" ? "" : platform,
        owner,
        roundId: roundId === "all" ? null : Number(roundId),
        status,
        page,
        pageSize: 50,
      }),
    enabled: tab === "outbox",
    refetchInterval: 5000,
  });
  useEffect(() => {
    const total = outboxQuery.data?.total;
    if (total === undefined) return;
    const limit = outboxQuery.data?.page_size ?? 50;
    const maxPage = Math.max(1, Math.ceil(total / limit));
    if (page > maxPage) setPage(maxPage);
  }, [outboxQuery.data?.total, outboxQuery.data?.page_size, page]);

  const accounts = accountsQuery.data?.items ?? [];
  useEffect(() => {
    if (!accountsQuery.isSuccess || accountsQuery.isFetching) return;
    if (!selectedAccountId) return;
    if (!accounts.some((account) => String(account.id) === selectedAccountId)) {
      setSelectedAccountId("");
      setSelected({});
    }
  }, [
    accounts,
    accountsQuery.isFetching,
    accountsQuery.isSuccess,
    selectedAccountId,
  ]);
  const activeAccountId =
    selectedAccountId || (accounts[0] ? String(accounts[0].id) : "");
  const activeAccount = accounts.find(
    (account) => String(account.id) === activeAccountId,
  );
  const emailSendingEnabled = workerQuery.data?.public_url_configured === true;
  const accountReady = Boolean(
    activeAccount?.enabled &&
      !activeAccount.auth_error &&
      activeAccount.last_test_at &&
      !activeAccount.last_test_error,
  );
  const plaintextSmtpAllowed =
    settingsQuery.data?.email_smtp_allow_plaintext === true;
  const platformOptions = settingsQuery.data?.platforms?.length
    ? settingsQuery.data.platforms.map((item) => ({
        value: item.code,
        label: item.label,
      }))
    : BASE_PLATFORMS;
  const owners = ownersQuery.data ?? [];
  const rounds = roundsQuery.data ?? [];
  const items = outboxQuery.data?.items ?? [];
  const counts = outboxQuery.data?.counts ?? {};
  const templates = templatesQuery.data?.items ?? [];
  const defaultTemplateId = templatesQuery.data?.default_id ?? 0;
  const activeTemplate =
    templates.find((item) => item.id === selectedTemplateId) ||
    templates.find((item) => item.id === defaultTemplateId) ||
    templates[0];
  const totalCount = Object.values(counts).reduce(
    (sum, value) => sum + Number(value || 0),
    0,
  );
  const hasFilters = Boolean(
    search || platform !== "all" || owner !== "all" ||
      roundId !== "all" || status,
  );
  useEffect(() => {
    const data = outboxQuery.data;
    if (!data) return;
    const latestByKey = new Map(
      data.items.map((item) => [`${item.platform}|${item.user_id}`, item]),
    );
    setSelected((current) => {
      let changed = false;
      const next: Record<string, EmailOutboxItem> = {};
      for (const [key, oldItem] of Object.entries(current)) {
        const latest = latestByKey.get(key);
        if (
          !latest ||
          !(
            latest.status === "ready" ||
            (latest.status === "pending" && latest.can_manage)
          )
        ) {
          changed = true;
          continue;
        }
        if (
          latest.email !== oldItem.email ||
          latest.status !== oldItem.status ||
          latest.recipient_id !== oldItem.recipient_id ||
          latest.can_manage !== oldItem.can_manage ||
          latest.error_message !== oldItem.error_message
        ) {
          changed = true;
        }
        next[key] = latest;
      }
      return changed ? next : current;
    });
  }, [outboxQuery.data]);

  const selectedItems = Object.values(selected)
    .map((item) =>
      items.find(
        (latest) =>
          latest.platform === item.platform && latest.user_id === item.user_id,
      ),
    )
    .filter((item): item is EmailOutboxItem => Boolean(item));
  const readyItems = items.filter(
    (item) => item.status === "ready" && item.email,
  );
  const selectedReadyCount = selectedItems.filter((item) => item.status === "ready").length;
  const selectedPendingCount = selectedItems.filter(
    (item) => item.status === "pending" && item.recipient_id && item.can_manage,
  ).length;
  const selectableItems = items.filter(
    (item) =>
      item.status === "ready" ||
      (item.status === "pending" && item.can_manage),
  );
  const allVisibleSelected =
    selectableItems.length > 0 &&
    selectableItems.every((item) => Boolean(selected[`${item.platform}|${item.user_id}`]));

  const openCreateAccount = () => {
    setEditingAccount(null);
    setAccountPreset("custom");
    setAccountForm({ ...EMPTY_ACCOUNT, scope: "personal" });
    setAccountAdvancedOpen(false);
    setAccountWeekdayMode("workdays");
    setShowAccountPassword(false);
    setTestRecipient("");
    setAccountDirty(false);
    setAccountDialogOpen(true);
  };

  const openEditAccount = (account: EmailAccount) => {
    setEditingAccount(account);
    setAccountPreset("custom");
    setAccountForm({
      scope: account.scope,
      label: account.label,
      from_name: account.from_name,
      from_email: account.from_email,
      reply_to: account.reply_to,
      host: account.host,
      port: account.port,
      security: account.security,
      username: account.username,
      password: "",
      auth_method: account.auth_method,
      oauth_tenant_id: account.oauth_tenant_id,
      oauth_client_id: account.oauth_client_id,
      daily_limit: account.daily_limit,
      min_interval_seconds: account.min_interval_seconds,
      sender_title: account.sender_title,
      sender_wechat: account.sender_wechat,
      timezone: account.timezone,
      window_start: account.window_start,
      window_end: account.window_end,
      weekdays: account.weekdays,
      jitter_seconds: account.jitter_seconds,
      auto_mark_contacted: account.auto_mark_contacted,
      enabled: account.enabled,
    });
    setAccountAdvancedOpen(false);
    setAccountWeekdayMode(weekdayPreset(account.weekdays));
    setShowAccountPassword(false);
    setTestRecipient("");
    setAccountDirty(false);
    setAccountDialogOpen(true);
  };

  const accountMutation = useMutation({
    mutationFn: (variables?: { testAfterSave?: boolean; sendTestTo?: string }) => {
      const payload = { ...accountForm };
      if (editingAccount && !payload.password) delete payload.password;
      return editingAccount
        ? api.updateEmailAccount(editingAccount.id, payload)
        : api.createEmailAccount(payload);
    },
    onSuccess: async (saved, variables) => {
      const wasEditing = Boolean(editingAccount);
      const shouldTest = variables?.testAfterSave === true;
      setAccountDirty(false);
      setEditingAccount(saved);
      await queryClient.invalidateQueries({ queryKey: ["email-accounts"] });
      setSelectedAccountId(String(saved.id));
      await queryClient.invalidateQueries({ queryKey: ["email-outbox"] });
      if (!shouldTest) {
        toast.success(
          wasEditing
            ? "发件设置已保存"
            : "发件账号已创建，尚未验证 SMTP；请发送测试邮件确认",
        );
        setAccountDialogOpen(false);
        setEditingAccount(null);
        return;
      }
      try {
        const result = await api.testEmailAccount(
          saved.id,
          variables?.sendTestTo ?? testRecipient.trim(),
        );
        toast.success(
          result.sent_test
            ? "账号已保存，SMTP 测试邮件已发送"
            : "账号已保存，SMTP 连接验证成功，未发送邮件",
        );
        setAccountDialogOpen(false);
        setEditingAccount(null);
        await queryClient.invalidateQueries({ queryKey: ["email-accounts"] });
      } catch (error) {
        toast.error(
          `账号已保存，但 SMTP 测试失败：${
            error instanceof Error ? error.message : "未知错误"
          }`,
        );
        await queryClient.invalidateQueries({ queryKey: ["email-accounts"] });
      }
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "保存失败"),
  });
  const testMutation = useMutation({
    mutationFn: ({
      accountId,
      sendTestTo = "",
    }: {
      accountId: number;
      sendTestTo?: string;
    }) => api.testEmailAccount(accountId, sendTestTo),
    onSuccess: async (result) => {
      toast.success(
        result.sent_test
          ? "SMTP 测试邮件已发送"
          : "SMTP 连接和登录验证成功，未发送邮件",
      );
      await queryClient.invalidateQueries({ queryKey: ["email-accounts"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "SMTP 测试失败"),
  });
  const deleteAccountMutation = useMutation({
    mutationFn: (accountId: number) => api.deleteEmailAccount(accountId),
    onSuccess: async () => {
      setSelectedAccountId("");
      setSelected({});
      toast.success("发件账号已删除");
      await queryClient.invalidateQueries({ queryKey: ["email-accounts"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "删除失败"),
  });
  const resumeAccountMutation = useMutation({
    mutationFn: (accountId: number) => api.resumePausedEmailCampaigns(accountId),
    onSuccess: async (result) => {
      toast.success(`已恢复 ${result.resumed} 个暂停任务`);
      await queryClient.invalidateQueries({ queryKey: ["email-accounts"] });
      await queryClient.invalidateQueries({ queryKey: ["email-outbox"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "恢复失败"),
  });
  const campaignPauseMutation = useMutation({
    mutationFn: async ({
      campaignId,
      resume,
    }: {
      campaignId: number;
      resume: boolean;
    }) => {
      if (resume) {
        await api.resumeEmailCampaign(campaignId);
        return;
      }
      await api.pauseEmailCampaign(campaignId);
    },
    onSuccess: async (_result, variables) => {
      toast.success(variables.resume ? "发件活动已恢复" : "发件活动已暂停");
      await queryClient.invalidateQueries({ queryKey: ["email-outbox"] });
      await queryClient.invalidateQueries({ queryKey: ["email-accounts"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "活动操作失败"),
  });

  const sendMutation = useMutation({
    mutationFn: (rows: EmailOutboxItem[]) => {
      if (!activeAccount) {
        throw new Error("请先选择发件账号");
      }
      return api.sendEmailOutbox({
        account_id: activeAccount.id,
        template_id: activeTemplate?.id ?? null,
        recipients: rows.map((item) => ({
          platform: item.platform,
          user_id: item.user_id,
          email: String(item.email || ""),
          nickname: item.nickname,
        })),
      });
    },
    onSuccess: async (result) => {
      toast.success(
        result.skipped.length
          ? `已加入待发 ${result.queued} 位；跳过 ${result.skipped.length} 位`
          : `已加入待发 ${result.queued} 位，worker 将按账号策略发送`,
      );
      setSelected({});
      await queryClient.invalidateQueries({ queryKey: ["email-outbox"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "发送失败"),
  });
  const retryMutation = useMutation({
    mutationFn: ({ recipientId, confirmUnknown }: { recipientId: number; confirmUnknown: boolean }) =>
      api.retryEmailOutbox(recipientId, confirmUnknown),
    onSuccess: async () => {
      toast.success("已重新加入重试队列；暂停的活动需恢复后才会发送");
      await queryClient.invalidateQueries({ queryKey: ["email-outbox"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "重试失败"),
  });
  const resolveUnknownMutation = useMutation({
    mutationFn: ({
      recipientId,
      delivered,
    }: {
      recipientId: number;
      delivered: boolean;
    }) => api.resolveEmailUnknown(recipientId, delivered),
    onSuccess: async (_result, { delivered }) => {
      toast.success(delivered ? "已确认送达" : "已确认未送达，可手动重试");
      setSelected({});
      await queryClient.invalidateQueries({ queryKey: ["email-outbox"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "确认失败"),
  });
  const cancelMutation = useMutation({
    mutationFn: (recipientId: number) => api.cancelEmailOutbox(recipientId),
    onSuccess: async () => {
      toast.success("已取消该封待发邮件");
      setSelected({});
      await queryClient.invalidateQueries({ queryKey: ["email-outbox"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "取消失败"),
  });
  const bulkCancelMutation = useMutation({
    mutationFn: async (recipientIds: number[]) => {
      const results = await Promise.allSettled(
        recipientIds.map((recipientId) => api.cancelEmailOutbox(recipientId)),
      );
      const failed = results.filter((result) => result.status === "rejected");
      if (failed.length) {
        throw new Error(`${failed.length} 封取消失败，请刷新后核对状态`);
      }
      return { cancelled: recipientIds.length };
    },
    onSuccess: async ({ cancelled }) => {
      toast.success(`已取消 ${cancelled} 封待发邮件`);
      setSelected({});
      await queryClient.invalidateQueries({ queryKey: ["email-outbox"] });
    },
    onError: async (error) => {
      toast.error(error instanceof Error ? error.message : "批量取消失败");
      setSelected({});
      await queryClient.invalidateQueries({ queryKey: ["email-outbox"] });
    },
  });
  const saveEmailMutation = useMutation({
    mutationFn: ({ item, email }: { item: EmailOutboxItem; email: string }) =>
      api.addCreatorEmail(item.platform, item.user_id, {
        email,
        is_primary: true,
      }),
    onSuccess: async () => {
      toast.success("邮箱已保存");
      await queryClient.invalidateQueries({ queryKey: ["email-outbox"] });
      await queryClient.invalidateQueries({ queryKey: ["email-accounts"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "保存邮箱失败"),
  });

  const queueRows = (rows: EmailOutboxItem[]) => {
    if (!activeAccount) {
      toast.error("请先添加并选择发件账号");
      return;
    }
    if (!accountReady) {
      toast.error("请先完成发件账号的 SMTP 连接测试并确保测试成功");
      return;
    }
    if (workerQuery.isError || !workerQuery.data) {
      toast.error("无法读取邮件后台状态，请稍后重试");
      return;
    }
    if (!emailSendingEnabled) {
      toast.error(
        "CODATA_PUBLIC_URL 未配置或格式无效，自动邮件发送已禁用，请先完成服务端配置",
      );
      return;
    }
    if (
      !String(activeTemplate?.subject || "").trim() ||
      !String(activeTemplate?.body || "").trim()
    ) {
      toast.error("请先选择一套可用的邮件模板");
      return;
    }
    const readyRows = rows.filter((item) => item.status === "ready" && item.email);
    if (!readyRows.length) {
      toast.error("请选择可发送的达人");
      return;
    }
    if (!window.confirm(`使用 ${activeAccount.from_email} 发送 ${readyRows.length} 封邮件？`)) {
      return;
    }
    sendMutation.mutate(readyRows);
  };

  const retryItem = (item: EmailOutboxItem) => {
    const unknown = item.error_code === "unknown";
    if (
      unknown &&
      !window.confirm("这封邮件的发送结果未知，可能已经送达。请先人工核实；仍确定重试吗？")
    ) {
      return;
    }
    retryMutation.mutate({
      recipientId: item.recipient_id as number,
      confirmUnknown: unknown,
    });
  };

  const cancelSelected = () => {
    const ids = selectedItems
      .filter(
        (item) =>
          item.status === "pending" && item.recipient_id && item.can_manage,
      )
      .map((item) => item.recipient_id as number);
    if (!ids.length) return;
    if (!window.confirm(`确定取消选中的 ${ids.length} 封待发邮件？`)) return;
    bulkCancelMutation.mutate(ids);
  };

  const toggleSelected = (item: EmailOutboxItem, checked: boolean) => {
    const key = `${item.platform}|${item.user_id}`;
    setSelected((current) => {
      const next = { ...current };
      if (checked) next[key] = item;
      else delete next[key];
      return next;
    });
  };

  const resetFilters = () => {
    setSearch("");
    setSearchInput("");
    setPlatform("all");
    setOwner("all");
    setRoundId("all");
    setStatus("");
    setPage(1);
    setSelected({});
  };

  const updateAccountForm = (patch: Partial<EmailAccountInput>) => {
    setAccountDirty(true);
    setAccountForm((current) => ({ ...current, ...patch }));
  };

  const closeAccountDialog = () => {
    if (
      accountDirty &&
      !window.confirm("发件账号修改尚未保存，确定关闭？")
    ) {
      return;
    }
    setAccountDirty(false);
    setAccountDialogOpen(false);
  };

  useUnsavedGuard(
    (accountDialogOpen && accountDirty && !accountMutation.isPending) ||
      templateDirty ||
      signatureDirty,
    "有邮件设置修改尚未保存，确定离开当前页面？",
  );

  const accountFormIncomplete =
    !accountForm.from_email ||
    !accountForm.host ||
    !accountForm.username ||
    (!editingAccount && !accountForm.password) ||
    (accountForm.auth_method === "microsoft_oauth" &&
      (!accountForm.oauth_tenant_id || !accountForm.oauth_client_id)) ||
    !(accountForm.weekdays ?? []).length;

  return (
    <Page>
      <Tabs
        value={tab}
        onValueChange={(value) => {
          if (
            (templateDirty || signatureDirty) &&
            !window.confirm("邮件设置修改尚未保存，确定切换？")
          ) {
            return;
          }
          setTab(value as "outbox" | "accounts" | "templates");
        }}
        className="flex flex-1 flex-col gap-6"
      >
        <PageHeader
          title="自动发件"
          description="选择达人后按账号策略排队发送，无需创建任务。"
          actions={
            <>
              <TabsList>
                <TabsTrigger value="outbox">发件列表</TabsTrigger>
                <TabsTrigger value="accounts">发件账号</TabsTrigger>
                <TabsTrigger value="templates">邮件模板</TabsTrigger>
              </TabsList>
              {tab === "outbox" ? (
                <Button
                  variant="outline"
                  onClick={() => void outboxQuery.refetch()}
                  disabled={outboxQuery.isFetching}
                >
                  <RotateCw
                    className={outboxQuery.isFetching ? "animate-spin" : undefined}
                  />
                  刷新
                </Button>
              ) : null}
            </>
          }
        />

        <TabsContent value="accounts" className="space-y-6">
        <div className="space-y-6">
          {settingsQuery.data && !settingsQuery.data.email_public_url_valid ? (
            <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
              CODATA_PUBLIC_URL 未配置或格式无效：可以添加账号并发送测试邮件，但自动发件队列会被禁用。
            </div>
          ) : null}
          <Section
            title="发件账号"
            description="维护 SMTP 连接与发送策略。"
            actions={
              <Button size="sm" onClick={openCreateAccount}>
                <Plus /> 添加账号
              </Button>
            }
            contentClassName="px-0"
          >
            {accountsQuery.isLoading ? (
              <div className="space-y-2 p-4">
                {Array.from({ length: 3 }).map((_, index) => (
                  <Skeleton key={index} className="h-10 w-full" />
                ))}
              </div>
            ) : accountsQuery.error ? (
              <div className="p-4">
                <ErrorState
                  message={
                    accountsQuery.error instanceof Error
                      ? accountsQuery.error.message
                      : "加载发件账号失败"
                  }
                />
              </div>
            ) : accounts.length === 0 ? (
              <div className="p-4">
                <EmptyState
                  title="还没有发件账号"
                  description="先添加 SMTP 账号并填写模板，才能从列表直接发送。"
                  actions={
                    <Button size="sm" onClick={openCreateAccount}>
                      添加账号
                    </Button>
                  }
                />
              </div>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>名称 / 发件人</TableHead>
                    <TableHead>策略</TableHead>
                    <TableHead>范围</TableHead>
                    <TableHead>状态</TableHead>
                    <TableHead className="text-right">操作</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {accounts.map((account) => (
                    <TableRow key={account.id}>
                      <TableCell>
                        <div className="font-medium">
                          {account.label || account.from_email}
                        </div>
                        <div className="text-xs text-muted-foreground">
                          {account.from_email} · {account.host}:{account.port}
                        </div>
                      </TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        {account.daily_limit > 0
                          ? `每日 ${account.daily_limit} 封`
                          : "每日不限"}{" "}
                        · 间隔 {account.min_interval_seconds}s
                        <div>
                          {account.window_start}–{account.window_end} · 周
                          {account.weekdays.map((day) => WEEKDAYS.find((item) => item.value === day)?.label || day).join("")}
                        </div>
                      </TableCell>
                      <TableCell>
                        <Badge variant="outline" className="font-normal">
                          {account.scope === "shared" ? "共享" : "个人"}
                        </Badge>
                      </TableCell>
                      <TableCell>
                        {accountStateBadge(account)}
                        {account.paused_campaigns > 0 ? (
                          <div className="mt-1 text-xs text-amber-600">
                            {account.paused_campaigns} 个发送暂停
                          </div>
                        ) : null}
                      </TableCell>
                      <TableCell className="text-right">
                        <div className="flex justify-end gap-1">
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => testMutation.mutate({ accountId: account.id })}
                            disabled={testMutation.isPending}
                            title="只验证 SMTP 连接和登录，不发送邮件"
                          >
                            连接测试
                          </Button>
                          {account.can_manage && account.recoverable_campaigns > 0 ? (
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() => {
                                if (window.confirm(`仅恢复 ${account.recoverable_campaigns} 个已修复的认证失败活动？`)) {
                                  resumeAccountMutation.mutate(account.id);
                                }
                              }}
                              disabled={
                                resumeAccountMutation.isPending || !account.enabled
                              }
                            >
                              恢复
                            </Button>
                          ) : null}
                          {account.can_manage ? (
                            <>
                              <Button
                                size="icon-sm"
                                variant="ghost"
                                aria-label="编辑发件设置"
                                onClick={() => openEditAccount(account)}
                              >
                                <Pencil />
                              </Button>
                              <Button
                                size="icon-sm"
                                variant="ghost"
                                aria-label="删除发件账号"
                                onClick={() => {
                                  if (
                                    confirm(`删除发件账号「${account.from_email}」？`)
                                  ) {
                                    deleteAccountMutation.mutate(account.id);
                                  }
                                }}
                                disabled={deleteAccountMutation.isPending}
                              >
                                <Trash2 />
                              </Button>
                            </>
                          ) : null}
                        </div>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </Section>
          {isAdmin ? <SuppressionSection /> : null}
        </div>
        </TabsContent>

        <TabsContent value="outbox" className="space-y-6">
        <div className="space-y-6">
          <Card className="py-0">
            <CardContent className="flex flex-wrap items-center gap-3 py-3">
              {!activeAccount ? (
                <>
                  <div className="min-w-0 flex-1">
                    <div className="text-sm font-medium">还没有发件账号</div>
                    <div className="text-xs text-muted-foreground">
                      添加 SMTP 账号并配置发送策略后，即可从列表直接发送。
                    </div>
                  </div>
                  <Button size="sm" onClick={openCreateAccount}>
                    <Plus /> 添加账号
                  </Button>
                </>
              ) : (
                <>
                  <div className="w-64 max-w-full space-y-1">
                    <Label className="text-xs text-muted-foreground">发件账号</Label>
                    <Select
                      value={activeAccountId}
                      onValueChange={(value) => {
                        setSelectedAccountId(value);
                        setSelected({});
                      }}
                    >
                      <SelectTrigger className="w-full">
                        <SelectValue placeholder="选择发件账号" />
                      </SelectTrigger>
                      <SelectContent>
                        {accounts.map((account) => (
                          <SelectItem key={account.id} value={String(account.id)}>
                            {account.label || account.from_email}
                            {account.scope === "shared" ? "（共享）" : ""}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  <div className="w-56 max-w-full space-y-1">
                    <Label className="text-xs text-muted-foreground">发送模板</Label>
                    <Select
                      value={activeTemplate ? String(activeTemplate.id) : ""}
                      onValueChange={(value) =>
                        setSelectedTemplateId(Number(value) || null)
                      }
                      disabled={templates.length === 0}
                    >
                      <SelectTrigger className="w-full">
                        <SelectValue placeholder="没有可用模板" />
                      </SelectTrigger>
                      <SelectContent>
                        {templates.map((item) => (
                          <SelectItem key={item.id} value={String(item.id)}>
                            {item.name}
                            {item.scope === "shared" ? "（共享）" : ""}
                            {item.is_default ? " · 默认" : ""}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  <div className="min-w-0 flex-1 truncate text-xs text-muted-foreground">
                    {activeTemplate?.subject || "请选择或创建邮件模板"}
                  </div>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => openEditAccount(activeAccount)}
                    disabled={!activeAccount.can_manage}
                    title={
                      !activeAccount.can_manage
                        ? "共享账号由管理员维护"
                        : undefined
                    }
                  >
                    账号设置
                  </Button>

                </>
              )}
            </CardContent>
          </Card>

          {!activeTemplate?.subject || !activeTemplate?.body ? (
            <p className="text-sm text-amber-700">
              还没有可用的邮件模板，请到「邮件模板」中创建或选择。
            </p>
          ) : null}

          {workerQuery.error ? (
            <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
              无法读取邮件后台状态：
              {workerQuery.error instanceof Error
                ? workerQuery.error.message
                : "请稍后重试"}
            </div>
          ) : null}

          {workerQuery.data &&
          ((workerQuery.data.stale && workerQuery.data.public_url_configured) ||
            Boolean(workerQuery.data.last_error) ||
            !workerQuery.data.public_url_configured) ? (
            <div className="space-y-1 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
              {workerQuery.data.stale && workerQuery.data.public_url_configured ? (
                <div className="font-medium">
                  {workerQuery.data.last_tick_at
                    ? `发件 worker 心跳超时（最近 ${fmtDateTime(workerQuery.data.last_tick_at)}）`
                    : "发件 worker 尚未启动"}
                </div>
              ) : null}
              {workerQuery.data.last_error ? (
                <div>最近错误：{workerQuery.data.last_error}</div>
              ) : null}
              {!workerQuery.data.public_url_configured ? (
                <div>
                  CODATA_PUBLIC_URL 未配置或格式无效：自动邮件发送已禁用。请配置 http/https 公网地址并重启服务。
                </div>
              ) : null}
            </div>
          ) : null}

          <Section
            title="筛选"
            actions={
              hasFilters ? (
                <Button variant="ghost" size="sm" onClick={resetFilters}>
                  <RotateCcw />
                  重置筛选
                </Button>
              ) : null
            }
          >
            <div
              className={
                canCollect
                  ? "grid gap-3 md:grid-cols-2 xl:grid-cols-[minmax(0,2fr)_repeat(4,minmax(0,1fr))]"
                  : "grid gap-3 md:grid-cols-2 xl:grid-cols-[minmax(0,2fr)_repeat(3,minmax(0,1fr))]"
              }
            >
              <div className="space-y-2 md:col-span-2 xl:col-span-1">
                <Label htmlFor="outbox-search">搜索</Label>
                <Input
                  id="outbox-search"
                  value={searchInput}
                  onChange={(event) => {
                    setSearchInput(event.target.value);
                  }}
                  placeholder="昵称、账号或邮箱"
                />
              </div>
              <div className="space-y-2">
                <Label htmlFor="outbox-platform">平台</Label>
                <Select
                  value={platform}
                  onValueChange={(value) => {
                    setPlatform(value);
                    setPage(1);
                    setSelected({});
                  }}
                >
                  <SelectTrigger id="outbox-platform" className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">全部平台</SelectItem>
                    {platformOptions.map((item) => (
                      <SelectItem key={item.value} value={item.value}>
                        {item.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="space-y-2">
                <Label htmlFor="outbox-owner">负责人</Label>
                <Select
                  value={owner}
                  onValueChange={(value) => {
                    setOwner(value);
                    setPage(1);
                    setSelected({});
                  }}
                >
                  <SelectTrigger id="outbox-owner" className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">全部</SelectItem>
                    <SelectItem value="unassigned">未分配</SelectItem>
                    {owners.map((item) => (
                      <SelectItem key={item.id} value={String(item.id)}>
                        {item.username}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              {canCollect ? (
                <div className="space-y-2">
                  <Label htmlFor="outbox-round">轮次</Label>
                  <Select
                    value={roundId}
                    onValueChange={(value) => {
                      setRoundId(value);
                      setPage(1);
                      setSelected({});
                    }}
                  >
                    <SelectTrigger id="outbox-round" className="w-full">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="all">全部</SelectItem>
                      {rounds.map((round) => (
                        <SelectItem key={round.id} value={String(round.id)}>
                          {round.name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              ) : null}
              <div className="space-y-2">
                <Label htmlFor="outbox-status">状态</Label>
                <Select
                  value={status || "all"}
                  onValueChange={(value) => {
                    setStatus(value === "all" ? "" : value);
                    setPage(1);
                    setSelected({});
                  }}
                >
                  <SelectTrigger id="outbox-status" className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">全部（{totalCount}）</SelectItem>
                    {Object.entries(OUTBOX_STATUS).map(([value, item]) => (
                      <SelectItem key={value} value={value}>
                        {item.label}（{counts[value] ?? 0}）
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>
          </Section>

          <Section
            title="达人发件列表"
            description="未采用达人只展示，不会进入发送。"
            contentClassName="px-0"
            actions={
              selectedItems.length > 0 ? (
                <>
                  <span className="text-sm text-muted-foreground">
                    已选 {selectedItems.length} 位
                  </span>
                  <Button
                    size="sm"
                    onClick={() => queueRows(selectedItems)}
                    disabled={
                      sendMutation.isPending ||
                      selectedReadyCount === 0 ||
                      !accountReady ||
                      !emailSendingEnabled
                    }
                    title={
                      !accountReady
                        ? "请先完成发件账号的 SMTP 连接测试"
                        : workerQuery.isError || !workerQuery.data
                          ? "无法读取邮件后台状态，请稍后重试"
                        : !emailSendingEnabled
                          ? "CODATA_PUBLIC_URL 未配置或格式无效，自动邮件发送已禁用"
                          : undefined
                    }
                  >
                    <Send /> 发送选中（{selectedReadyCount}）
                  </Button>
                  {selectedPendingCount > 0 ? (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={cancelSelected}
                      disabled={bulkCancelMutation.isPending}
                    >
                      取消待发（{selectedPendingCount}）
                    </Button>
                  ) : null}
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => setSelected({})}
                  >
                    取消选择
                  </Button>
                </>
              ) : null
            }
          >

            {outboxQuery.isLoading ? (
              <div className="space-y-2 p-4">
                {Array.from({ length: 5 }).map((_, index) => (
                  <Skeleton key={index} className="h-10 w-full" />
                ))}
              </div>
            ) : outboxQuery.error && !outboxQuery.data ? (
              <div className="p-4">
                <ErrorState
                  message={
                    outboxQuery.error instanceof Error
                      ? outboxQuery.error.message
                      : "加载发件列表失败"
                  }
                />
              </div>
            ) : items.length === 0 ? (
              <div className="p-4">
                <EmptyState
                  title="没有符合条件的达人"
                  description="调整筛选，或先审核采用达人并补充邮箱。"
                />
              </div>
            ) : (
              <>
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead className="w-10">
                        <Checkbox
                          checked={allVisibleSelected}
                          onCheckedChange={(value) => {
                            if (value === true) {
                              setSelected((current) => {
                                const next = { ...current };
                                selectableItems.forEach((item) => {
                                  next[`${item.platform}|${item.user_id}`] = item;
                                });
                                return next;
                              });
                            } else {
                              setSelected({});
                            }
                          }}
                          aria-label="选择当前页可发送达人"
                        />
                      </TableHead>
                      <TableHead>达人</TableHead>
                      <TableHead className="text-right">粉丝</TableHead>
                      <TableHead>负责人</TableHead>
                      <TableHead>邮箱</TableHead>
                      <TableHead>状态</TableHead>
                      <TableHead>最近记录 / 原因</TableHead>
                      <TableHead className="text-right">操作</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {items.map((item) => {
                      const key = `${item.platform}|${item.user_id}`;
                      const selectable =
                        item.status === "ready" ||
                        (item.status === "pending" && item.can_manage);
                      return (
                        <TableRow key={key}>
                          <TableCell>
                            <Checkbox
                              checked={Boolean(selected[key])}
                              disabled={!selectable}
                              onCheckedChange={(value) =>
                                toggleSelected(item, value === true)
                              }
                              aria-label={`选择 ${item.nickname || item.user_id}`}
                            />
                          </TableCell>
                          <TableCell>
                            <div className="font-medium">
                              {item.nickname || item.user_id}
                            </div>
                            <div className="text-xs text-muted-foreground">
                              {item.platform} · {item.user_id}
                            </div>
                          </TableCell>
                          <TableCell className="text-right tabular-nums">
                            {item.fans != null ? fmtNumber(item.fans) : "—"}
                          </TableCell>
                          <TableCell className="text-xs text-muted-foreground">
                            {item.owner_username || "未分配"}
                          </TableCell>
                          <TableCell>
                            {item.email ? (
                              <span className="text-xs text-muted-foreground">
                                {item.email}
                              </span>
                            ) : (
                              <div className="flex items-center gap-1">
                                <Input
                                  value={emailDrafts[key] ?? ""}
                                  onChange={(event) =>
                                    setEmailDrafts((current) => ({
                                      ...current,
                                      [key]: event.target.value,
                                    }))
                                  }
                                  placeholder="补充邮箱"
                                  className="h-8 w-48 text-xs"
                                  aria-label={`${item.nickname || item.user_id} 的邮箱`}
                                />
                                <Button
                                  size="sm"
                                  variant="outline"
                                  disabled={
                                    saveEmailMutation.isPending ||
                                    !String(emailDrafts[key] || "").trim()
                                  }
                                  onClick={() =>
                                    saveEmailMutation.mutate({
                                      item,
                                      email: String(emailDrafts[key] || "").trim(),
                                    })
                                  }
                                >
                                  保存
                                </Button>
                              </div>
                            )}
                          </TableCell>
                          <TableCell>{outboxBadge(item.status)}</TableCell>
                          <TableCell className="max-w-64 text-xs text-muted-foreground">
                            <div className="truncate" title={outboxNote(item)}>
                              {outboxNote(item)}
                            </div>
                          </TableCell>
                          <TableCell className="text-right">
                            <div className="flex justify-end gap-1">
                              {item.can_manage &&
                              item.campaign_id &&
                              item.campaign_status &&
                              ["paused", "scheduled", "sending"].includes(
                                item.campaign_status,
                              ) ? (
                                <Button
                                  size="sm"
                                  variant="ghost"
                                  onClick={() => {
                                    const resume = item.campaign_status === "paused";
                                    if (
                                      !resume &&
                                      !window.confirm(
                                        `暂停该发件活动？其余待发送记录也会暂停。`,
                                      )
                                    ) {
                                      return;
                                    }
                                    campaignPauseMutation.mutate({
                                      campaignId: item.campaign_id as number,
                                      resume,
                                    });
                                  }}
                                  disabled={campaignPauseMutation.isPending}
                                >
                                  {item.campaign_status === "paused" ? (
                                    <Play />
                                  ) : (
                                    <Pause />
                                  )}
                                  {item.campaign_status === "paused"
                                    ? "恢复活动"
                                    : "暂停活动"}
                                </Button>
                              ) : null}
                              {item.status === "ready" && item.email ? (
                                <Button
                                  size="sm"
                                  variant="outline"
                                  onClick={() => queueRows([item])}
                                  disabled={
                                    sendMutation.isPending ||
                                    !accountReady ||
                                    !emailSendingEnabled
                                  }
                                  title={
                                    !accountReady
                                      ? "请先完成发件账号的 SMTP 连接测试"
                                      : workerQuery.isError || !workerQuery.data
                                        ? "无法读取邮件后台状态，请稍后重试"
                                      : !emailSendingEnabled
                                        ? "CODATA_PUBLIC_URL 未配置或格式无效，自动邮件发送已禁用"
                                        : undefined
                                  }
                                >
                                  <Send /> 发送
                                </Button>
                              ) : item.can_manage && item.status === "pending" && item.recipient_id ? (
                                <Button
                                  size="sm"
                                  variant="outline"
                                  onClick={() =>
                                    cancelMutation.mutate(item.recipient_id as number)
                                  }
                                  disabled={cancelMutation.isPending}
                                >
                                  取消
                                </Button>
                              ) : item.can_manage && item.status === "unknown" && item.recipient_id ? (
                                <div className="flex gap-1">
                                  <Button
                                    size="sm"
                                    variant="outline"
                                    onClick={() =>
                                      resolveUnknownMutation.mutate({
                                        recipientId: item.recipient_id as number,
                                        delivered: true,
                                      })
                                    }
                                    disabled={resolveUnknownMutation.isPending}
                                  >
                                    已送达
                                  </Button>
                                  <Button
                                    size="sm"
                                    variant="ghost"
                                    onClick={() =>
                                      resolveUnknownMutation.mutate({
                                        recipientId: item.recipient_id as number,
                                        delivered: false,
                                      })
                                    }
                                    disabled={resolveUnknownMutation.isPending}
                                  >
                                    未送达
                                  </Button>
                                </div>
                              ) : item.can_manage && item.status === "failed" && item.recipient_id ? (
                                <Button
                                  size="sm"
                                  variant="outline"
                                  onClick={() => retryItem(item)}
                                  disabled={retryMutation.isPending}
                                >
                                  重试
                                </Button>
                              ) : (
                                <span className="text-xs text-muted-foreground">—</span>
                              )}
                            </div>
                          </TableCell>
                        </TableRow>
                      );
                    })}
                  </TableBody>
                </Table>
                <div className="flex items-center justify-between px-4 py-3 text-sm text-muted-foreground">
                  <span>共 {fmtNumber(outboxQuery.data?.total ?? 0)} 位</span>
                  <div className="flex gap-2">
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={page <= 1}
                      onClick={() => {
                        setPage((value) => Math.max(1, value - 1));
                        setSelected({});
                      }}
                    >
                      上一页
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={
                        (outboxQuery.data?.total ?? 0) <=
                        page * (outboxQuery.data?.page_size ?? 50)
                      }
                      onClick={() => {
                        setPage((value) => value + 1);
                        setSelected({});
                      }}
                    >
                      下一页
                    </Button>
                  </div>
                </div>
              </>
            )}
          </Section>
        </div>
        </TabsContent>

        <TabsContent value="templates" className="space-y-6">
          <EmailTemplatesPanel onDirtyChange={setTemplateDirty} />
          {isAdmin ? (
            <EmailSignatureSection onDirtyChange={setSignatureDirty} />
          ) : null}
        </TabsContent>
      </Tabs>

      <Dialog
        open={accountDialogOpen}
        onOpenChange={(open) => {
          if (open) setAccountDialogOpen(true);
          else closeAccountDialog();
        }}
      >
        <DialogContent className="grid max-h-[85vh] grid-rows-[auto_minmax(0,1fr)_auto] gap-0 overflow-hidden p-0 sm:max-w-3xl">
          <DialogHeader className="space-y-1.5 border-b px-5 pt-5 pr-12 pb-3">
            <DialogTitle>
              {editingAccount ? "发件设置" : "添加发件账号"}
            </DialogTitle>
            <DialogDescription>
              配置 SMTP 与发送策略；模板和签名在「邮件模板」中维护。
            </DialogDescription>
          </DialogHeader>

          <div className="min-h-0 overflow-y-auto px-5 py-4">
            <div className="space-y-4">
              <section className="space-y-3">
                <h3 className="text-sm font-semibold">账号</h3>
                <div className="grid gap-3 sm:grid-cols-2">
                  {isAdmin && !editingAccount ? (
                    <div className="space-y-2">
                      <Label htmlFor="account-scope">账号范围</Label>
                      <Select
                        value={accountForm.scope}
                        onValueChange={(value) => updateAccountForm({ scope: value })}
                      >
                        <SelectTrigger id="account-scope" className="w-full"><SelectValue /></SelectTrigger>
                        <SelectContent>
                          <SelectItem value="personal">个人</SelectItem>
                          <SelectItem value="shared">共享（全员可用）</SelectItem>
                        </SelectContent>
                      </Select>
                    </div>
                  ) : null}
                  <div className="space-y-2">
                    <Label htmlFor="account-preset">服务商预设</Label>
                    <Select
                      value={accountPreset}
                      onValueChange={(value) => {
                        setAccountPreset(value);
                        const preset = SMTP_PRESETS.find((item) => item.value === value);
                        if (preset && preset.value !== "custom") {
                          updateAccountForm({
                            host: preset.host,
                            port: preset.port,
                            security: preset.security,
                            auth_method: preset.auth_method,
                          });
                        }
                      }}
                    >
                      <SelectTrigger id="account-preset" className="w-full"><SelectValue /></SelectTrigger>
                      <SelectContent>
                        {SMTP_PRESETS.map((item) => (
                          <SelectItem key={item.value} value={item.value}>
                            {item.label}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="account-label">账号昵称</Label>
                    <Input
                      id="account-label"
                      value={accountForm.label ?? ""}
                      onChange={(event) => updateAccountForm({ label: event.target.value })}
                      placeholder="例如：Jessi / NIHPLOD 中国"
                    />
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="account-from-name">发件人名称</Label>
                    <Input
                      id="account-from-name"
                      value={accountForm.from_name ?? ""}
                      onChange={(event) => updateAccountForm({ from_name: event.target.value })}
                      placeholder="例如：Jessi Zhang"
                    />
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="account-title">职位</Label>
                    <Input
                      id="account-title"
                      value={accountForm.sender_title ?? ""}
                      onChange={(event) =>
                        updateAccountForm({ sender_title: event.target.value })
                      }
                      placeholder="例如：品牌经理"
                    />
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="account-wechat">微信</Label>
                    <Input
                      id="account-wechat"
                      value={accountForm.sender_wechat ?? ""}
                      onChange={(event) =>
                        updateAccountForm({ sender_wechat: event.target.value })
                      }
                      placeholder="例如：jessi3587"
                    />
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="account-from-email">发件邮箱</Label>
                    <Input
                      id="account-from-email"
                      type="email"
                      value={accountForm.from_email}
                      onChange={(event) => updateAccountForm({ from_email: event.target.value })}
                      placeholder="ops@example.com"
                    />
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="account-reply-to">回复邮箱（可选）</Label>
                    <Input
                      id="account-reply-to"
                      type="email"
                      value={accountForm.reply_to ?? ""}
                      onChange={(event) => updateAccountForm({ reply_to: event.target.value })}
                      placeholder="reply@example.com"
                    />
                  </div>
                </div>
                {editingAccount ? (
                  <div className="flex items-center justify-between gap-3 border-t pt-3">
                    <div>
                      <Label htmlFor="account-enabled">启用发件账号</Label>
                      <p className="text-xs text-muted-foreground">
                        停用后，正在排队的发送会在下一轮暂停。
                      </p>
                    </div>
                    <Switch
                      id="account-enabled"
                      checked={accountForm.enabled ?? true}
                      onCheckedChange={(checked) =>
                        updateAccountForm({ enabled: checked })
                      }
                    />
                  </div>
                ) : null}
              </section>

              <section className="space-y-3 border-t pt-4">
                <h3 className="text-sm font-semibold">SMTP</h3>
                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="space-y-2">
                    <Label htmlFor="account-host">SMTP 主机</Label>
                    <Input
                      id="account-host"
                      value={accountForm.host}
                      onChange={(event) => updateAccountForm({ host: event.target.value })}
                    />
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="account-port">端口</Label>
                    <Input
                      id="account-port"
                      type="number"
                      value={accountForm.port}
                      onChange={(event) =>
                        updateAccountForm({ port: Number(event.target.value) || 0 })
                      }
                    />
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="account-security">加密方式</Label>
                    <Select
                      value={accountForm.security}
                      onValueChange={(value) => updateAccountForm({ security: value })}
                    >
                      <SelectTrigger id="account-security" className="w-full"><SelectValue /></SelectTrigger>
                      <SelectContent>
                        <SelectItem value="ssl">SSL（465）</SelectItem>
                        <SelectItem value="starttls">STARTTLS（587）</SelectItem>
                        <SelectItem value="none" disabled={!plaintextSmtpAllowed}>
                          明文（需服务端开启）
                        </SelectItem>
                      </SelectContent>
                    </Select>
                    {!plaintextSmtpAllowed ? (
                      <p className="text-xs text-muted-foreground">
                        服务端未开启明文 SMTP，请使用 SSL 或 STARTTLS。
                      </p>
                    ) : null}
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="account-auth-method">认证方式</Label>
                    <Select
                      value={accountForm.auth_method ?? "password"}
                      onValueChange={(value: "password" | "microsoft_oauth") =>
                        updateAccountForm(
                          value === "microsoft_oauth"
                            ? {
                                auth_method: value,
                                host: "smtp.office365.com",
                                port: 587,
                                security: "starttls",
                              }
                            : { auth_method: value },
                        )
                      }
                    >
                      <SelectTrigger id="account-auth-method" className="w-full"><SelectValue /></SelectTrigger>
                      <SelectContent>
                        <SelectItem value="password">密码 / 授权码</SelectItem>
                        <SelectItem value="microsoft_oauth">
                          Microsoft 365 OAuth 2.0（企业邮箱）
                        </SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="account-username">SMTP 用户名</Label>
                    <Input
                      id="account-username"
                      value={accountForm.username}
                      onChange={(event) => updateAccountForm({ username: event.target.value })}
                    />
                  </div>
                  {accountForm.auth_method === "microsoft_oauth" ? (
                    <>
                      <div className="space-y-2">
                        <Label htmlFor="account-oauth-tenant">微软租户 ID</Label>
                        <Input
                          id="account-oauth-tenant"
                          value={accountForm.oauth_tenant_id ?? ""}
                          onChange={(event) => updateAccountForm({ oauth_tenant_id: event.target.value })}
                          placeholder="00000000-0000-0000-0000-000000000000"
                        />
                      </div>
                      <div className="space-y-2">
                        <Label htmlFor="account-oauth-client">应用客户端 ID</Label>
                        <Input
                          id="account-oauth-client"
                          value={accountForm.oauth_client_id ?? ""}
                          onChange={(event) => updateAccountForm({ oauth_client_id: event.target.value })}
                          placeholder="00000000-0000-0000-0000-000000000000"
                        />
                      </div>
                      <p className="text-xs text-muted-foreground sm:col-span-2">
                        仅支持 Microsoft 365 组织邮箱，个人 Outlook.com 不支持此模式。应用需获得管理员同意的 SMTP.SendAsApp
                        权限，并确认目标邮箱已开启 SMTP AUTH；系统使用客户端凭据获取令牌，通过 XOAUTH2 发送。
                      </p>
                    </>
                  ) : null}
                  <div className="space-y-2 sm:col-span-2">
                    <Label htmlFor="account-password">
                      {accountForm.auth_method === "microsoft_oauth"
                        ? editingAccount
                          ? "新客户端密钥（留空不修改）"
                          : "应用客户端密钥"
                        : editingAccount
                          ? "新密码或授权码（留空不修改）"
                          : "密码 / 授权码"}
                    </Label>
                    <div className="relative">
                      <Input
                        id="account-password"
                        type={showAccountPassword ? "text" : "password"}
                        value={accountForm.password ?? ""}
                        onChange={(event) =>
                          updateAccountForm({ password: event.target.value })
                        }
                        autoComplete="new-password"
                        className="pr-9"
                      />
                      <button
                        type="button"
                        className="absolute top-1/2 right-1 inline-flex size-7 -translate-y-1/2 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground"
                        aria-label={
                          showAccountPassword ? "隐藏密码" : "显示密码"
                        }
                        onClick={() => setShowAccountPassword((value) => !value)}
                      >
                        {showAccountPassword ? (
                          <EyeOff className="size-4" />
                        ) : (
                          <Eye className="size-4" />
                        )}
                      </button>
                    </div>
                  </div>
                </div>
                <div className="space-y-2 border-t pt-4">
                  <Label htmlFor="account-test-recipient">测试收件邮箱（可选）</Label>
                  <div className="flex gap-2">
                    <Input
                      id="account-test-recipient"
                      type="email"
                      value={testRecipient}
                      onChange={(event) => setTestRecipient(event.target.value)}
                      placeholder="name@example.com"
                    />
                    {editingAccount ? (
                      <Button
                        variant="outline"
                        onClick={() =>
                          testMutation.mutate({
                            accountId: editingAccount.id,
                            sendTestTo: testRecipient.trim(),
                          })
                        }
                        disabled={testMutation.isPending || !testRecipient.trim()}
                      >
                        {testMutation.isPending ? (
                          <LoaderCircle className="animate-spin" />
                        ) : (
                          <Send />
                        )}
                        发送测试
                      </Button>
                    ) : null}
                  </div>
                  <p className="text-xs text-muted-foreground">
                    {editingAccount
                      ? "使用已保存的账号配置真实发送；如有修改请先保存。"
                      : "点击「保存并测试」可立即验证。填写邮箱会真实发送测试邮件；留空则只验证 SMTP 连接。"}
                  </p>
                </div>
              </section>

              <section className="space-y-3 border-t pt-4">
                <div className="rounded-lg border">
                  <button
                    type="button"
                    className="flex w-full items-center justify-between gap-3 px-3 py-2 text-left"
                    onClick={() => setAccountAdvancedOpen((value) => !value)}
                    aria-expanded={accountAdvancedOpen}
                  >
                    <div className="min-w-0">
                      <div className="text-sm font-medium">高级发送策略</div>
                      <div className="truncate text-xs text-muted-foreground">
                        {summarizeWeekdays(accountForm.weekdays ?? [])}{" "}
                        {accountForm.window_start ?? "09:00"}–
                        {accountForm.window_end ?? "18:00"} ·{" "}
                        {(accountForm.daily_limit ?? 0) > 0
                          ? `每日 ${accountForm.daily_limit} 封`
                          : "每日不限制"}{" "}
                        · 间隔 {accountForm.min_interval_seconds ?? 60}s
                        {accountForm.auto_mark_contacted ? " · 自动标记" : ""}
                      </div>
                    </div>
                    <ChevronDown
                      className={
                        accountAdvancedOpen
                          ? "size-4 shrink-0 rotate-180 transition-transform"
                          : "size-4 shrink-0 transition-transform"
                      }
                    />
                  </button>

                  {accountAdvancedOpen ? (
                    <div className="space-y-4 border-t px-3 py-4">
                      <div className="grid gap-3 sm:grid-cols-2">
                        <div className="space-y-2">
                          <Label htmlFor="account-weekday-mode">发送日</Label>
                          <Select
                            value={accountWeekdayMode}
                            onValueChange={(value) => {
                              setAccountWeekdayMode(value);
                              const presets: Record<string, number[]> = {
                                workdays: [1, 2, 3, 4, 5],
                                everyday: [1, 2, 3, 4, 5, 6, 7],
                                mon_sat: [1, 2, 3, 4, 5, 6],
                                weekend: [6, 7],
                              };
                              if (value === "custom") return;
                              updateAccountForm({ weekdays: presets[value] });
                            }}
                          >
                            <SelectTrigger id="account-weekday-mode" className="w-full">
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              <SelectItem value="workdays">工作日（周一至周五）</SelectItem>
                              <SelectItem value="everyday">每天</SelectItem>
                              <SelectItem value="mon_sat">周一至周六</SelectItem>
                              <SelectItem value="weekend">周末</SelectItem>
                              <SelectItem value="custom">自定义…</SelectItem>
                            </SelectContent>
                          </Select>
                        </div>
                        <div className="space-y-2">
                          <Label>发送时段</Label>
                          <div className="flex items-center gap-2">
                            <Input
                              type="time"
                              value={accountForm.window_start ?? "09:00"}
                              onChange={(event) =>
                                updateAccountForm({ window_start: event.target.value })
                              }
                              className="min-w-0 flex-1"
                              aria-label="开始时段"
                            />
                            <span className="text-xs text-muted-foreground">至</span>
                            <Input
                              type="time"
                              value={accountForm.window_end ?? "18:00"}
                              onChange={(event) =>
                                updateAccountForm({ window_end: event.target.value })
                              }
                              className="min-w-0 flex-1"
                              aria-label="结束时段"
                            />
                          </div>
                        </div>
                      </div>

                      {accountWeekdayMode === "custom" ? (
                        <div className="space-y-2">
                          <Label>自定义发送日</Label>
                          <MultiSelect
                            label="自定义发送日"
                            options={WEEKDAYS.map((day) => ({
                              value: String(day.value),
                              label: `周${day.label}`,
                            }))}
                            value={(accountForm.weekdays ?? []).map(String)}
                            onChange={(values) =>
                              updateAccountForm({
                                weekdays: values
                                  .map(Number)
                                  .sort((a, b) => a - b),
                              })
                            }
                            placeholder="选择发送日"
                            searchPlaceholder="搜索星期…"
                            emptyText="暂无"
                          />
                          {(accountForm.weekdays ?? []).length === 0 ? (
                            <p className="text-xs text-amber-600">至少选择一天。</p>
                          ) : null}
                        </div>
                      ) : null}

                      <div className="grid gap-3 border-t pt-3 sm:grid-cols-2">
                        <div className="space-y-2">
                          <Label htmlFor="account-daily">每日上限</Label>
                          <Input
                            id="account-daily"
                            type="number"
                            min={0}
                            max={500}
                            value={accountForm.daily_limit ?? 0}
                            onChange={(event) =>
                              updateAccountForm({
                                daily_limit: Math.min(
                                  500,
                                  Math.max(0, Number(event.target.value) || 0),
                                ),
                              })
                            }
                          />
                          <p className="text-xs text-muted-foreground">
                            0 表示不限制，仍受最小间隔和 SMTP 服务商限制。
                          </p>
                        </div>
                        <div className="space-y-2">
                          <Label htmlFor="account-interval">最小间隔（秒）</Label>
                          <Input
                            id="account-interval"
                            type="number"
                            min={1}
                            max={3600}
                            value={accountForm.min_interval_seconds ?? 60}
                            onChange={(event) =>
                              updateAccountForm({
                                min_interval_seconds: Math.max(
                                  1,
                                  Number(event.target.value) || 1,
                                ),
                              })
                            }
                          />
                        </div>
                      </div>

                      <div className="flex items-center justify-between gap-3 border-t pt-3">
                        <div>
                          <Label htmlFor="account-auto-mark">发送成功后标记已联系</Label>
                          <p className="text-xs text-muted-foreground">
                            仅当达人合作状态仍为未联系时更新。
                          </p>
                        </div>
                        <Switch
                          id="account-auto-mark"
                          checked={accountForm.auto_mark_contacted ?? true}
                          onCheckedChange={(checked) =>
                            updateAccountForm({ auto_mark_contacted: checked })
                          }
                        />
                      </div>
                    </div>
                  ) : null}
                </div>
              </section>
            </div>
          </div>

          <div className="flex flex-col-reverse gap-2 border-t bg-muted/40 px-5 py-3 sm:flex-row sm:items-center sm:justify-end">
            <p className="mr-auto hidden text-xs text-muted-foreground sm:block">
              密码或客户端密钥只保存加密结果，保存后无法查看原文。
            </p>
            <Button variant="outline" onClick={closeAccountDialog}>
              取消
            </Button>
            {!editingAccount ? (
              <Button
                variant="outline"
                onClick={() =>
                  accountMutation.mutate({
                    testAfterSave: true,
                    sendTestTo: testRecipient.trim(),
                  })
                }
                disabled={accountMutation.isPending || accountFormIncomplete}
              >
                {accountMutation.isPending ? (
                  <LoaderCircle className="animate-spin" />
                ) : (
                  <Send />
                )}
                保存并测试
              </Button>
            ) : null}
            <Button
              onClick={() => accountMutation.mutate({})}
              disabled={accountMutation.isPending || accountFormIncomplete}
            >
              {accountMutation.isPending ? (
                <LoaderCircle className="animate-spin" />
              ) : null}
              保存
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </Page>
  );
}
