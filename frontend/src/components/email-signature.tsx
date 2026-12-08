import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Eye, LoaderCircle, Pencil, Trash2, Upload } from "lucide-react";
import { toast } from "sonner";
import { api } from "@/shared/api";
import type { EmailSignature, EmailSignatureInput } from "@/shared/types";
import { Section } from "@/components/page";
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
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";

const EMPTY_SIGNATURE: EmailSignatureInput = {
  enabled: false,
  brand_name: "",
  tagline: "",
  website: "",
  contact_email: "",
  contact_phone: "",
  contact_wechat: "",
  address: "",
  footer_text: "",
  accent_color: "#1c1917",
};

function toInput(signature: EmailSignature): EmailSignatureInput {
  return {
    enabled: signature.enabled,
    brand_name: signature.brand_name,
    tagline: signature.tagline,
    website: signature.website,
    contact_email: signature.contact_email,
    contact_phone: signature.contact_phone,
    contact_wechat: signature.contact_wechat,
    address: signature.address,
    footer_text: signature.footer_text,
    accent_color: signature.accent_color || "#1c1917",
  };
}

export function EmailSignatureSection({
  onDirtyChange,
}: {
  onDirtyChange?: (dirty: boolean) => void;
}) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [editorDirty, setEditorDirty] = useState(false);
  useEffect(() => {
    onDirtyChange?.(editorDirty);
    return () => {
      if (editorDirty) onDirtyChange?.(false);
    };
  }, [editorDirty, onDirtyChange]);
  const closeEditor = () => {
    if (editorDirty && !window.confirm("公司签名修改尚未保存，确定关闭？")) return;
    setEditorDirty(false);
    setOpen(false);
  };
  const query = useQuery({
    queryKey: ["email-signature"],
    queryFn: api.getEmailSignature,
  });
  const signature = query.data;

  const summary = query.isLoading ? (
    <Skeleton className="h-10 w-full" />
  ) : query.error ? (
    <p className="text-sm text-destructive">
      {query.error instanceof Error ? query.error.message : "加载公司签名失败"}
    </p>
  ) : signature ? (
    <div className="flex flex-wrap items-center gap-3">
      {signature.logo_url ? (
        <img
          src={signature.logo_url}
          alt={signature.brand_name || "公司 Logo"}
          className="h-9 w-auto max-w-24 rounded border bg-white object-contain p-1"
        />
      ) : (
        <div className="flex h-9 w-20 items-center justify-center rounded border text-xs text-muted-foreground">
          无 Logo
        </div>
      )}
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium">
            {signature.brand_name || signature.tagline || "未填写签名信息"}
          </span>
          <Badge
            variant="outline"
            className={
              signature.enabled
                ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                : "border-border bg-muted text-muted-foreground"
            }
          >
            {signature.enabled ? "已启用" : "未启用"}
          </Badge>
        </div>
        <div className="truncate text-xs text-muted-foreground">
          {[
            signature.tagline,
            signature.website,
            signature.contact_email,
            signature.contact_wechat
              ? `微信 ${signature.contact_wechat}`
              : "",
          ]
            .filter(Boolean)
            .join(" · ") || "上传 Logo 或填写品牌信息后可启用"}
        </div>
      </div>
    </div>
  ) : null;

  return (
    <>
      <Section
        title="公司邮件签名"
        description="自动附加在邮件正文之后、退订说明之前。"
        actions={
          <Button
            size="sm"
            variant="outline"
            onClick={() => setOpen(true)}
            disabled={!signature}
          >
            <Pencil /> 编辑签名
          </Button>
        }
      >
        {summary}
      </Section>

      <Dialog
        open={open}
        onOpenChange={(nextOpen) => {
          if (nextOpen) setOpen(true);
          else closeEditor();
        }}
      >
        <DialogContent className="grid max-h-[88vh] grid-rows-[auto_minmax(0,1fr)_auto] gap-0 overflow-hidden p-0 sm:max-w-3xl">
          <DialogHeader className="space-y-1.5 border-b px-5 pt-5 pr-12 pb-3">
            <DialogTitle>公司邮件签名</DialogTitle>
            <DialogDescription>
              管理员维护；保存后所有发件账号立即使用。Logo 建议使用透明背景 PNG。
            </DialogDescription>
          </DialogHeader>
          {signature && open ? (
            <SignatureEditor
              initial={signature}
              onClose={closeEditor}
              onDirtyChange={setEditorDirty}
              onChanged={() =>
                void queryClient.invalidateQueries({ queryKey: ["email-signature"] })
              }
            />
          ) : null}
        </DialogContent>
      </Dialog>
    </>
  );
}

function SignatureEditor({
  initial,
  onClose,
  onChanged,
  onDirtyChange,
}: {
  initial: EmailSignature;
  onClose: () => void;
  onChanged: () => void;
  onDirtyChange: (dirty: boolean) => void;
}) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState<EmailSignatureInput>(toInput(initial));
  const [savedForm, setSavedForm] = useState<EmailSignatureInput>(toInput(initial));
  const [logoUrl, setLogoUrl] = useState(initial.logo_url);
  const dirty = JSON.stringify(form) !== JSON.stringify(savedForm);
  const [previewHtml, setPreviewHtml] = useState("");
  const fileRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    onDirtyChange(dirty);
  }, [dirty, onDirtyChange]);

  const patch = (value: Partial<EmailSignatureInput>) =>
    setForm((current) => ({ ...current, ...value }));

  const saveMutation = useMutation({
    mutationFn: () => api.updateEmailSignature(form),
    onSuccess: async () => {
      setSavedForm(form);
      toast.success("公司签名已保存");
      await queryClient.invalidateQueries({ queryKey: ["email-signature"] });
      onChanged();
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "保存签名失败"),
  });
  const uploadMutation = useMutation({
    mutationFn: (file: File) => api.uploadEmailSignatureLogo(file),
    onSuccess: async (signature) => {
      setLogoUrl(signature.logo_url);
      toast.success("Logo 已上传");
      await queryClient.invalidateQueries({ queryKey: ["email-signature"] });
      onChanged();
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "上传 Logo 失败"),
  });
  const deleteLogoMutation = useMutation({
    mutationFn: api.deleteEmailSignatureLogo,
    onSuccess: async () => {
      setLogoUrl("");
      toast.success("Logo 已移除");
      await queryClient.invalidateQueries({ queryKey: ["email-signature"] });
      onChanged();
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "移除 Logo 失败"),
  });
  const previewMutation = useMutation({
    mutationFn: () => api.previewEmailSignature(form),
    onSuccess: (result) => setPreviewHtml(result.html),
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "生成预览失败"),
  });

  const chooseFile = (file: File | undefined) => {
    if (!file) return;
    if (file.size > 512_000) {
      toast.error("Logo 不能超过 512 KB");
      return;
    }
    uploadMutation.mutate(file);
  };

  return (
    <>
      <div className="min-h-0 overflow-y-auto px-5 py-4">
        <div className="space-y-4">
          <div className="flex items-center justify-between gap-3 rounded-lg border px-3 py-2">
            <div>
              <Label htmlFor="signature-enabled">启用公司签名</Label>
              <p className="text-xs text-muted-foreground">
                启用后，所有新邮件同时发送 HTML 和纯文本版本。
              </p>
            </div>
            <Switch
              id="signature-enabled"
              checked={form.enabled}
              onCheckedChange={(checked) => patch({ enabled: checked })}
            />
          </div>

          <div className="flex flex-wrap items-center gap-4 rounded-lg border p-3">
            {logoUrl ? (
              <img
                src={logoUrl}
                alt={form.brand_name || "公司 Logo"}
                className="h-14 max-w-40 rounded border bg-white object-contain p-1"
              />
            ) : (
              <div className="flex h-14 w-28 items-center justify-center rounded border text-xs text-muted-foreground">
                未上传 Logo
              </div>
            )}
            <input
              ref={fileRef}
              type="file"
              accept="image/png,image/jpeg,image/webp"
              className="sr-only"
              onChange={(event) => {
                chooseFile(event.target.files?.[0]);
                event.target.value = "";
              }}
            />
            <div className="flex gap-2">
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => fileRef.current?.click()}
                disabled={uploadMutation.isPending}
              >
                {uploadMutation.isPending ? (
                  <LoaderCircle className="animate-spin" />
                ) : (
                  <Upload />
                )}
                上传 Logo
              </Button>
              {logoUrl ? (
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  onClick={() => deleteLogoMutation.mutate()}
                  disabled={deleteLogoMutation.isPending}
                >
                  <Trash2 /> 移除
                </Button>
              ) : null}
            </div>
            <p className="text-xs text-muted-foreground">
              PNG / JPEG / WebP，最大 512 KB，不建议使用 SVG。
            </p>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-2">
              <Label htmlFor="signature-brand">品牌名</Label>
              <Input
                id="signature-brand"
                value={form.brand_name}
                onChange={(event) => patch({ brand_name: event.target.value })}
                placeholder="Moidas"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="signature-tagline">标语</Label>
              <Input
                id="signature-tagline"
                value={form.tagline}
                onChange={(event) => patch({ tagline: event.target.value })}
                placeholder="多平台信息数据处理工作台"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="signature-website">中国官网</Label>
              <Input
                id="signature-website"
                value={form.website}
                onChange={(event) => patch({ website: event.target.value })}
                placeholder="https://example.com"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="signature-email">联系邮箱</Label>
              <Input
                id="signature-email"
                type="email"
                value={form.contact_email}
                onChange={(event) => patch({ contact_email: event.target.value })}
                placeholder="hello@example.com"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="signature-phone">联系电话</Label>
              <Input
                id="signature-phone"
                value={form.contact_phone}
                onChange={(event) => patch({ contact_phone: event.target.value })}
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="signature-wechat">微信号</Label>
              <Input
                id="signature-wechat"
                value={form.contact_wechat}
                onChange={(event) => patch({ contact_wechat: event.target.value })}
                placeholder="例如：jessi3587"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="signature-accent">强调色</Label>
              <div className="flex gap-2">
                <input
                  type="color"
                  value={form.accent_color}
                  onChange={(event) => patch({ accent_color: event.target.value })}
                  className="h-9 w-12 cursor-pointer rounded-md border bg-background p-1"
                  aria-label="签名强调色"
                />
                <Input
                  id="signature-accent"
                  value={form.accent_color}
                  onChange={(event) => patch({ accent_color: event.target.value })}
                  placeholder="#1c1917"
                />
              </div>
            </div>
            <div className="space-y-2 sm:col-span-2">
              <Label htmlFor="signature-address">公司地址（可选）</Label>
              <Input
                id="signature-address"
                value={form.address}
                onChange={(event) => patch({ address: event.target.value })}
                placeholder="用于合规展示，可留空"
              />
            </div>
            <div className="space-y-2 sm:col-span-2">
              <Label htmlFor="signature-footer">底部说明（可选）</Label>
              <Textarea
                id="signature-footer"
                rows={2}
                value={form.footer_text}
                onChange={(event) => patch({ footer_text: event.target.value })}
                placeholder="版权、备案号或其他固定说明"
              />
            </div>
          </div>

          {previewHtml ? (
            <div className="space-y-2 border-t pt-4">
              <div className="text-sm font-medium">邮件预览</div>
              <iframe
                title="公司签名邮件预览"
                sandbox=""
                srcDoc={previewHtml}
                className="h-80 w-full rounded-lg border bg-white"
              />
            </div>
          ) : null}
        </div>
      </div>

      <div className="flex flex-col-reverse gap-2 border-t bg-muted/40 px-5 py-3 sm:flex-row sm:items-center sm:justify-end">
        <p className="mr-auto hidden text-xs text-muted-foreground sm:block">
          签名固定追加在正文之后，退订说明始终在最后。
        </p>
        <Button
          type="button"
          variant="outline"
          onClick={() => previewMutation.mutate()}
          disabled={previewMutation.isPending}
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
          disabled={saveMutation.isPending}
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
