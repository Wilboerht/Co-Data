import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CircleHelp,
  Eye,
  LoaderCircle,
  Pencil,
  Plus,
  Send,
  Star,
  Trash2,
} from "lucide-react";
import { toast } from "sonner";
import { api } from "@/shared/api";
import { useAuth } from "@/shared/auth-context";
import { fmtDateTime } from "@/shared/format";
import type {
  EmailTemplateRecord,
  EmailTemplateRecordInput,
} from "@/shared/types";
import { EmptyState, ErrorState, Section } from "@/components/page";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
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
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";

const EMPTY_TEMPLATE: EmailTemplateRecordInput = {
  name: "",
  subject: "",
  body: "",
  scope: "personal",
  is_default: false,
};

export function EmailTemplatesPanel({
  onDirtyChange,
}: {
  onDirtyChange?: (dirty: boolean) => void;
}) {
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";
  const queryClient = useQueryClient();
  const [editorOpen, setEditorOpen] = useState(false);
  const [editorDirty, setEditorDirty] = useState(false);
  const [editing, setEditing] = useState<EmailTemplateRecord | null>(null);
  useEffect(() => {
    onDirtyChange?.(editorDirty);
    return () => {
      if (editorDirty) onDirtyChange?.(false);
    };
  }, [editorDirty, onDirtyChange]);

  const closeEditor = () => {
    if (editorDirty && !window.confirm("邮件模板修改尚未保存，确定关闭？")) return;
    setEditorDirty(false);
    setEditorOpen(false);
  };

  const query = useQuery({
    queryKey: ["email-templates"],
    queryFn: api.listEmailTemplates,
  });
  const deleteMutation = useMutation({
    mutationFn: api.deleteEmailTemplateRecord,
    onSuccess: async () => {
      toast.success("模板已删除");
      await queryClient.invalidateQueries({ queryKey: ["email-templates"] });
      await queryClient.invalidateQueries({ queryKey: ["email-template"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "删除模板失败"),
  });
  const defaultMutation = useMutation({
    mutationFn: api.setDefaultEmailTemplateRecord,
    onSuccess: async () => {
      toast.success("已设为默认模板");
      await queryClient.invalidateQueries({ queryKey: ["email-templates"] });
      await queryClient.invalidateQueries({ queryKey: ["email-template"] });
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "设置默认失败"),
  });

  const items = query.data?.items ?? [];
  const openCreate = () => {
    setEditing(null);
    setEditorDirty(false);
    setEditorOpen(true);
  };
  const openEdit = (item: EmailTemplateRecord) => {
    setEditing(item);
    setEditorDirty(false);
    setEditorOpen(true);
  };

  return (
    <>
      <Section
        title="邮件模板"
        description="共享模板由管理员维护，个人模板可自行创建。"
        actions={
          <Button size="sm" onClick={openCreate}>
            <Plus /> 新建模板
          </Button>
        }
        contentClassName="px-0"
      >
        {query.isLoading ? (
          <div className="space-y-2 p-4">
            {Array.from({ length: 4 }).map((_, index) => (
              <Skeleton key={index} className="h-10 w-full" />
            ))}
          </div>
        ) : query.error ? (
          <div className="p-4">
            <ErrorState
              message={
                query.error instanceof Error
                  ? query.error.message
                  : "加载模板失败"
              }
            />
          </div>
        ) : items.length === 0 ? (
          <div className="p-4">
            <EmptyState
              title="还没有邮件模板"
              description="先创建一个模板，发件时即可选择。"
              actions={
                <Button size="sm" onClick={openCreate}>
                  新建模板
                </Button>
              }
            />
          </div>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>名称</TableHead>
                <TableHead>范围</TableHead>
                <TableHead>默认</TableHead>
                <TableHead>最近更新</TableHead>
                <TableHead className="text-right">操作</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {items.map((item) => (
                <TableRow key={item.id}>
                  <TableCell>
                    <div className="font-medium">{item.name}</div>
                    <div className="truncate text-xs text-muted-foreground">
                      {item.subject}
                    </div>
                  </TableCell>
                  <TableCell>
                    <Badge variant="outline" className="font-normal">
                      {item.scope === "shared" ? "共享" : "个人"}
                    </Badge>
                  </TableCell>
                  <TableCell>
                    {item.is_default ? (
                      <Badge
                        variant="outline"
                        className="border-emerald-200 bg-emerald-50 font-normal text-emerald-700"
                      >
                        默认
                      </Badge>
                    ) : (
                      <span className="text-xs text-muted-foreground">—</span>
                    )}
                  </TableCell>
                  <TableCell className="text-xs text-muted-foreground">
                    {fmtDateTime(item.updated_at)}
                  </TableCell>
                  <TableCell className="text-right">
                    <div className="flex justify-end gap-1">
                      {item.can_manage && !item.is_default ? (
                        <Button
                          size="icon-sm"
                          variant="ghost"
                          aria-label="设为默认模板"
                          onClick={() => defaultMutation.mutate(item.id)}
                          disabled={defaultMutation.isPending}
                        >
                          <Star />
                        </Button>
                      ) : null}
                      {item.can_manage ? (
                        <Button
                          size="icon-sm"
                          variant="ghost"
                          aria-label="编辑模板"
                          onClick={() => openEdit(item)}
                        >
                          <Pencil />
                        </Button>
                      ) : null}
                      {item.can_manage && !item.is_default ? (
                        <Button
                          size="icon-sm"
                          variant="ghost"
                          aria-label="删除模板"
                          onClick={() => {
                            if (confirm(`删除模板「${item.name}」？`)) {
                              deleteMutation.mutate(item.id);
                            }
                          }}
                          disabled={deleteMutation.isPending}
                        >
                          <Trash2 />
                        </Button>
                      ) : null}
                    </div>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </Section>

      <Dialog
        open={editorOpen}
        onOpenChange={(open) => {
          if (open) setEditorOpen(true);
          else closeEditor();
        }}
      >
        <DialogContent className="grid max-h-[88vh] grid-rows-[auto_minmax(0,1fr)_auto] gap-0 overflow-hidden p-0 sm:max-w-2xl">
          <DialogHeader className="space-y-1.5 border-b px-5 pt-5 pr-12 pb-3">
            <DialogTitle>{editing ? "编辑邮件模板" : "新建邮件模板"}</DialogTitle>
            <DialogDescription>
              正文支持变量；公司签名与退订说明会自动追加。
            </DialogDescription>
          </DialogHeader>
          {editorOpen ? (
            <TemplateEditor
              initial={editing}
              isAdmin={isAdmin}
              onClose={closeEditor}
              onSaved={() => {
                setEditorDirty(false);
                setEditorOpen(false);
              }}
              onDirtyChange={setEditorDirty}
            />
          ) : null}
        </DialogContent>
      </Dialog>
    </>
  );
}

function TemplateEditor({
  initial,
  isAdmin,
  onClose,
  onSaved,
  onDirtyChange,
}: {
  initial: EmailTemplateRecord | null;
  isAdmin: boolean;
  onClose: () => void;
  onSaved: () => void;
  onDirtyChange: (dirty: boolean) => void;
}) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState<EmailTemplateRecordInput>(() =>
    initial
      ? {
          name: initial.name,
          subject: initial.subject,
          body: initial.body,
          scope: initial.scope,
          is_default: initial.is_default,
        }
      : {
          ...EMPTY_TEMPLATE,
          scope: isAdmin ? "shared" : "personal",
        },
  );
  const [preview, setPreview] = useState<{ subject: string; body: string } | null>(
    null,
  );
  const dirty =
    form.name !== (initial?.name ?? "") ||
    form.subject !== (initial?.subject ?? "") ||
    form.body !== (initial?.body ?? "") ||
    form.scope !== (initial?.scope ?? (isAdmin ? "shared" : "personal")) ||
    form.is_default !== (initial?.is_default ?? false);

  useEffect(() => {
    onDirtyChange(dirty);
  }, [dirty, onDirtyChange]);

  useEffect(() => {
    setPreview(null);
  }, [form.subject, form.body]);

  const saveMutation = useMutation({
    mutationFn: () =>
      initial
        ? api.updateEmailTemplateRecord(initial.id, {
            name: form.name,
            subject: form.subject,
            body: form.body,
          })
        : api.createEmailTemplateRecord(form),
    onSuccess: async () => {
      toast.success(initial ? "模板已保存" : "模板已创建");
      await queryClient.invalidateQueries({ queryKey: ["email-templates"] });
      await queryClient.invalidateQueries({ queryKey: ["email-template"] });
      onSaved();
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "保存模板失败"),
  });
  const previewMutation = useMutation({
    mutationFn: () =>
      api.previewEmailTemplate({ subject: form.subject, body: form.body }),
    onSuccess: setPreview,
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "生成预览失败"),
  });
  const accountsQuery = useQuery({
    queryKey: ["email-accounts"],
    queryFn: api.getEmailAccounts,
  });
  const enabledAccounts = (accountsQuery.data?.items ?? []).filter(
    (account) => account.enabled,
  );
  const [testAccountId, setTestAccountId] = useState("");
  const [testRecipient, setTestRecipient] = useState("");
  useEffect(() => {
    if (enabledAccounts.length === 0) {
      if (testAccountId) setTestAccountId("");
      return;
    }
    if (!enabledAccounts.some((account) => String(account.id) === testAccountId)) {
      setTestAccountId(String(enabledAccounts[0].id));
    }
  }, [enabledAccounts, testAccountId]);
  const testSendMutation = useMutation({
    mutationFn: () =>
      api.testSendEmailTemplate({
        account_id: Number(testAccountId),
        to_email: testRecipient.trim(),
        subject: form.subject,
        body: form.body,
      }),
    onSuccess: (result) => {
      toast.success(`测试邮件已发送至 ${result.to}`);
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "测试邮件发送失败"),
  });

  const patch = (value: Partial<EmailTemplateRecordInput>) =>
    setForm((current) => ({ ...current, ...value }));

  return (
    <>
      <div className="min-h-0 overflow-y-auto px-5 py-4">
        <div className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-2">
              <Label htmlFor="template-name">模板名称</Label>
              <Input
                id="template-name"
                value={form.name}
                onChange={(event) => patch({ name: event.target.value })}
                placeholder="例如：首轮外联"
              />
            </div>
            {isAdmin ? (
              <div className="space-y-2">
                <Label htmlFor="template-scope">模板范围</Label>
                <Select
                  value={form.scope}
                  onValueChange={(value) =>
                    patch({ scope: value as "shared" | "personal" })
                  }
                  disabled={Boolean(initial)}
                >
                  <SelectTrigger id="template-scope" className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="shared">共享（全公司可用）</SelectItem>
                    <SelectItem value="personal">个人</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            ) : null}
          </div>

          <div className="space-y-2">
            <Label htmlFor="template-subject">主题</Label>
            <Input
              id="template-subject"
              value={form.subject}
              onChange={(event) => patch({ subject: event.target.value })}
              placeholder="合作邀请｜{{nickname}}"
            />
          </div>
          <div className="space-y-2">
            <div className="flex items-center gap-1.5">
              <Label htmlFor="template-body">正文（纯文本）</Label>
              <Tooltip>
                <TooltipTrigger asChild>
                  <button
                    type="button"
                    className="inline-flex size-5 items-center justify-center rounded-full text-muted-foreground hover:bg-muted hover:text-foreground"
                    aria-label="查看模板变量说明"
                  >
                    <CircleHelp className="size-3.5" />
                  </button>
                </TooltipTrigger>
                <TooltipContent className="max-w-sm space-y-1 text-xs">
                  <div className="font-medium">可用变量</div>
                  <div>
                    {"{{nickname}}"}、{"{{platform}}"}、{"{{user_id}}"}、
                    {"{{fans}}"}、{"{{profile_url}}"}
                  </div>
                  <div>
                    {"{{sender_name}}"}（发件人显示名称）、{"{{sender_email}}"}、
                    {"{{sender_title}}"}（职位）、{"{{sender_wechat}}"}（微信）、
                    {"{{account_name}}"}（内部备注名，未填则同发件人名称）
                  </div>
                  <div>用空行分段。</div>
                </TooltipContent>
              </Tooltip>
            </div>
            <Textarea
              id="template-body"
              rows={10}
              value={form.body}
              onChange={(event) => patch({ body: event.target.value })}
              placeholder="Hi {{nickname}}，&#10;&#10;我是{{account_name}}的{{sender_title}} {{sender_name}}……"
            />
          </div>

          {!initial ? (
            <div className="flex items-center justify-between gap-3 rounded-lg border px-3 py-2">
              <div>
                <Label htmlFor="template-default">设为我的默认模板</Label>
                <p className="text-xs text-muted-foreground">
                  下次发件时默认选中；共享模板默认由管理员设置。
                </p>
              </div>
              <Switch
                id="template-default"
                checked={form.is_default}
                onCheckedChange={(checked) => patch({ is_default: checked })}
              />
            </div>
          ) : null}

          {preview ? (
            <div className="space-y-2 border-t pt-4">
              <div className="text-sm font-medium">预览</div>
              <div className="rounded-lg border bg-muted/30 p-3">
                <div className="text-sm font-medium">{preview.subject}</div>
                <div className="mt-2 whitespace-pre-wrap text-sm text-muted-foreground">
                  {preview.body}
                </div>
              </div>
            </div>
          ) : null}

          <div className="space-y-3 border-t pt-4">
            <div>
              <div className="text-sm font-medium">发送测试</div>
              <p className="text-xs text-muted-foreground">
                用示例变量渲染当前主题和正文，追加公司签名后真实发送；测试收件邮箱可自行填写。
              </p>
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-2">
                <Label htmlFor="template-test-account">发件账号</Label>
                <Select
                  value={testAccountId}
                  onValueChange={setTestAccountId}
                  disabled={enabledAccounts.length === 0}
                >
                  <SelectTrigger id="template-test-account" className="w-full">
                    <SelectValue placeholder="选择发件账号" />
                  </SelectTrigger>
                  <SelectContent>
                    {enabledAccounts.map((account) => (
                      <SelectItem key={account.id} value={String(account.id)}>
                        {account.label || account.from_name || account.from_email}
                        {account.scope === "shared" ? "（共享）" : ""}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                {accountsQuery.isLoading ? null : enabledAccounts.length === 0 ? (
                  <p className="text-xs text-muted-foreground">
                    请先在「发件账号」中添加并启用发件账号。
                  </p>
                ) : null}
              </div>
              <div className="space-y-2">
                <Label htmlFor="template-test-recipient">测试收件邮箱</Label>
                <Input
                  id="template-test-recipient"
                  type="email"
                  value={testRecipient}
                  onChange={(event) => setTestRecipient(event.target.value)}
                  placeholder="name@example.com"
                />
              </div>
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => testSendMutation.mutate()}
              disabled={
                testSendMutation.isPending ||
                !testAccountId ||
                !testRecipient.trim() ||
                !form.subject.trim() ||
                !form.body.trim()
              }
            >
              {testSendMutation.isPending ? (
                <LoaderCircle className="animate-spin" />
              ) : (
                <Send />
              )}
              发送模板测试
            </Button>
          </div>
        </div>
      </div>

      <div className="flex flex-col-reverse gap-2 border-t bg-muted/40 px-5 py-3 sm:flex-row sm:items-center sm:justify-end">
        <p className="mr-auto hidden text-xs text-muted-foreground sm:block">
          保存后仅影响新发送，已排队邮件保留原模板快照。
        </p>
        <Button
          type="button"
          variant="outline"
          onClick={() => previewMutation.mutate()}
          disabled={previewMutation.isPending || !form.subject || !form.body}
        >
          {previewMutation.isPending ? (
            <LoaderCircle className="animate-spin" />
          ) : (
            <Eye />
          )}
          预览
        </Button>
        <Button type="button" variant="outline" onClick={onClose}>
          取消
        </Button>
        <Button
          type="button"
          onClick={() => saveMutation.mutate()}
          disabled={saveMutation.isPending || !form.name.trim() || !form.subject.trim() || !form.body.trim()}
        >
          {saveMutation.isPending ? (
            <LoaderCircle className="animate-spin" />
          ) : null}
          保存
        </Button>
      </div>
    </>
  );
}
