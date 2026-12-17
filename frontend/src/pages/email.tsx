import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import {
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
  EmailOutboxItem,
} from "@/shared/types";
import { EmailAccountDialog } from "@/components/email-account-dialog";
import { WEEKDAYS } from "@/components/email-account-shared";
import { EmailReadinessCard } from "@/components/email-readiness";
import { EmailSuppressionSection } from "@/components/email-suppression";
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
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";

const BASE_PLATFORMS = [
  { value: "xhs", label: "小红书" },
  { value: "douyin", label: "抖音" },
];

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

function accountPolicyLabel(account: EmailAccount) {
  const defaultWeekdays = [1, 2, 3, 4, 5].join(",");
  const isDefault =
    account.daily_limit === 0 &&
    account.min_interval_seconds === 60 &&
    (account.jitter_seconds ?? 30) === 30 &&
    account.window_start === "09:00" &&
    account.window_end === "18:00" &&
    [...account.weekdays].sort((a, b) => a - b).join(",") === defaultWeekdays &&
    account.auto_mark_contacted;
  if (isDefault) return "默认策略";
  return [
    account.daily_limit > 0 ? `每日 ${account.daily_limit} 封` : "每日不限",
    `间隔 ${account.min_interval_seconds}s`,
    account.jitter_seconds && account.jitter_seconds !== 30
      ? `抖动 ${account.jitter_seconds}s`
      : null,
    `${account.window_start}–${account.window_end}`,
    `周${[...account.weekdays]
      .sort((a, b) => a - b)
      .map((day) => WEEKDAYS.find((item) => item.value === day)?.label || day)
      .join("")}`,
    account.auto_mark_contacted ? null : "不自动标记",
    account.timezone === "Asia/Shanghai" ? null : `时区 ${account.timezone}`,
  ]
    .filter(Boolean)
    .join(" · ");
}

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
  const [selectedTemplateId, setSelectedTemplateId] = useState<number | null>(null);
  const [testSendAccount, setTestSendAccount] = useState<EmailAccount | null>(null);
  const [testSendEmail, setTestSendEmail] = useState("");
  const [publicUrlInput, setPublicUrlInput] = useState("");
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
    enabled: tab === "outbox" || tab === "accounts" || tab === "templates",
  });
  const workerQuery = useQuery({
    queryKey: ["email-worker-status"],
    queryFn: api.getEmailWorkerStatus,
    refetchInterval: 10000,
    enabled: tab === "outbox" || tab === "accounts",
  });
  useEffect(() => {
    if (settingsQuery.data?.email_public_url !== undefined) {
      setPublicUrlInput(settingsQuery.data.email_public_url);
    }
  }, [settingsQuery.data?.email_public_url]);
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
  const hasReadyAccount = accounts.some(
    (account) =>
      account.enabled &&
      !account.auth_error &&
      Boolean(account.last_test_at) &&
      !account.last_test_error,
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
    setAccountDirty(false);
    setAccountDialogOpen(true);
  };

  const openEditAccount = (account: EmailAccount) => {
    setEditingAccount(account);
    setAccountDirty(false);
    setAccountDialogOpen(true);
  };

  const handleAccountSaved = async (saved: EmailAccount) => {
    setSelectedAccountId(String(saved.id));
    setEditingAccount(saved);
    await queryClient.invalidateQueries({ queryKey: ["email-accounts"] });
    await queryClient.invalidateQueries({ queryKey: ["email-outbox"] });
  };
  const testMutation = useMutation({
    mutationFn: ({
      accountId,
      sendTestTo = "",
    }: {
      accountId: number;
      sendTestTo?: string;
    }) => api.testEmailAccount(accountId, sendTestTo),
    onSuccess: async (result, variables) => {
      toast.success(
        result.sent_test
          ? "SMTP 测试邮件已发送"
          : "SMTP 连接和登录验证成功，未发送邮件",
      );
      if (variables.sendTestTo) {
        setTestSendAccount(null);
        setTestSendEmail("");
      }
      await queryClient.invalidateQueries({ queryKey: ["email-accounts"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "SMTP 测试失败"),
  });
  const toggleAccountMutation = useMutation({
    mutationFn: (account: EmailAccount) =>
      api.updateEmailAccount(account.id, { enabled: !account.enabled }),
    onSuccess: async (_result, account) => {
      toast.success(account.enabled ? "发件账号已停用" : "发件账号已启用");
      await queryClient.invalidateQueries({ queryKey: ["email-accounts"] });
      await queryClient.invalidateQueries({ queryKey: ["email-outbox"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "操作失败"),
  });
  const publicUrlMutation = useMutation({
    mutationFn: (publicUrl: string) => api.updateEmailPublicUrl(publicUrl),
    onSuccess: async (data) => {
      toast.success(
        data.email_public_url_valid
          ? "对外访问地址已保存，自动发件已就绪"
          : "对外访问地址已清空，自动发件已暂停",
      );
      setPublicUrlInput(data.email_public_url ?? "");
      queryClient.setQueryData(["settings"], data);
      await queryClient.invalidateQueries({ queryKey: ["settings"] });
      await queryClient.invalidateQueries({ queryKey: ["email-worker-status"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "保存对外访问地址失败"),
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
      toast.error("自动发件尚未就绪：请先配置对外访问地址");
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

  useUnsavedGuard(
    (accountDialogOpen && accountDirty) || templateDirty || signatureDirty,
    "邮件设置修改尚未保存，确定离开当前页面？",
  );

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

        {tab === "outbox" && (accountsQuery.isError || templatesQuery.isError) ? (
          <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
            无法读取发件账号或模板：
            {accountsQuery.error instanceof Error
              ? accountsQuery.error.message
              : templatesQuery.error instanceof Error
                ? templatesQuery.error.message
                : "请稍后重试"}
          </div>
        ) : null}

        {tab === "outbox" && settingsQuery.isError ? (
          <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
            无法读取发件设置：
            {settingsQuery.error instanceof Error
              ? settingsQuery.error.message
              : "请稍后重试"}
          </div>
        ) : null}

        {tab === "outbox" &&
        !settingsQuery.isLoading &&
        !settingsQuery.isError &&
        !accountsQuery.isLoading &&
        !accountsQuery.isError &&
        !templatesQuery.isLoading &&
        !templatesQuery.isError ? (
          <EmailReadinessCard
            isAdmin={isAdmin}
            publicUrl={publicUrlInput}
            publicUrlValid={settingsQuery.data?.email_public_url_valid === true}
            workerError={workerQuery.isError}
            workerStale={workerQuery.data?.stale === true && settingsQuery.data?.email_public_url_valid === true}
            workerLastTickAt={workerQuery.data?.last_tick_at}
            workerLastError={workerQuery.data?.last_error}
            hasAccounts={accounts.length > 0}
            hasReadyAccount={hasReadyAccount}
            hasTemplate={templates.some(
              (item) => Boolean(String(item.subject || "").trim() && String(item.body || "").trim()),
            )}
            savingPublicUrl={publicUrlMutation.isPending}
            formatTime={(value) => (value ? fmtDateTime(value) : "从未")}
            onPublicUrlChange={setPublicUrlInput}
            onSavePublicUrl={() => publicUrlMutation.mutate(publicUrlInput.trim())}
            onOpenAccounts={() => setTab("accounts")}
            onOpenTemplates={() => setTab("templates")}
          />
        ) : null}

        {tab === "outbox" &&
        isAdmin &&
        !settingsQuery.isLoading &&
        !settingsQuery.isError &&
        settingsQuery.data?.email_public_url_valid === true &&
        !accountsQuery.isLoading &&
        !accountsQuery.isError &&
        !templatesQuery.isLoading &&
        !templatesQuery.isError ? (
          <details className="rounded-lg border bg-card px-3 py-2 text-xs">
            <summary className="cursor-pointer select-none text-muted-foreground">
              对外访问地址：{settingsQuery.data.email_public_url || "未配置"}（修改 / 清空）
            </summary>
            <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:items-center">
              <Input
                aria-label="修改对外访问地址"
                value={publicUrlInput}
                onChange={(event) => setPublicUrlInput(event.target.value)}
                placeholder="https://codata.example.com"
              />
              <Button
                size="sm"
                onClick={() => publicUrlMutation.mutate(publicUrlInput.trim())}
                disabled={publicUrlMutation.isPending}
              >
                保存地址
              </Button>
            </div>
            <p className="mt-1 text-muted-foreground">
              清空后保存会暂停自动发件，保存后立即生效。
            </p>
          </details>
        ) : null}

        <TabsContent value="accounts" className="space-y-6">
        <div className="space-y-6">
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
                    <TableHead>账号 / 发件人</TableHead>
                    <TableHead>策略</TableHead>
                    <TableHead>状态</TableHead>
                    <TableHead className="text-right">操作</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {accounts.map((account) => (
                    <TableRow key={account.id}>
                      <TableCell>
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-medium">
                            {account.label || account.from_name || account.from_email}
                          </span>
                          <Badge variant="outline" className="font-normal">
                            {account.scope === "shared" ? "共享" : "个人"}
                          </Badge>
                        </div>
                        <div className="text-xs text-muted-foreground">
                          {account.from_email} · {account.host}:{account.port}
                        </div>
                      </TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        <span
                          title={`${account.window_start}–${account.window_end} · 周${account.weekdays
                            .map((day) => WEEKDAYS.find((item) => item.value === day)?.label || day)
                            .join("")}`}
                        >
                          {accountPolicyLabel(account)}
                        </span>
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
                        <div className="flex flex-wrap justify-end gap-1">
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => testMutation.mutate({ accountId: account.id })}
                            disabled={testMutation.isPending}
                            title="只验证 SMTP 连接和登录，不发送邮件"
                          >
                            测试连接
                          </Button>
                          {account.can_manage ? (
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() => {
                                setTestSendAccount(account);
                                setTestSendEmail(account.from_email);
                              }}
                              disabled={!account.enabled || testMutation.isPending}
                              title="向指定邮箱真实发送一封测试邮件"
                            >
                              发送测试邮件
                            </Button>
                          ) : null}
                          {account.can_manage ? (
                            <Button
                              size="icon-sm"
                              variant="ghost"
                              aria-label={account.enabled ? "停用发件账号" : "启用发件账号"}
                              title={account.enabled ? "停用账号" : "启用账号"}
                              onClick={() => toggleAccountMutation.mutate(account)}
                              disabled={toggleAccountMutation.isPending}
                            >
                              {account.enabled ? <Pause /> : <Play />}
                            </Button>
                          ) : null}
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
          {isAdmin ? <EmailSuppressionSection /> : null}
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
                            {account.label || account.from_name || account.from_email}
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
                                        ? "自动发件尚未就绪：请先配置对外访问地址"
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
                          ? "自动发件尚未就绪：请先配置对外访问地址"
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

      <EmailAccountDialog
        open={accountDialogOpen}
        account={editingAccount}
        isAdmin={isAdmin}
        plaintextSmtpAllowed={plaintextSmtpAllowed}
        onOpenChange={(nextOpen) => {
          setAccountDialogOpen(nextOpen);
          if (!nextOpen) setEditingAccount(null);
        }}
        onDirtyChange={setAccountDirty}
        onSaved={handleAccountSaved}
      />

      <Dialog
        open={Boolean(testSendAccount)}
        onOpenChange={(open) => {
          if (!open && !testMutation.isPending) {
            setTestSendAccount(null);
            setTestSendEmail("");
          }
        }}
      >
        {testSendAccount ? (
          <DialogContent className="sm:max-w-md">
            <DialogHeader>
              <DialogTitle>发送测试邮件</DialogTitle>
              <DialogDescription>
                使用 {testSendAccount.from_email} 的真实 SMTP 配置发送一封测试邮件。
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-2">
              <Label htmlFor="test-send-email">收件邮箱</Label>
              <Input
                id="test-send-email"
                type="email"
                value={testSendEmail}
                onChange={(event) => setTestSendEmail(event.target.value)}
                placeholder="name@example.com"
                readOnly={!isAdmin}
              />
              <p className="text-xs text-muted-foreground">
                {isAdmin
                  ? "管理员可发送到任意邮箱；测试发送会真实投递。"
                  : "普通成员仅可发送到该账号自己的发件邮箱。"}
              </p>
            </div>
            <div className="flex justify-end gap-2">
              <Button
                variant="outline"
                onClick={() => {
                  setTestSendAccount(null);
                  setTestSendEmail("");
                }}
                disabled={testMutation.isPending}
              >
                取消
              </Button>
              <Button
                onClick={() => {
                  if (!testSendAccount) return;
                  testMutation.mutate({
                    accountId: testSendAccount.id,
                    sendTestTo: testSendEmail.trim(),
                  });
                }}
                disabled={testMutation.isPending || !testSendEmail.trim()}
              >
                {testMutation.isPending ? (
                  <LoaderCircle className="animate-spin" />
                ) : (
                  <Send />
                )}
                确认发送
              </Button>
            </div>
          </DialogContent>
        ) : null}
      </Dialog>
    </Page>
  );
}
