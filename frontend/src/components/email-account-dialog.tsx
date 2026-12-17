import { useEffect, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { ChevronDown, Eye, EyeOff, LoaderCircle, Send } from "lucide-react";
import { toast } from "sonner";
import { api } from "@/shared/api";
import type { EmailAccount, EmailAccountInput } from "@/shared/types";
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
import { Switch } from "@/components/ui/switch";
import { MultiSelect } from "@/components/multi-select";
import {
  DEFAULT_SMTP_PRESET,
  SMTP_PRESETS,
  WEEKDAYS,
  emptyAccountForm,
  smtpPresetForAccount,
  summarizeWeekdays,
  weekdayPreset,
} from "@/components/email-account-shared";

interface EmailAccountDialogProps {
  open: boolean;
  account: EmailAccount | null;
  isAdmin: boolean;
  plaintextSmtpAllowed: boolean;
  onOpenChange: (open: boolean) => void;
  onDirtyChange: (dirty: boolean) => void;
  onSaved: (account: EmailAccount) => Promise<void> | void;
}

export function EmailAccountDialog({
  open,
  account,
  isAdmin,
  plaintextSmtpAllowed,
  onOpenChange,
  onDirtyChange,
  onSaved,
}: EmailAccountDialogProps) {
  const [form, setForm] = useState<EmailAccountInput>(() =>
    emptyAccountForm(isAdmin ? "shared" : "personal"),
  );
  const [preset, setPreset] = useState<string>(DEFAULT_SMTP_PRESET.value);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [weekdayMode, setWeekdayMode] = useState("workdays");
  const [showPassword, setShowPassword] = useState(false);
  const [dirty, setDirty] = useState(false);

  useEffect(() => {
    if (!open) return;
    if (account) {
      setForm({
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
        sender_contact_name: account.sender_contact_name,
        timezone: account.timezone,
        window_start: account.window_start,
        window_end: account.window_end,
        weekdays: account.weekdays,
        auto_mark_contacted: account.auto_mark_contacted,
        enabled: account.enabled,
      });
      setPreset(smtpPresetForAccount(account));
      setAdvancedOpen(account.auth_method === "microsoft_oauth");
      setWeekdayMode(weekdayPreset(account.weekdays));
    } else {
      setForm(emptyAccountForm(isAdmin ? "shared" : "personal"));
      setPreset(DEFAULT_SMTP_PRESET.value);
      setAdvancedOpen(false);
      setWeekdayMode("workdays");
    }
    setShowPassword(false);
    setDirty(false);
    onDirtyChange(false);
  }, [open]);

  const markDirty = (patch: Partial<EmailAccountInput>) => {
    setDirty(true);
    onDirtyChange(true);
    setForm((current) => ({ ...current, ...patch }));
  };

  const handleFromEmailChange = (value: string) => {
    const syncUsername = !form.username || form.username === form.from_email;
    markDirty({
      from_email: value,
      ...(syncUsername ? { username: value.trim() } : {}),
    });
  };

  const updateSmtpConnection = (
    patch: Partial<Pick<EmailAccountInput, "host" | "port" | "security" | "auth_method">>,
  ) => {
    const next = {
      host: form.host,
      port: form.port,
      security: form.security ?? "starttls",
      auth_method: form.auth_method ?? "password",
      ...patch,
    };
    markDirty(patch);
    setPreset(smtpPresetForAccount(next));
  };

  const close = (force = false) => {
    if (
      !force &&
      dirty &&
      !mutation.isPending &&
      !window.confirm("发件账号修改尚未保存，确定关闭？")
    ) {
      return;
    }
    setDirty(false);
    onDirtyChange(false);
    onOpenChange(false);
  };

  const mutation = useMutation({
    mutationFn: (_testAfterSave: boolean) => {
      const payload: Partial<EmailAccountInput> = { ...form };
      if (account) {
        if (!payload.password) delete payload.password;
        const connectionKeys = [
          "from_email",
          "host",
          "port",
          "security",
          "username",
          "auth_method",
          "oauth_tenant_id",
          "oauth_client_id",
        ] as const;
        for (const key of connectionKeys) {
          if (
            String(payload[key] ?? "") ===
            String(account[key] ?? "")
          ) {
            delete payload[key];
          }
        }
        return api.updateEmailAccount(account.id, payload);
      }
      return api.createEmailAccount(payload as EmailAccountInput);
    },
    onSuccess: async (saved, testAfterSave) => {
      setDirty(false);
      onDirtyChange(false);
      if (!testAfterSave) {
        await onSaved(saved);
        toast.success(account ? "发件设置已保存" : "发件账号已创建");
        close(true);
        return;
      }
      try {
        await api.testEmailAccount(saved.id, "");
        await onSaved(saved);
        toast.success("账号已保存，SMTP 连接验证成功");
        close(true);
      } catch (error) {
        await onSaved(saved);
        toast.error(
          `账号已保存，但 SMTP 测试失败：${
            error instanceof Error ? error.message : "未知错误"
          }`,
        );
      }
    },
    onError: (error) =>
      toast.error(error instanceof Error ? error.message : "保存失败"),
  });

  const incomplete =
    !form.from_email ||
    !form.host ||
    !form.username ||
    !Number.isInteger(form.port) ||
    form.port < 1 ||
    form.port > 65535 ||
    (!account && !form.password) ||
    (form.auth_method === "microsoft_oauth" &&
      (!form.oauth_tenant_id || !form.oauth_client_id)) ||
    !(form.weekdays ?? []).length;

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (next) onOpenChange(true);
        else close();
      }}
    >
      <DialogContent className="grid max-h-[85vh] grid-rows-[auto_minmax(0,1fr)_auto] gap-0 overflow-hidden p-0 sm:max-w-3xl">
        <DialogHeader className="space-y-1.5 border-b px-5 pt-5 pr-12 pb-3">
          <DialogTitle>{account ? "发件设置" : "添加发件账号"}</DialogTitle>
          <DialogDescription>
            填写邮箱地址和客户端专用密码/授权码即可，默认使用阿里企业邮箱。
          </DialogDescription>
        </DialogHeader>

        <div className="min-h-0 overflow-y-auto px-5 py-4">
          <div className="space-y-4">
            <section className="space-y-3">
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="space-y-2">
                  <Label htmlFor="account-from-email">发件邮箱</Label>
                  <Input
                    id="account-from-email"
                    type="email"
                    value={form.from_email}
                    onChange={(event) => handleFromEmailChange(event.target.value)}
                    placeholder="name@your-company.com"
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="account-password">
                    {account
                      ? "新客户端专用密码/授权码（留空不修改）"
                      : "客户端专用密码 / 授权码"}
                  </Label>
                  <div className="relative">
                    <Input
                      id="account-password"
                      type={showPassword ? "text" : "password"}
                      value={form.password ?? ""}
                      onChange={(event) => markDirty({ password: event.target.value })}
                      autoComplete="new-password"
                      className="pr-9"
                    />
                    <button
                      type="button"
                      className="absolute top-1/2 right-1 inline-flex size-7 -translate-y-1/2 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground"
                      aria-label={showPassword ? "隐藏密码" : "显示密码"}
                      onClick={() => setShowPassword((value) => !value)}
                    >
                      {showPassword ? (
                        <EyeOff className="size-4" />
                      ) : (
                        <Eye className="size-4" />
                      )}
                    </button>
                  </div>
                </div>
                <div className="space-y-2">
                  <Label htmlFor="account-from-name">发件人显示名称（选填）</Label>
                  <Input
                    id="account-from-name"
                    value={form.from_name ?? ""}
                    onChange={(event) => markDirty({ from_name: event.target.value })}
                    placeholder="例如：NIHPLOD Brand Media Department"
                  />
                  <p className="text-xs text-muted-foreground">
                    邮件头部显示的发件人，对应 {"{{from_name}}"}。
                  </p>
                </div>
                <div className="space-y-2">
                  <Label htmlFor="account-contact-name">联系人姓名（正文/落款）</Label>
                  <Input
                    id="account-contact-name"
                    value={form.sender_contact_name ?? ""}
                    onChange={(event) =>
                      markDirty({ sender_contact_name: event.target.value })
                    }
                    placeholder="例如：Jessi Zhang"
                  />
                  <p className="text-xs text-muted-foreground">
                    用于 {"{{contact_name}}"} / {"{{sender_name}}"}，未填时回退发件人显示名称。
                  </p>
                </div>
              </div>
              <p className="text-xs text-muted-foreground">
                当前服务器：{form.host || "未设置"}:{form.port}（{form.security}）。其他服务商请在下方「更多设置」切换。
              </p>
            </section>

            <section className="space-y-3 border-t pt-4">
              <div className="rounded-lg border">
                <button
                  type="button"
                  className="flex w-full items-center justify-between gap-3 px-3 py-2 text-left"
                  onClick={() => setAdvancedOpen((value) => !value)}
                  aria-expanded={advancedOpen}
                >
                  <div className="min-w-0">
                    <div className="text-sm font-medium">更多设置</div>
                    <div className="truncate text-xs text-muted-foreground">
                      SMTP 服务器、发件人信息与发送策略 · {summarizeWeekdays(form.weekdays ?? [])}{" "}
                      {form.window_start ?? "09:00"}–
                      {form.window_end ?? "18:00"} ·{" "}
                      {(form.daily_limit ?? 0) > 0
                        ? `每日 ${form.daily_limit} 封`
                        : "每日不限制"}
                    </div>
                  </div>
                  <ChevronDown
                    className={
                      advancedOpen
                        ? "size-4 shrink-0 rotate-180 transition-transform"
                        : "size-4 shrink-0 transition-transform"
                    }
                  />
                </button>

                {advancedOpen ? (
                  <div className="space-y-4 border-t px-3 py-4">
                    <div className="space-y-3">
                      <h4 className="text-sm font-medium">SMTP 服务器</h4>
                      <div className="grid gap-3 sm:grid-cols-2">
                        <div className="space-y-2">
                          <Label htmlFor="account-preset">服务商预设</Label>
                          <Select
                            value={preset}
                            onValueChange={(value) => {
                              const selected = SMTP_PRESETS.find((item) => item.value === value);
                              if (!selected) return;
                              setPreset(value);
                              updateSmtpConnection({
                                host: selected.host,
                                port: selected.port,
                                security: selected.security,
                                auth_method: selected.auth_method,
                              });
                              if (selected.auth_method !== "microsoft_oauth") {
                                markDirty({ oauth_tenant_id: "", oauth_client_id: "" });
                              }
                              markDirty({
                                username:
                                  selected.value === "custom"
                                    ? form.username
                                    : form.from_email,
                              });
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
                        {preset === "custom" ? (
                          <>
                            <div className="space-y-2">
                              <Label htmlFor="account-username">SMTP 用户名</Label>
                              <Input
                                id="account-username"
                                value={form.username}
                                onChange={(event) => markDirty({ username: event.target.value })}
                                placeholder="默认与发件邮箱相同"
                              />
                            </div>
                            <div className="space-y-2">
                              <Label htmlFor="account-host">SMTP 主机</Label>
                              <Input
                                id="account-host"
                                value={form.host}
                                onChange={(event) => updateSmtpConnection({ host: event.target.value })}
                              />
                            </div>
                            <div className="space-y-2">
                              <Label htmlFor="account-port">端口</Label>
                              <Input
                                id="account-port"
                                type="number"
                                value={form.port}
                                onChange={(event) =>
                                  updateSmtpConnection({ port: Number(event.target.value) || 0 })
                                }
                              />
                            </div>
                            <div className="space-y-2">
                              <Label htmlFor="account-security">加密方式</Label>
                              <Select
                                value={form.security}
                                onValueChange={(value) => updateSmtpConnection({ security: value })}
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
                            </div>
                          </>
                        ) : (
                          <div className="rounded-md border bg-muted/30 px-3 py-2 text-xs text-muted-foreground sm:col-span-2">
                            服务器：{form.host}:{form.port} · 加密：
                            {form.security === "ssl"
                              ? "SSL"
                              : form.security === "starttls"
                                ? "STARTTLS"
                                : "明文"}{" "}
                            · 登录账号：{form.username || form.from_email}
                          </div>
                        )}
                        {form.auth_method === "microsoft_oauth" ? (
                          <>
                            <div className="space-y-2">
                              <Label htmlFor="account-oauth-tenant">微软租户 ID</Label>
                              <Input
                                id="account-oauth-tenant"
                                value={form.oauth_tenant_id ?? ""}
                                onChange={(event) => markDirty({ oauth_tenant_id: event.target.value })}
                                placeholder="00000000-0000-0000-0000-000000000000"
                              />
                            </div>
                            <div className="space-y-2">
                              <Label htmlFor="account-oauth-client">应用客户端 ID</Label>
                              <Input
                                id="account-oauth-client"
                                value={form.oauth_client_id ?? ""}
                                onChange={(event) => markDirty({ oauth_client_id: event.target.value })}
                                placeholder="00000000-0000-0000-0000-000000000000"
                              />
                            </div>
                            <p className="text-xs text-muted-foreground sm:col-span-2">
                              仅支持 Microsoft 365 组织邮箱；应用需获得管理员同意的 SMTP.SendAsApp 权限，并开启目标邮箱 SMTP AUTH。上方密码栏填写应用客户端密钥。
                            </p>
                          </>
                        ) : null}
                      </div>
                      {preset === "custom" && !plaintextSmtpAllowed ? (
                        <p className="text-xs text-muted-foreground">
                          服务端未开启明文 SMTP，请使用 SSL 或 STARTTLS。
                        </p>
                      ) : null}
                    </div>

                    <div className="space-y-3 border-t pt-4">
                      <h4 className="text-sm font-medium">账号与模板变量</h4>
                      <div className="grid gap-3 sm:grid-cols-2">
                        {isAdmin && !account ? (
                          <div className="space-y-2">
                            <Label htmlFor="account-scope">账号范围</Label>
                            <Select
                              value={form.scope}
                              onValueChange={(value) => markDirty({ scope: value })}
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
                          <Label htmlFor="account-label">内部备注名（选填）</Label>
                          <Input
                            id="account-label"
                            value={form.label ?? ""}
                            onChange={(event) => markDirty({ label: event.target.value })}
                            placeholder="例如：品牌媒体部 / Jessi"
                          />
                          <p className="text-xs text-muted-foreground">
                            仅在后台列表显示，不会进入邮件内容。
                          </p>
                        </div>
                        <div className="space-y-2">
                          <Label htmlFor="account-reply-to">回复邮箱（可选）</Label>
                          <Input
                            id="account-reply-to"
                            type="email"
                            value={form.reply_to ?? ""}
                            onChange={(event) => markDirty({ reply_to: event.target.value })}
                            placeholder="reply@example.com"
                          />
                        </div>
                        <div className="space-y-2">
                          <Label htmlFor="account-title">职位（模板变量）</Label>
                          <Input
                            id="account-title"
                            value={form.sender_title ?? ""}
                            onChange={(event) => markDirty({ sender_title: event.target.value })}
                            placeholder="例如：品牌经理"
                          />
                        </div>
                        <div className="space-y-2">
                          <Label htmlFor="account-wechat">微信（模板变量）</Label>
                          <Input
                            id="account-wechat"
                            value={form.sender_wechat ?? ""}
                            onChange={(event) => markDirty({ sender_wechat: event.target.value })}
                            placeholder="例如：jessi3587"
                          />
                        </div>
                      </div>
                      <p className="text-xs text-muted-foreground">
                        职位和微信仅在模板使用 {"{{sender_title}}"}、{"{{sender_wechat}}"} 时生效，不会自动显示在公司签名中。
                      </p>
                    </div>

                    <div className="space-y-3 border-t pt-4">
                      <div>
                        <h4 className="text-sm font-medium">发送策略</h4>
                        <p className="text-xs text-muted-foreground">
                          发送时段按账号时区执行：{form.timezone}
                        </p>
                      </div>
                      <div className="grid gap-3 sm:grid-cols-2">
                        <div className="space-y-2">
                          <Label htmlFor="account-weekday-mode">发送日</Label>
                          <Select
                            value={weekdayMode}
                            onValueChange={(value) => {
                              setWeekdayMode(value);
                              const presets: Record<string, number[]> = {
                                workdays: [1, 2, 3, 4, 5],
                                everyday: [1, 2, 3, 4, 5, 6, 7],
                                mon_sat: [1, 2, 3, 4, 5, 6],
                                weekend: [6, 7],
                              };
                              if (value === "custom") return;
                              markDirty({ weekdays: presets[value] });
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
                              value={form.window_start ?? "09:00"}
                              onChange={(event) => markDirty({ window_start: event.target.value })}
                              className="min-w-0 flex-1"
                              aria-label="开始时段"
                            />
                            <span className="text-xs text-muted-foreground">至</span>
                            <Input
                              type="time"
                              value={form.window_end ?? "18:00"}
                              onChange={(event) => markDirty({ window_end: event.target.value })}
                              className="min-w-0 flex-1"
                              aria-label="结束时段"
                            />
                          </div>
                        </div>
                      </div>

                      {weekdayMode === "custom" ? (
                        <div className="space-y-2">
                          <Label>自定义发送日</Label>
                          <MultiSelect
                            label="自定义发送日"
                            options={WEEKDAYS.map((day) => ({
                              value: String(day.value),
                              label: `周${day.label}`,
                            }))}
                            value={(form.weekdays ?? []).map(String)}
                            onChange={(values) =>
                              markDirty({
                                weekdays: values.map(Number).sort((a, b) => a - b),
                              })
                            }
                            placeholder="选择发送日"
                            searchPlaceholder="搜索星期…"
                            emptyText="暂无"
                          />
                          {(form.weekdays ?? []).length === 0 ? (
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
                            value={form.daily_limit ?? 0}
                            onChange={(event) =>
                              markDirty({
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
                            value={form.min_interval_seconds ?? 60}
                            onChange={(event) =>
                              markDirty({
                                min_interval_seconds: Math.min(
                                  3600,
                                  Math.max(1, Number(event.target.value) || 1),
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
                          checked={form.auto_mark_contacted ?? true}
                          onCheckedChange={(checked) =>
                            markDirty({ auto_mark_contacted: checked })
                          }
                        />
                      </div>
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
          <Button variant="outline" onClick={() => close()}>
            取消
          </Button>
          {!account ? (
            <>
              <Button
                variant="outline"
                onClick={() => mutation.mutate(false)}
                disabled={mutation.isPending || incomplete}
              >
                仅保存
              </Button>
              <Button
                onClick={() => mutation.mutate(true)}
                disabled={mutation.isPending || incomplete}
              >
                {mutation.isPending ? <LoaderCircle className="animate-spin" /> : <Send />}
                保存并测试
              </Button>
            </>
          ) : (
            <Button
              onClick={() => mutation.mutate(false)}
              disabled={mutation.isPending || incomplete}
            >
              {mutation.isPending ? <LoaderCircle className="animate-spin" /> : null}
              保存
            </Button>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
