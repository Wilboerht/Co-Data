import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, ExternalLink, Info, LoaderCircle, Plus, Trash2, UserCheck } from "lucide-react";
import { toast } from "sonner";
import { api } from "@/shared/api";
import { fmtDate, fmtDateTime, fmtNumber, safeHttpUrl, shorten } from "@/shared/format";
import { useAuth } from "@/shared/auth-context";
import { useUnsavedGuard } from "@/shared/use-unsaved-guard";
import { useRound } from "@/shared/round-context";
import type {
  CooperationStatusDef,
  CreatorDetail,
  StatusDef,
  CreatorEmail,
} from "@/shared/types";
import { Badge } from "@/components/ui/badge";
import { CooperationRecords } from "@/components/cooperation-cases";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "cn";

export function CreatorSheet({
  roundId,
  detailKey,
  statuses,
  cooperationStatuses,
  onClose,
  onCancelSwitch,
}: {
  roundId: number;
  detailKey: string;
  statuses: StatusDef[];
  cooperationStatuses: CooperationStatusDef[];
  onClose: () => void;
  onCancelSwitch?: (roundId: number, detailKey?: string) => void;
}) {
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const canCollect = user?.role === "admin" || Boolean(user?.can_collect);
  const { refreshRounds } = useRound();
  const dirtyRef = useRef(false);
  const cooperationDirtyRef = useRef(false);
  const bypassGuardRef = useRef(false);
  const [dirty, setDirty] = useState(false);
  const [cooperationDirty, setCooperationDirty] = useState(false);
  const [activeRoundId, setActiveRoundId] = useState(roundId);
  const [activeDetailKey, setActiveDetailKey] = useState(detailKey);
  const [closeConfirmOpen, setCloseConfirmOpen] = useState(false);
  const [switchConfirmOpen, setSwitchConfirmOpen] = useState(false);
  const [pendingSwitch, setPendingSwitch] = useState<{
    roundId: number;
    detailKey: string;
  } | null>(null);
  const switchResolvedRef = useRef(false);
  const [platform, userId] = activeDetailKey.split("|");
  useEffect(() => {
    if (roundId === activeRoundId && detailKey === activeDetailKey) {
      if (pendingSwitch) setPendingSwitch(null);
      return;
    }
    if (dirtyRef.current || cooperationDirtyRef.current) {
      if (
        !pendingSwitch ||
        pendingSwitch.roundId !== roundId ||
        pendingSwitch.detailKey !== detailKey
      ) {
        setPendingSwitch({ roundId, detailKey });
      }
      switchResolvedRef.current = false;
      setSwitchConfirmOpen(true);
      return;
    }
    setActiveRoundId(roundId);
    setActiveDetailKey(detailKey);
  }, [roundId, detailKey, activeRoundId, activeDetailKey, pendingSwitch]);
  const cancelSwitch = () => {
    const previousRound = activeRoundId;
    const previousKey = activeDetailKey;
    setPendingSwitch(null);
    setSwitchConfirmOpen(false);
    onCancelSwitch?.(previousRound, previousKey);
  };
  const confirmSwitch = () => {
    if (!pendingSwitch) return;
    dirtyRef.current = false;
    cooperationDirtyRef.current = false;
    setDirty(false);
    setCooperationDirty(false);
    switchResolvedRef.current = true;
    setPendingSwitch(null);
    setSwitchConfirmOpen(false);
    setActiveRoundId(pendingSwitch.roundId);
    setActiveDetailKey(pendingSwitch.detailKey);
  };
  const detail = useQuery({
    queryKey: ["creator", activeRoundId, platform, userId],
    queryFn: () => api.getCreator(activeRoundId, platform, userId),
    enabled: Boolean(platform && userId),
  });
  const requestClose = () => {
    if (dirtyRef.current || cooperationDirtyRef.current) {
      setCloseConfirmOpen(true);
      return;
    }
    onClose();
  };
  useUnsavedGuard(dirty || cooperationDirty, "有未保存的标注，确定离开当前页面？", bypassGuardRef);

  return (
    <Sheet open onOpenChange={(open) => { if (!open) requestClose(); }}>
      <SheetContent className="w-full gap-0 border-0 bg-transparent p-0 shadow-none data-[side=right]:sm:max-w-[980px] [&_[data-slot=sheet-close]]:top-5 [&_[data-slot=sheet-close]]:right-5">
        {detail.isLoading ? (
          <div className="m-3 flex min-h-0 flex-1 flex-col overflow-hidden rounded-lg border bg-popover shadow-lg">
            <SheetHeader className="shrink-0 border-b px-4 py-4 pr-12">
              <SheetTitle>达人详情</SheetTitle>
            </SheetHeader>
            <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
              <div className="space-y-3">
                <Skeleton className="h-8 w-1/2" />
                <Skeleton className="h-24 w-full" />
                <Skeleton className="h-40 w-full" />
              </div>
            </div>
          </div>
        ) : detail.error ? (
          <div className="m-3 flex min-h-0 flex-1 flex-col overflow-hidden rounded-lg border bg-popover shadow-lg">
            <SheetHeader className="shrink-0 border-b px-4 py-4 pr-12">
              <SheetTitle>达人详情</SheetTitle>
            </SheetHeader>
            <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
              <div className="space-y-2">
                <p className="text-sm text-destructive">
                  {detail.error instanceof Error ? detail.error.message : "加载详情失败"}
                </p>
                <Button variant="outline" size="sm" onClick={() => void detail.refetch()}>
                  重试
                </Button>
              </div>
            </div>
          </div>
        ) : detail.data ? (
          <CreatorDetailForm
            key={`${activeRoundId}:${platform}:${userId}`}
            roundId={activeRoundId}
            detail={detail.data}
            statuses={statuses}
            cooperationStatuses={cooperationStatuses}
            onCooperationDirtyChange={(value) => {
              cooperationDirtyRef.current = value;
              setCooperationDirty(value);
            }}
            onSaved={async (updated) => {
              await queryClient.invalidateQueries({ queryKey: ["creators"] });
              await queryClient.invalidateQueries({ queryKey: ["facets"] });
              await queryClient.invalidateQueries({ queryKey: ["dashboard"] });
              await queryClient.invalidateQueries({ queryKey: ["activity"] });
              await refreshRounds();
              queryClient.setQueryData(["creator", activeRoundId, platform, userId], updated);
            }}
              onDirtyChange={(value) => {
                dirtyRef.current = value;
                setDirty(value);
              }}
          />
        ) : (
          <div className="m-3 flex min-h-0 flex-1 flex-col overflow-hidden rounded-lg border bg-popover shadow-lg">
            <SheetHeader className="shrink-0 border-b px-4 py-4 pr-12">
              <SheetTitle>达人详情</SheetTitle>
            </SheetHeader>
            <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
              <p className="text-sm text-muted-foreground">
                未找到该达人，链接可能已失效。
              </p>
            </div>
          </div>
        )}
        <AlertDialog open={closeConfirmOpen} onOpenChange={setCloseConfirmOpen}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>放弃未保存的修改？</AlertDialogTitle>
              <AlertDialogDescription>
              人工标注仍在自动保存或保存失败，关闭后未完成的修改会丢失。
            </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel>继续编辑</AlertDialogCancel>
              <AlertDialogAction
                variant="destructive"
                onClick={() => {
                  setCloseConfirmOpen(false);
                  dirtyRef.current = false;
                  cooperationDirtyRef.current = false;
                  setDirty(false);
                  setCooperationDirty(false);
                  bypassGuardRef.current = true;
                  onClose();
                }}
              >
                放弃并关闭
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
        <AlertDialog
          open={switchConfirmOpen}
          onOpenChange={(open) => {
            if (open) {
              setSwitchConfirmOpen(true);
              return;
            }
            if (switchResolvedRef.current) {
              switchResolvedRef.current = false;
              setSwitchConfirmOpen(false);
              return;
            }
            cancelSwitch();
          }}
        >
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>
                {canCollect ? "放弃当前修改并切换轮次？" : "放弃当前修改并切换达人？"}
              </AlertDialogTitle>
              <AlertDialogDescription>
                {canCollect
                  ? "当前轮次的标注尚未保存完成。继续编辑可返回原轮次，切换后这些修改不会保留。"
                  : "当前资料的标注尚未保存完成。继续编辑可返回原资料，切换后这些修改不会保留。"}
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel
                onClick={() => {
                  cancelSwitch();
                }}
              >
                返回原{canCollect ? "轮次" : "资料"}
              </AlertDialogCancel>
              <AlertDialogAction
                variant="destructive"
                onClick={() => {
                  confirmSwitch();
                }}
              >
                放弃修改并切换
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      </SheetContent>
    </Sheet>
  );
}

function CreatorDetailForm({
  roundId,
  detail,
  statuses,
  cooperationStatuses,
  onSaved,
  onCooperationDirtyChange,
  onDirtyChange,
}: {
  roundId: number;
  detail: CreatorDetail;
  statuses: StatusDef[];
  cooperationStatuses: CooperationStatusDef[];
  onSaved: (detail: CreatorDetail) => Promise<void>;
  onCooperationDirtyChange: (dirty: boolean) => void;
  onDirtyChange: (dirty: boolean) => void;
}) {
  const [status, setStatus] = useState(detail.status || "pending");
  const [direction, setDirection] = useState(detail.match_direction || "");
  const [tags, setTags] = useState(detail.tags_manual || "");
  const [remark, setRemark] = useState(detail.remark || "");
  const [descExpanded, setDescExpanded] = useState(false);
  const initialBase = {
    status: detail.status || "pending",
    match_direction: detail.match_direction || "",
    tags_manual: detail.tags_manual || "",
    remark: detail.remark || "",
    updated_at: detail.updated_at || "",
  };
  const [base, setBase] = useState(initialBase);
  const [conflict, setConflict] = useState(false);
  const baseRef = useRef(base);
  const localRef = useRef({
    status: initialBase.status,
    direction: initialBase.match_direction,
    tags: initialBase.tags_manual,
    remark: initialBase.remark,
  });
  localRef.current = { status, direction, tags, remark };
  const onDirtyChangeRef = useRef(onDirtyChange);
  onDirtyChangeRef.current = onDirtyChange;
  useEffect(
    () => () => {
      onDirtyChangeRef.current(false);
    },
    [],
  );
  const [pendingOwner, setPendingOwner] = useState<{ userId: number | null; username: string } | null>(null);
  const { user } = useAuth();
  const canCollect = user?.role === "admin" || Boolean(user?.can_collect);
  const canSendEmail = user?.role === "admin" || Boolean(user?.can_send_email);
  const queryClient = useQueryClient();
  const [newEmail, setNewEmail] = useState("");
  const emailsQuery = useQuery({
    queryKey: ["creator-emails", detail.platform, detail.user_id],
    queryFn: () => api.getCreatorEmails(detail.platform, detail.user_id),
    enabled: canSendEmail,
  });
  const addEmailMutation = useMutation({
    mutationFn: () =>
      api.addCreatorEmail(detail.platform, detail.user_id, {
        email: newEmail.trim(),
        is_primary: (emailsQuery.data?.items.length ?? 0) === 0,
      }),
    onSuccess: async () => {
      setNewEmail("");
      toast.success("邮箱已添加");
      await queryClient.invalidateQueries({
        queryKey: ["creator-emails", detail.platform, detail.user_id],
      });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "添加邮箱失败"),
  });
  const deleteEmailMutation = useMutation({
    mutationFn: (emailId: number) => api.deleteCreatorEmail(emailId),
    onSuccess: async () => {
      toast.success("邮箱已删除");
      await queryClient.invalidateQueries({
        queryKey: ["creator-emails", detail.platform, detail.user_id],
      });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "删除邮箱失败"),
  });
  const primaryEmailMutation = useMutation({
    mutationFn: (emailId: number) => api.setPrimaryCreatorEmail(emailId),
    onSuccess: async () => {
      toast.success("已设为主邮箱");
      await queryClient.invalidateQueries({
        queryKey: ["creator-emails", detail.platform, detail.user_id],
      });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "设置失败"),
  });
  const loadedKey = useRef("");

  useEffect(() => {
    const key = `${detail.platform}|${detail.user_id}`;
    const server = {
      status: detail.status || "pending",
      match_direction: detail.match_direction || "",
      tags_manual: detail.tags_manual || "",
      remark: detail.remark || "",
      updated_at: detail.updated_at || "",
    };
    if (loadedKey.current !== key) {
      loadedKey.current = key;
      baseRef.current = server;
      setBase(server);
      setStatus(server.status);
      setDirection(server.match_direction);
      setTags(server.tags_manual);
      setRemark(server.remark);
      setConflict(false);
      setDescExpanded(false);
      return;
    }
    const previous = baseRef.current;
    const serverChanged =
      server.status !== previous.status ||
      server.match_direction !== previous.match_direction ||
      server.tags_manual !== previous.tags_manual ||
      server.remark !== previous.remark;
    const versionChanged = server.updated_at !== previous.updated_at;
    if (!serverChanged && !versionChanged) return;
    const local = localRef.current;
    const localDirty =
      local.status !== previous.status ||
      local.direction !== previous.match_direction ||
      local.tags !== previous.tags_manual ||
      local.remark !== previous.remark;
    baseRef.current = server;
    setBase(server);
    if (!serverChanged) return;
    if (!localDirty) {
      setStatus(server.status);
      setDirection(server.match_direction);
      setTags(server.tags_manual);
      setRemark(server.remark);
      setConflict(false);
    } else {
      setConflict(true);
    }
  }, [
    detail.platform,
    detail.user_id,
    detail.status,
    detail.match_direction,
    detail.tags_manual,
    detail.remark,
    detail.updated_at,
  ]);

  const statusDirty = status !== base.status;
  const directionDirty = direction !== base.match_direction;
  const tagsDirty = tags !== base.tags_manual;
  const remarkDirty = remark !== base.remark;
  const reviewDirty = statusDirty || directionDirty || tagsDirty || remarkDirty;
  const dirty = reviewDirty;

  useEffect(() => {
    onDirtyChange(dirty);
  }, [dirty, onDirtyChange]);

  const mutation = useMutation({
    mutationFn: () => {
      if (!detail) throw new Error("达人资料未加载");
      const payload: {
        status?: string;
        match_direction?: string;
        tags_manual?: string;
        remark?: string;
        expected_status?: string;
        expected_updated_at?: string;
      } = {};
      if (statusDirty) payload.status = status;
      if (directionDirty) payload.match_direction = direction;
      if (tagsDirty) payload.tags_manual = tags;
      if (remarkDirty) payload.remark = remark;
      if (reviewDirty) {
        if (statusDirty) payload.expected_status = base.status;
        payload.expected_updated_at = base.updated_at || undefined;
      }
      return api.updateCreator(roundId, detail.platform, detail.user_id, payload);
    },
    onSuccess: async (updated) => {
      const server = {
        status: updated.status || "pending",
        match_direction: updated.match_direction || "",
        tags_manual: updated.tags_manual || "",
        remark: updated.remark || "",
        updated_at: updated.updated_at || "",
      };
      baseRef.current = server;
      setBase(server);
      setConflict(false);
      await onSaved(updated);
      toast.success("已自动保存", { id: "creator-autosave" });
    },
    onError: async (error) => {
      toast.error(error instanceof Error ? error.message : "自动保存失败", {
        id: "creator-autosave",
      });
      await queryClient.invalidateQueries({ queryKey: ["creator", roundId, detail.platform, detail.user_id] });
      await queryClient.invalidateQueries({ queryKey: ["creators"] });
    },
  });

  useEffect(() => {
    if (!reviewDirty || conflict || mutation.isPending || mutation.isError) return;
    const timer = window.setTimeout(() => mutation.mutate(), 500);
    return () => window.clearTimeout(timer);
  }, [
    reviewDirty,
    conflict,
    status,
    direction,
    tags,
    remark,
    base.status,
    base.match_direction,
    base.tags_manual,
    base.remark,
    base.updated_at,
    mutation.isPending,
    mutation.isError,
    mutation.mutate,
  ]);

  const claimMutation = useMutation({
    mutationFn: (action: "claim" | "release") =>
      action === "claim"
        ? api.claimCreator(roundId, detail.platform, detail.user_id)
        : api.releaseCreator(roundId, detail.platform, detail.user_id),
    onSuccess: async (updated, action) => {
      await onSaved(updated);
      toast.success(action === "claim" ? "已设为跟进人" : "已结束跟进");
    },
    onError: async (error) => {
      toast.error(error instanceof Error ? error.message : "跟进人设置失败");
      await queryClient.invalidateQueries({ queryKey: ["creator", roundId, detail.platform, detail.user_id] });
      await queryClient.invalidateQueries({ queryKey: ["creators"] });
    },
  });

  const ownersQuery = useQuery({
    queryKey: ["creator-owners"],
    queryFn: api.getCreatorOwners,
    staleTime: 300_000,
  });
  const canAssignOwner =
    user?.role === "admin" ||
    (detail.owner_user_id != null && detail.owner_user_id === user?.id);
  const ownerChoices = [...(ownersQuery.data ?? [])];
  if (
    detail.owner_user_id != null &&
    !ownerChoices.some((owner) => owner.id === detail.owner_user_id)
  ) {
    ownerChoices.unshift({
      id: detail.owner_user_id,
      username: detail.owner_username || `用户 ${detail.owner_user_id}`,
      role: "",
      can_collect: 0,
      can_edit_leads: 0,
    });
  }

  const assignOwnerMutation = useMutation({
    mutationFn: (ownerUserId: number | null) =>
      api.assignCreator(roundId, detail.platform, detail.user_id, ownerUserId),
    onSuccess: async (updated, ownerUserId) => {
      await onSaved(updated);
      const nextOwner = ownerChoices.find((owner) => owner.id === ownerUserId);
      toast.success(
        ownerUserId == null
          ? "已结束跟进"
          : `已转交给 ${nextOwner?.username || "他人"}`,
      );
    },
    onError: async (error) => {
      toast.error(error instanceof Error ? error.message : "跟进人调整失败");
      await queryClient.invalidateQueries({ queryKey: ["creator", roundId, detail.platform, detail.user_id] });
      await queryClient.invalidateQueries({ queryKey: ["creators"] });
    },
  });

  const metrics = useMemo(
    () => [
      ["粉丝", fmtNumber(detail.fans)],
      ["笔记数", fmtNumber(detail.posted)],
      ["总点赞", fmtNumber(detail.liked)],
      ["互动量", fmtNumber(detail.interaction)],
    ],
    [detail.fans, detail.interaction, detail.liked, detail.posted],
  );

  const creatorTags = detail.creator_tags ?? [];
  const autoTags = detail.auto_tags ?? [];
  const sourceKeywords = detail.source_keywords ?? [];
  const sourceLabels = detail.source_labels ?? [];
  const notes = detail.notes ?? [];

  const sampleStats = [
    ["笔记", detail.sample_notes],
    ["点赞", detail.sample_likes],
    ["收藏", detail.sample_collected],
    ["评论", detail.sample_comments],
    ["互动", detail.sample_interactions],
  ] as const;
  const hasSampleData = sampleStats.some(([, value]) => value > 0);

  const sourceRound =
    detail.data_round && detail.data_round !== detail.round_name
      ? detail.data_round
      : "";
  const concreteMetadata: [string, string][] = [
    ["采用状态", detail.round_status_label],
    ["合作更新时间", detail.cooperation_updated_at ? fmtDateTime(detail.cooperation_updated_at) : ""],
    ["粉丝层级", detail.fans_tier],
    ["账号 ID", detail.account_id],
    ["小红书号", detail.red_id],
    ["当前轮次", detail.round_name],
    ["来源轮次", sourceRound],
    ["IP 属地", detail.ip_location],
    ["关注数", detail.follows != null ? fmtNumber(detail.follows) : ""],
    ["总收藏", detail.collected != null ? fmtNumber(detail.collected) : ""],
    ["认证信息", detail.verify_info],
    ["合作主平台", detail.cooperation_platform],
    ["资料更新", detail.fetched_at ? fmtDateTime(detail.fetched_at) : ""],
    ["平台标签", creatorTags.join("、")],
    ["自动标签", autoTags.join("、")],
    ["来源标签", sourceLabels.join("、")],
    ["原始标题", detail.raw_title],
  ].filter(
    (entry): entry is [string, string] =>
      Boolean(entry[1]?.trim()) &&
      (canCollect || (entry[0] !== "当前轮次" && entry[0] !== "来源轮次")),
  );
  const copyValue = async (value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      toast.success("已复制");
    } catch {
      toast.error("复制失败");
    }
  };
  const profileHref = safeHttpUrl(detail.profile_url);
  const enrichmentLabel = {
    not_fetched: "未抓取",
    partial: "部分完整",
    complete: "完整",
  }[detail.enrichment_status ?? "not_fetched"];

  return (
    <>
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3 lg:flex-row lg:overflow-hidden">
      <section className="order-1 flex min-h-0 flex-col overflow-hidden rounded-lg border bg-popover shadow-lg lg:order-2 lg:min-w-0 lg:flex-1">
        <SheetHeader className="shrink-0 border-b px-4 py-4 pr-12">
          <div className="flex items-start gap-3">
            {detail.avatar ? (
              <img
                src={detail.avatar}
                alt=""
                width={40}
                height={40}
                referrerPolicy="no-referrer"
                className="size-10 shrink-0 rounded-full border object-cover"
              />
            ) : null}
            <div className="min-w-0 flex-1">
              <SheetTitle className="break-words">{detail.nickname || "达人详情"}</SheetTitle>
              <SheetDescription className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <span>
                  {detail.platform_label || detail.platform}
                  {` · ${enrichmentLabel}`}
                </span>
                {canCollect && detail.round_name ? (
                  <span className="rounded bg-muted px-1.5 py-0.5 text-[11px] text-foreground">
                    当前轮次：{detail.round_name}
                  </span>
                ) : null}
                {profileHref ? (
                  <a
                    href={profileHref}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 text-foreground underline underline-offset-4"
                  >
                    打开主页
                    <ExternalLink className="size-3" />
                  </a>
                ) : null}
              </SheetDescription>
            </div>
          </div>
        </SheetHeader>
        <div className="min-h-0 flex-1 space-y-4 overflow-visible p-4 lg:overflow-y-auto">
      <div className="grid grid-cols-2 gap-px border bg-border sm:grid-cols-4">
        {metrics.map(([label, value]) => (
          <div key={label} className="space-y-1 bg-background p-3">
            <p className="text-xs text-muted-foreground">{label}</p>
            <p className="font-semibold tabular-nums">{value}</p>
          </div>
        ))}
      </div>

      {conflict ? (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
          <span>服务器上的审核字段已更新，请选择保留本地修改或采用服务器版本。</span>
          <div className="flex gap-2">
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => {
                setConflict(false);
              }}
            >
              保留本地修改
            </Button>
            <Button
              type="button"
              size="sm"
              variant="secondary"
              onClick={() => {
                setStatus(base.status);
                setDirection(base.match_direction);
                setTags(base.tags_manual);
                setRemark(base.remark);
                setConflict(false);
              }}
            >
              采用服务器版本
            </Button>
          </div>
        </div>
      ) : null}

      <div className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-3 border bg-muted/20 px-3 py-2.5">
          <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1">
            <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
              跟进人
              <Tooltip>
                <TooltipTrigger asChild>
                  <button
                    type="button"
                    aria-label="查看跟进人说明"
                    className="inline-flex size-4 items-center justify-center rounded-full transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
                  >
                    <Info className="size-3" aria-hidden="true" />
                  </button>
                </TooltipTrigger>
                <TooltipContent side="bottom" className="max-w-xs">
                  跟进人仅表示当前跟进人，不限制编辑；未分配时首次保存标注或状态会自动归你跟进。
                </TooltipContent>
              </Tooltip>
            </span>
            {!canAssignOwner ? (
              <span className="text-sm font-medium">
                {detail.owner_username || (detail.owner_user_id ? "未知用户" : "未分配")}
                {detail.owner_user_id === user?.id ? "（我）" : ""}
              </span>
            ) : null}
            {detail.claimed_at ? (
              <span className="text-xs text-muted-foreground">{fmtDateTime(detail.claimed_at)} 起跟进</span>
            ) : null}
          </div>
          {canAssignOwner ? (
            <Select
              value={detail.owner_user_id == null ? "none" : String(detail.owner_user_id)}
              onValueChange={(value) => {
                const nextOwnerId = value === "none" ? null : Number(value);
                if (nextOwnerId === detail.owner_user_id) return;
                const nextOwner =
                  nextOwnerId === null
                    ? null
                    : ownerChoices.find((owner) => owner.id === nextOwnerId);
                setPendingOwner({
                  userId: nextOwnerId,
                  username: nextOwner?.username || "该成员",
                });
              }}
              disabled={assignOwnerMutation.isPending || ownersQuery.isLoading}
            >
              <SelectTrigger className="h-8 w-[190px]" aria-label="调整跟进人">
                <SelectValue placeholder="未分配" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="none">未分配</SelectItem>
                {ownerChoices.map((owner) => (
                  <SelectItem key={owner.id} value={String(owner.id)}>
                    {owner.username}
                    {owner.id === user?.id ? "（我）" : ""}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          ) : detail.owner_user_id == null ? (
            <Button size="sm" onClick={() => claimMutation.mutate("claim")} disabled={claimMutation.isPending}>
              <UserCheck />
              {claimMutation.isPending ? "设置中…" : "我来跟进"}
            </Button>
          ) : (
            <span className="text-xs text-muted-foreground">仅管理员可调整跟进人</span>
          )}
        </div>
        {claimMutation.isError ? (
          <p className="text-sm text-destructive">
            {claimMutation.error instanceof Error ? claimMutation.error.message : "跟进人设置失败"}
          </p>
        ) : null}
        {assignOwnerMutation.isError ? (
          <p className="text-sm text-destructive">
            {assignOwnerMutation.error instanceof Error ? assignOwnerMutation.error.message : "跟进人调整失败"}
          </p>
        ) : null}
      </div>

      {sourceKeywords.length > 0 ? (
        <div className="space-y-2">
          <p className="text-xs text-muted-foreground">本轮命中关键词（{sourceKeywords.length}）</p>
          <div className="flex flex-wrap gap-1.5">
            {sourceKeywords.map((keyword) => (
              <Badge key={keyword} variant="secondary" className="font-normal">
                {keyword}
              </Badge>
            ))}
          </div>
        </div>
      ) : null}

      {hasSampleData ? (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-y py-2 text-xs text-muted-foreground">
          <span className="font-medium text-foreground">本轮样本</span>
          {sampleStats.map(([label, value]) => (
            <span key={label}>{label} {fmtNumber(value)}</span>
          ))}
        </div>
      ) : null}

      {detail.top_title ? (
        <section className="space-y-2">
          <h3 className="text-sm font-semibold">代表作</h3>
          <div className="flex items-start justify-between gap-3">
            {safeHttpUrl(detail.top_url) ? (
              <a
                href={safeHttpUrl(detail.top_url)}
                target="_blank"
                rel="noreferrer"
                className="min-w-0 break-words text-sm underline underline-offset-4 hover:text-primary"
              >
                {detail.top_title}
                <ExternalLink className="ml-1 inline size-3 align-[-1px]" />
              </a>
            ) : (
              <p className="min-w-0 break-words text-sm">{detail.top_title}</p>
            )}
            {detail.top_liked != null && detail.top_liked > 0 ? (
              <span className="shrink-0 text-xs text-muted-foreground">{fmtNumber(detail.top_liked)} 赞</span>
            ) : null}
          </div>
        </section>
      ) : null}

      {detail.desc ? (
        <div className="space-y-1">
          <p className={cn("text-sm text-muted-foreground", !descExpanded && "line-clamp-3")}>
            {detail.desc}
          </p>
          {detail.desc.length > 120 ? (
            <button
              type="button"
              onClick={() => setDescExpanded((value) => !value)}
              className="text-xs text-muted-foreground underline underline-offset-4 hover:text-foreground"
            >
              {descExpanded ? "收起" : "展开"}
            </button>
          ) : null}
        </div>
      ) : null}


      <section className="space-y-3">
        <h3 className="text-sm font-semibold">基础资料</h3>
        {concreteMetadata.length > 0 ? (
          <dl className="grid gap-x-6 gap-y-3 sm:grid-cols-2">
            {concreteMetadata.map(([label, value]) => (
              <div key={label} className="min-w-0">
                <dt className="text-xs text-muted-foreground">{label}</dt>
                {label === "账号 ID" ? (
                  <dd className="flex min-w-0 items-center gap-1">
                    <span className="truncate text-sm" title={value}>{value}</span>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-xs"
                      aria-label="复制账号 ID"
                      onClick={() => void copyValue(value)}
                    >
                      <Copy className="size-3" />
                    </Button>
                  </dd>
                ) : (
                  <dd className="truncate text-sm" title={value}>{value}</dd>
                )}
              </div>
            ))}
          </dl>
        ) : (
          <p className="text-sm text-muted-foreground">暂无更多资料</p>
        )}
      </section>

      <details className="group border-t pt-4">
        <summary className="cursor-pointer text-sm font-semibold">
          样本笔记（{notes.length}）
        </summary>
        {notes.length === 0 ? (
          <p className="mt-3 text-sm text-muted-foreground">没有样本笔记。</p>
        ) : (
          <div className="mt-3 divide-y border-y">
            {notes.map((note) => {
              const title = shorten(note.title, 72) || "无标题";
              return (
                <div key={note.note_id} className="space-y-1 py-3">
                  {safeHttpUrl(note.url) ? (
                    <a
                      href={safeHttpUrl(note.url)}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-start gap-1 text-sm font-medium underline-offset-4 hover:underline"
                    >
                      {title}
                      <ExternalLink className="mt-0.5 size-3 shrink-0" />
                    </a>
                  ) : (
                    <p className="text-sm font-medium">{title}</p>
                  )}
                  <p className="text-xs text-muted-foreground">
                    {note.type || "笔记"} · {fmtDate(note.published_at)} · 赞 {fmtNumber(note.liked)} · 藏 {fmtNumber(note.collected)} · 评 {fmtNumber(note.comments)} · 转 {fmtNumber(note.shares)}
                  </p>
                  {note.keywords.length > 0 ? (
                    <p className="text-xs text-muted-foreground">{note.keywords.join(" / ")}</p>
                  ) : null}
                </div>
              );
            })}
          </div>
        )}
      </details>
        </div>
      </section>
      <aside className="order-2 flex min-h-0 flex-col gap-3 lg:order-1 lg:w-[360px] lg:shrink-0 lg:overflow-y-auto">
        {canSendEmail ? (
          <section className="space-y-3 rounded-lg border bg-popover p-4 shadow-sm">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-semibold">联系邮箱</h3>
              <span className="text-xs text-muted-foreground">用于自动发件</span>
            </div>
            {emailsQuery.isLoading ? (
              <Skeleton className="h-10 w-full" />
            ) : emailsQuery.error ? (
              <p className="text-sm text-destructive">
                {emailsQuery.error instanceof Error
                  ? emailsQuery.error.message
                  : "加载邮箱失败"}
              </p>
            ) : (emailsQuery.data?.items.length ?? 0) === 0 ? (
              <p className="text-sm text-muted-foreground">暂无邮箱。</p>
            ) : (
              <ul className="space-y-1.5">
                {(emailsQuery.data?.items ?? []).map((email: CreatorEmail) => (
                  <li
                    key={email.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded border bg-background px-2 py-1.5 text-xs"
                  >
                    <span className="flex items-center gap-2">
                      <span className="font-medium">{email.email}</span>
                      {email.is_primary ? (
                        <Badge variant="outline" className="font-normal">主邮箱</Badge>
                      ) : (
                        <Button
                          size="xs"
                          variant="ghost"
                          onClick={() => primaryEmailMutation.mutate(email.id)}
                          disabled={primaryEmailMutation.isPending}
                        >
                          设为主邮箱
                        </Button>
                      )}
                    </span>
                    <Button
                      size="icon-sm"
                      variant="ghost"
                      aria-label="删除邮箱"
                      onClick={() => {
                        if (window.confirm(`删除邮箱 ${email.email}？已发记录会保留。`)) {
                          deleteEmailMutation.mutate(email.id);
                        }
                      }}
                      disabled={deleteEmailMutation.isPending}
                    >
                      <Trash2 />
                    </Button>
                  </li>
                ))}
              </ul>
            )}
            <div className="flex items-start gap-2">
              <Input
                type="email"
                value={newEmail}
                onChange={(event) => setNewEmail(event.target.value)}
                placeholder="添加达人邮箱"
                className="h-8 text-xs"
                aria-label="添加达人邮箱"
              />
              <Button
                size="sm"
                variant="outline"
                onClick={() => addEmailMutation.mutate()}
                disabled={addEmailMutation.isPending || !newEmail.trim()}
              >
                {addEmailMutation.isPending ? (
                  <LoaderCircle className="animate-spin" />
                ) : (
                  <Plus />
                )}
                添加
              </Button>
            </div>
          </section>
        ) : null}

        <section className="space-y-3 rounded-lg border bg-popover p-4 shadow-sm">
          <div className="flex flex-wrap items-center gap-1">
            <h3 className="text-sm font-semibold">人工标注</h3>
            <Tooltip>
              <TooltipTrigger asChild>
                <button
                  type="button"
                  aria-label="查看人工标注说明"
                  className="inline-flex size-4 items-center justify-center rounded-full text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
                >
                  <Info className="size-3" aria-hidden="true" />
                </button>
              </TooltipTrigger>
              <TooltipContent side="bottom" className="max-w-xs">
                采用状态按轮次记录；采用后自动进入合作跟进（未联系）。合作状态跨轮次，不随轮次重置；跟进人只表示责任归属。
              </TooltipContent>
            </Tooltip>
            <span className="text-[11px] text-muted-foreground">修改后自动保存</span>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-2">
              <Label htmlFor="creator-status">采用状态</Label>
              <Select
                value={status}
                onValueChange={(value) => {
                  setStatus(value);
                  if (mutation.isError) mutation.reset();
                }}
                disabled={mutation.isPending}
              >
                <SelectTrigger id="creator-status" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {statuses.map((item) => (
                    <SelectItem key={item.code} value={item.code}>{item.label}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-2">
              <Label htmlFor="creator-direction">匹配方向</Label>
              <Input
                id="creator-direction"
                value={direction}
                disabled={mutation.isPending}
                onChange={(event) => {
                  setDirection(event.target.value);
                  if (mutation.isError) mutation.reset();
                }}
                autoComplete="off"
              />
            </div>
            <div className="space-y-2 sm:col-span-2">
              <Label htmlFor="creator-tags">人工标签</Label>
              <Input
                id="creator-tags"
                value={tags}
                disabled={mutation.isPending}
                onChange={(event) => {
                  setTags(event.target.value);
                  if (mutation.isError) mutation.reset();
                }}
                placeholder="多个标签用逗号分隔"
                autoComplete="off"
              />
            </div>
            <div className="space-y-2 sm:col-span-2">
              <Label htmlFor="creator-remark">备注</Label>
              <Textarea
                id="creator-remark"
                value={remark}
                disabled={mutation.isPending}
                onChange={(event) => {
                  setRemark(event.target.value);
                  if (mutation.isError) mutation.reset();
                }}
                rows={3}
              />
            </div>
          </div>
          {mutation.isPending || mutation.isError ? (
            <p
              className={cn(
                "border-t pt-3 text-xs",
                mutation.isError ? "text-destructive" : "text-muted-foreground",
              )}
            >
              {mutation.isError
                ? mutation.error instanceof Error
                  ? mutation.error.message
                  : "自动保存失败"
                : "保存中…"}
            </p>
          ) : null}
        </section>

        <section className="rounded-lg border bg-popover p-4 shadow-sm">
          <CooperationRecords
            platform={detail.platform}
            userId={detail.user_id}
            creatorStatus={detail.status}
            statuses={cooperationStatuses}
            cases={detail.cooperation_cases ?? []}
            summary={
              detail.cooperation_summary ?? {
                cooperation_status: detail.cooperation_status || "",
                cooperation_updated_at: detail.cooperation_updated_at || "",
                cooperation_count: detail.cooperation_count || 0,
                cooperation_last_completed_at: detail.cooperation_last_completed_at || "",
                cooperation_case_id: detail.cooperation_case_id,
              }
            }
            onDirtyChange={onCooperationDirtyChange}
            onChanged={async () => {
              await queryClient.invalidateQueries({
                queryKey: ["creator", roundId, detail.platform, detail.user_id],
              });
              await queryClient.invalidateQueries({ queryKey: ["creators"] });
              await queryClient.invalidateQueries({ queryKey: ["facets"] });
              await queryClient.invalidateQueries({ queryKey: ["dashboard"] });
            }}
            className="border-0 py-0"
          />
        </section>
      </aside>
    </div>
    <AlertDialog open={pendingOwner !== null} onOpenChange={(open) => !open && setPendingOwner(null)}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>调整跟进人？</AlertDialogTitle>
          <AlertDialogDescription>
            {pendingOwner?.userId == null
              ? `将结束 ${detail.owner_username || "当前跟进人"} 对这位达人的跟进${canCollect ? "，所有轮次生效" : ""}；不限制编辑。`
              : `将这位达人的跟进人从 ${detail.owner_username || "未分配"} 转交给 ${pendingOwner?.username}${canCollect ? "，所有轮次生效" : ""}；不限制编辑。`}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>取消</AlertDialogCancel>
          <AlertDialogAction
            onClick={(event) => {
              event.preventDefault();
              if (!pendingOwner) return;
              assignOwnerMutation.mutate(pendingOwner.userId);
              setPendingOwner(null);
            }}
          >
            确认调整
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
    </>
  );
}
