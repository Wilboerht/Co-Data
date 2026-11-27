import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Eye, LoaderCircle, Pencil } from "lucide-react";
import { toast } from "sonner";
import { api } from "@/shared/api";
import { fmtDateTime } from "@/shared/format";
import type { EmailTemplateInput } from "@/shared/types";
import { Section } from "@/components/page";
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
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";

const EMPTY_TEMPLATE: EmailTemplateInput = { subject: "", body: "" };

export function EmailTemplateDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["email-template"],
    queryFn: api.getEmailTemplate,
    enabled: open,
  });
  const [form, setForm] = useState<EmailTemplateInput>(EMPTY_TEMPLATE);
  const [preview, setPreview] = useState<{ subject: string; body: string } | null>(
    null,
  );

  useEffect(() => {
    if (!open || !query.data) return;
    setForm({ subject: query.data.subject, body: query.data.body });
    setPreview(null);
  }, [open, query.data, query.data?.updated_at]);

  const saveMutation = useMutation({
    mutationFn: () => api.updateEmailTemplate(form),
    onSuccess: async () => {
      toast.success("邮件模板已保存");
      await queryClient.invalidateQueries({ queryKey: ["email-template"] });
      onOpenChange(false);
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "保存模板失败"),
  });
  const previewMutation = useMutation({
    mutationFn: () => api.previewEmailTemplate(form),
    onSuccess: setPreview,
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "生成预览失败"),
  });

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="grid max-h-[88vh] grid-rows-[auto_minmax(0,1fr)_auto] gap-0 overflow-hidden p-0 sm:max-w-2xl">
        <DialogHeader className="space-y-1.5 border-b px-5 pt-5 pr-12 pb-3">
          <DialogTitle>全局邮件模板</DialogTitle>
          <DialogDescription>
            管理员维护；所有发件账号创建新发送时都会使用此模板。正文仍按纯文本编辑。
          </DialogDescription>
        </DialogHeader>

        <div className="min-h-0 overflow-y-auto px-5 py-4">
          <div className="space-y-4">
            <div className="space-y-2">
              <Label htmlFor="template-subject">主题</Label>
              <Input
                id="template-subject"
                value={form.subject}
                onChange={(event) =>
                  setForm((current) => ({ ...current, subject: event.target.value }))
                }
                placeholder="合作邀请｜{{nickname}}"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="template-body">正文（纯文本）</Label>
              <Textarea
                id="template-body"
                rows={10}
                value={form.body}
                onChange={(event) =>
                  setForm((current) => ({ ...current, body: event.target.value }))
                }
                placeholder="你好 {{nickname}}，我们关注到你在{{platform}}的内容……"
              />
              <p className="text-xs text-muted-foreground">
                支持 {"{{nickname}}"}、{"{{platform}}"}、{"{{user_id}}"}、{"{{fans}}"}、{"{{profile_url}}"}、{"{{account_name}}"}、{"{{sender_name}}"}、{"{{sender_email}}"}；用空行分段，未知变量会保存失败。
              </p>
            </div>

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
          </div>
        </div>

        <div className="flex flex-col-reverse gap-2 border-t bg-muted/40 px-5 py-3 sm:flex-row sm:items-center sm:justify-end">
          <p className="mr-auto hidden text-xs text-muted-foreground sm:block">
            模板保存后只影响新发送，已排队的邮件保持原内容。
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
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button
            type="button"
            onClick={() => saveMutation.mutate()}
            disabled={saveMutation.isPending || !form.subject.trim() || !form.body.trim()}
          >
            {saveMutation.isPending ? (
              <LoaderCircle className="animate-spin" />
            ) : null}
            保存
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

export function EmailTemplateSection() {
  const [open, setOpen] = useState(false);
  const query = useQuery({
    queryKey: ["email-template"],
    queryFn: api.getEmailTemplate,
  });

  return (
    <>
      <Section
        title="全局邮件模板"
        description="全公司共用一套主题和正文，所有发件账号新建发送时自动使用。"
        actions={
          <Button
            size="sm"
            variant="outline"
            onClick={() => setOpen(true)}
            disabled={!query.data}
          >
            <Pencil /> 编辑模板
          </Button>
        }
      >
        {query.isLoading ? (
          <Skeleton className="h-16 w-full" />
        ) : query.error ? (
          <p className="text-sm text-destructive">
            {query.error instanceof Error ? query.error.message : "加载模板失败"}
          </p>
        ) : query.data ? (
          <div className="min-w-0">
            <div className="font-medium">
              {query.data.subject || "未设置主题"}
            </div>
            <div className="mt-1 line-clamp-2 whitespace-pre-wrap text-sm text-muted-foreground">
              {query.data.body || "未设置正文"}
            </div>
            {query.data.updated_at ? (
              <div className="mt-2 text-xs text-muted-foreground">
                最近更新 {fmtDateTime(query.data.updated_at)}
              </div>
            ) : null}
          </div>
        ) : null}
      </Section>
      <EmailTemplateDialog open={open} onOpenChange={setOpen} />
    </>
  );
}
