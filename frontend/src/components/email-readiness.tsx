import { AlertTriangle, LoaderCircle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

interface EmailReadinessCardProps {
  isAdmin: boolean;
  publicUrl: string;
  publicUrlValid: boolean;
  workerError: boolean;
  workerStale: boolean;
  workerLastTickAt?: string | null;
  workerLastError?: string;
  hasAccounts: boolean;
  hasReadyAccount: boolean;
  hasTemplate: boolean;
  savingPublicUrl: boolean;
  formatTime: (value: string | null) => string;
  onPublicUrlChange: (value: string) => void;
  onSavePublicUrl: () => void;
  onOpenAccounts: () => void;
  onOpenTemplates: () => void;
}

export function EmailReadinessCard({
  isAdmin,
  publicUrl,
  publicUrlValid,
  workerError,
  workerStale,
  workerLastTickAt,
  workerLastError,
  hasAccounts,
  hasReadyAccount,
  hasTemplate,
  savingPublicUrl,
  formatTime,
  onPublicUrlChange,
  onSavePublicUrl,
  onOpenAccounts,
  onOpenTemplates,
}: EmailReadinessCardProps) {
  const showAccountIssue = !hasAccounts || !hasReadyAccount;
  const showTemplateIssue = !hasTemplate;
  const showWorkerIssue =
    publicUrlValid && (workerError || workerStale || Boolean(workerLastError));
  const visible = !publicUrlValid || showWorkerIssue || showAccountIssue || showTemplateIssue;
  if (!visible) return null;

  return (
    <div className="space-y-3 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-950">
      <div className="flex items-start gap-2">
        <AlertTriangle className="mt-0.5 size-4 shrink-0 text-amber-600" />
        <div>
          <div className="font-medium">发信准备</div>
          <p className="text-xs text-amber-800">
            账号测试和单封测试邮件可正常使用；以下项目完成前，自动群发会保持暂停。
          </p>
        </div>
      </div>

      {!publicUrlValid ? (
        <div className="space-y-2 rounded-md border border-amber-200 bg-white/70 p-3">
          <div className="text-xs font-medium">
            1. 配置对外访问地址（用于退订链接和签名 Logo）
          </div>
          {isAdmin ? (
            <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
              <div className="min-w-0 flex-1 space-y-1">
                <Label htmlFor="email-public-url" className="text-xs">
                  公网地址
                </Label>
                <Input
                  id="email-public-url"
                  value={publicUrl}
                  onChange={(event) => onPublicUrlChange(event.target.value)}
                  placeholder="https://codata.example.com"
                />
              </div>
              <Button
                size="sm"
                onClick={onSavePublicUrl}
                disabled={savingPublicUrl}
              >
                {savingPublicUrl ? <LoaderCircle className="animate-spin" /> : null}
                保存地址
              </Button>
            </div>
          ) : (
            <p className="text-xs text-amber-800">
              请联系管理员配置对外访问地址。
            </p>
          )}
          <p className="text-xs text-muted-foreground">
            需要 HTTPS 公网地址，不要包含路径或参数；保存后立即生效，无需重启。
          </p>
        </div>
      ) : null}

      {showWorkerIssue ? (
        <div className="flex items-start justify-between gap-3 rounded-md border border-amber-200 bg-white/70 p-3 text-xs">
          <div>
            <div className="font-medium">自动发件后台未就绪</div>
            <div className="text-muted-foreground">
              {workerError
                ? "无法读取自动发件后台状态，请稍后重试。"
                : workerStale
                  ? workerLastTickAt
                    ? `后台最近响应时间：${formatTime(workerLastTickAt)}`
                    : "后台尚未启动。"
                  : null}
            </div>
            {workerLastError ? (
              <div className="mt-1 text-amber-800">最近错误：{workerLastError}</div>
            ) : null}
          </div>
        </div>
      ) : null}

      {showAccountIssue ? (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-amber-200 bg-white/70 p-3 text-xs">
          <div>
            <div className="font-medium">2. 发件账号</div>
            <div className="text-muted-foreground">
              {hasAccounts
                ? "已有发件账号，但还没有通过 SMTP 连接测试。"
                : "还没有发件账号，添加并测试后即可用于群发。"}
            </div>
          </div>
          <Button size="sm" variant="outline" onClick={onOpenAccounts}>
            前往发件账号
          </Button>
        </div>
      ) : null}

      {showTemplateIssue ? (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-amber-200 bg-white/70 p-3 text-xs">
          <div>
            <div className="font-medium">3. 邮件模板</div>
            <div className="text-muted-foreground">
              还没有可用的邮件模板，群发前需要先创建主题和正文。
            </div>
          </div>
          <Button size="sm" variant="outline" onClick={onOpenTemplates}>
            前往邮件模板
          </Button>
        </div>
      ) : null}

    </div>
  );
}
