import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { vi } from "vitest";
import { EmailPage } from "./email";
import { api } from "@/shared/api";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { EmailAccount, EmailOutboxItem, EmailSignature, EmailTemplateRecord } from "@/shared/types";

const account = {
  id: 1,
  scope: "personal",
  owner_user_id: 1,
  label: "微软邮箱",
  from_name: "运营",
  from_email: "ops@example.com",
  reply_to: "reply@example.com",
  host: "smtp.office365.com",
  port: 587,
  security: "starttls",
  username: "ops@example.com",
  auth_method: "microsoft_oauth",
  oauth_tenant_id: "00000000-0000-0000-0000-000000000001",
  oauth_client_id: "00000000-0000-0000-0000-000000000002",
  daily_limit: 0,
  min_interval_seconds: 60,
  template_subject: "",
  template_body: "",
  sender_title: "",
  sender_wechat: "",
  sender_contact_name: "",
  timezone: "Asia/Shanghai",
  window_start: "09:00",
  window_end: "18:00",
  weekdays: [1, 2, 3, 4, 5],
  jitter_seconds: 30,
  auto_mark_contacted: true,
  paused_campaigns: 0,
  recoverable_campaigns: 0,
  enabled: true,
  has_password: true,
  last_test_at: null,
  last_test_error: "",
  auth_failed_at: null,
  auth_error: "",
  can_manage: true,
  created_at: "2026-01-01",
  updated_at: "2026-01-01",
} satisfies EmailAccount;

const template = {
  id: 1,
  name: "默认模板",
  subject: "合作邀请",
  body: "你好 {{nickname}}",
  scope: "shared",
  owner_user_id: null,
  is_default: true,
  can_manage: true,
  updated_at: "2026-01-01",
} satisfies EmailTemplateRecord;

let outboxItems: EmailOutboxItem[] = [];
let currentUser = { id: 2, role: "member", can_collect: true, can_send_email: true };

const signature = {
  enabled: true,
  brand_name: "Moidas",
  tagline: "",
  website: "",
  contact_email: "",
  contact_phone: "",
  contact_wechat: "",
  address: "",
  footer_text: "",
  accent_color: "#1c1917",
  logo_url: "",
  logo_content_type: "",
  updated_at: "2026-01-01",
  can_manage: true,
} satisfies EmailSignature;

vi.mock("@/shared/api", () => ({
  api: {
    getEmailAccounts: vi.fn(),
    getSettings: vi.fn(),
    listEmailTemplates: vi.fn(),
    getEmailWorkerStatus: vi.fn(),
    getCreatorOwners: vi.fn(),
    getRounds: vi.fn(),
    getEmailOutbox: vi.fn(),
    getEmailSuppressions: vi.fn(),
    createEmailAccount: vi.fn(),
    updateEmailAccount: vi.fn(),
    testEmailAccount: vi.fn(),
    getEmailSignature: vi.fn(),
    updateEmailPublicUrl: vi.fn(),
    testSendEmailTemplate: vi.fn(),
  },
}));

vi.mock("@/shared/auth-context", () => ({
  useAuth: () => ({ user: currentUser }),
}));

function outboxItem(id: number, canManage: boolean): EmailOutboxItem {
  return {
    platform: "xhs",
    user_id: `u${id}`,
    nickname: `达人 ${id}`,
    avatar: "",
    fans: 100,
    profile_url: "",
    follow_up_user_id: null,
    owner_username: "",
    cooperation_status: "not_contacted",
    email: `creator${id}@example.com`,
    email_normalized: `creator${id}@example.com`,
    email_count: 1,
    recipient_id: id,
    campaign_id: id,
    recipient_status: "pending",
    status: "pending",
    error_code: "",
    error_message: "",
    attempts: 0,
    manual_retries: 0,
    next_attempt_at: null,
    campaign_status: "scheduled",
    campaign_created_by: canManage ? 2 : 1,
    can_manage: canManage,
    paused_reason: "",
    campaign_name: "外联",
    campaign_updated_at: "2026-01-01",
    last_sent_at: "",
    cooldown_until: "",
    cooldown_reason: "",
  };
}

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <TooltipProvider>
        <RouterProvider
          router={createMemoryRouter([{ path: "*", element: <EmailPage /> }])}
        />
      </TooltipProvider>
    </QueryClientProvider>,
  );
}

describe("EmailPage", () => {
  beforeEach(() => {
    currentUser = { id: 2, role: "member", can_collect: true, can_send_email: true };
    outboxItems = [];
    vi.mocked(api.getEmailAccounts).mockResolvedValue({ items: [account] });
    vi.mocked(api.getSettings).mockResolvedValue({ platforms: [] } as never);
    vi.mocked(api.listEmailTemplates).mockResolvedValue({ items: [template], default_id: 1 });
    vi.mocked(api.getEmailWorkerStatus).mockResolvedValue({ stale: false } as never);
    vi.mocked(api.getCreatorOwners).mockResolvedValue([]);
    vi.mocked(api.getRounds).mockResolvedValue([]);
    vi.mocked(api.getEmailSuppressions).mockResolvedValue({ items: [] });
    vi.mocked(api.getEmailOutbox).mockImplementation(async () => ({
      items: outboxItems,
      total: outboxItems.length,
      page: 1,
      page_size: 50,
      counts: { pending: outboxItems.length },
    }));
    vi.mocked(api.updateEmailAccount).mockResolvedValue(account);
    vi.mocked(api.createEmailAccount).mockResolvedValue(account);
    vi.mocked(api.testEmailAccount).mockResolvedValue({
      ok: true,
      sent_test: true,
    });
    vi.mocked(api.getEmailSignature).mockResolvedValue(signature);
    vi.mocked(api.updateEmailPublicUrl).mockResolvedValue({
      platforms: [],
      email_public_url: "https://mail.example.com",
      email_public_url_valid: true,
    } as never);
    vi.mocked(api.testSendEmailTemplate).mockResolvedValue({
      ok: true,
      sent_test: true,
      to: "friend@example.com",
      message_id: "<test@example.com>",
    });
  });

  it("sends a template test email to an editable recipient", async () => {
    vi.mocked(api.getEmailAccounts).mockResolvedValue({
      items: [{ ...account, last_test_at: "2026-01-01T00:00:00Z" }],
    });
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("tab", { name: "邮件模板" }));
    await user.click(await screen.findByRole("button", { name: "编辑模板" }));
    const recipient = await screen.findByLabelText("测试收件邮箱");
    expect(recipient).not.toHaveAttribute("readonly");
    await user.type(recipient, "friend@example.com");
    const sendButton = screen.getByRole("button", { name: "发送模板测试" });
    await vi.waitFor(() => expect(sendButton).toBeEnabled());
    await user.click(sendButton);
    await vi.waitFor(() => {
      expect(api.testSendEmailTemplate).toHaveBeenCalledWith({
        account_id: 1,
        to_email: "friend@example.com",
        subject: template.subject,
        body: template.body,
      });
    });
  });

  it("lets an admin configure the public URL from the readiness card", async () => {
    currentUser = { id: 1, role: "admin", can_collect: true, can_send_email: true };
    vi.mocked(api.getSettings).mockResolvedValue({
      platforms: [],
      email_public_url: "",
      email_public_url_valid: false,
    } as never);
    const user = userEvent.setup();
    renderPage();

    const input = await screen.findByLabelText("公网地址");
    expect(input).toHaveValue("");
    await user.type(input, "https://mail.example.com");
    await user.click(screen.getByRole("button", { name: "保存地址" }));
    await vi.waitFor(() => {
      expect(api.updateEmailPublicUrl).toHaveBeenCalledWith("https://mail.example.com");
    });
  });

  it("sends a test email directly from the account row", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("tab", { name: "发件账号" }));
    await user.click(await screen.findByRole("button", { name: "发送测试邮件" }));
    expect(await screen.findByLabelText("收件邮箱")).toHaveValue("ops@example.com");
    await user.click(screen.getByRole("button", { name: "确认发送" }));
    await vi.waitFor(() => {
      expect(api.testEmailAccount).toHaveBeenCalledWith(1, "ops@example.com");
    });
  });

  it("edits Reply-To and shows Microsoft OAuth settings", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("tab", { name: "发件账号" }));
    await user.click(await screen.findByRole("button", { name: "编辑发件设置" }));

    const replyTo = await screen.findByLabelText("回复邮箱（可选）");
    expect(replyTo).toHaveValue("reply@example.com");
    expect(await screen.findByLabelText("微软租户 ID")).toHaveValue(account.oauth_tenant_id);
    expect(await screen.findByLabelText("应用客户端 ID")).toHaveValue(account.oauth_client_id);

    await user.clear(replyTo);
    await user.type(replyTo, "new-reply@example.com");
    await user.click(screen.getByRole("button", { name: "保存" }));
    expect(api.updateEmailAccount).toHaveBeenCalledWith(
      1,
      expect.objectContaining({ reply_to: "new-reply@example.com" }),
    );
  }, 10000);

  it("saves a new Aliyun account with only email and client password", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("tab", { name: "发件账号" }));
    await user.click(await screen.findByRole("button", { name: "添加账号" }));

    expect(screen.queryByLabelText("SMTP 主机")).not.toBeInTheDocument();
    await user.type(screen.getByLabelText("发件邮箱"), "sender@example.com");
    await user.type(screen.getByLabelText("客户端专用密码 / 授权码"), "secret");
    await user.type(screen.getByLabelText("发件人显示名称（选填）"), "NIHPLOD Brand Media Department");
    await user.type(screen.getByLabelText("联系人姓名（正文/落款）"), "Jessi Zhang");
    await user.click(screen.getByRole("button", { name: "保存并测试" }));

    await vi.waitFor(() => {
      expect(api.createEmailAccount).toHaveBeenCalledWith(
        expect.objectContaining({
          from_email: "sender@example.com",
          from_name: "NIHPLOD Brand Media Department",
          sender_contact_name: "Jessi Zhang",
          host: "smtp.qiye.aliyun.com",
          port: 465,
          security: "ssl",
          username: "sender@example.com",
          auth_method: "password",
          password: "secret",
        }),
      );
      expect(api.testEmailAccount).toHaveBeenCalledWith(1, "");
    });
  }, 15000);

  it("asks before closing an account dialog with unsaved changes", async () => {
    const user = userEvent.setup();
    const confirm = vi.spyOn(window, "confirm")
      .mockReturnValueOnce(false)
      .mockReturnValueOnce(true);
    try {
      renderPage();
      await user.click(await screen.findByRole("tab", { name: "发件账号" }));
      await user.click(await screen.findByRole("button", { name: "编辑发件设置" }));
      const replyTo = await screen.findByLabelText("回复邮箱（可选）");
      await user.clear(replyTo);
      await user.type(replyTo, "changed@example.com");

      await user.click(screen.getByRole("button", { name: "取消" }));
      expect(confirm).toHaveBeenCalledWith("发件账号修改尚未保存，确定关闭？");
      expect(screen.getByLabelText("回复邮箱（可选）")).toBeInTheDocument();

      await user.click(screen.getByRole("button", { name: "取消" }));
      expect(screen.queryByLabelText("回复邮箱（可选）")).not.toBeInTheDocument();
    } finally {
      confirm.mockRestore();
    }
  });

  it("asks before closing an unsaved email template", async () => {
    const user = userEvent.setup();
    const confirm = vi.spyOn(window, "confirm")
      .mockReturnValueOnce(false)
      .mockReturnValueOnce(true);
    try {
      renderPage();
      await user.click(await screen.findByRole("tab", { name: "邮件模板" }));
      await user.click(await screen.findByRole("button", { name: "新建模板" }));
      await user.type(await screen.findByLabelText("主题"), "未保存主题");

      await user.click(screen.getByRole("button", { name: "取消" }));
      expect(screen.getByLabelText("主题")).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "取消" }));
      expect(screen.queryByLabelText("主题")).not.toBeInTheDocument();
      expect(confirm).toHaveBeenCalledTimes(2);
    } finally {
      confirm.mockRestore();
    }
  });

  it("asks before closing an unsaved company signature", async () => {
    currentUser = { id: 1, role: "admin", can_collect: true, can_send_email: true };
    const user = userEvent.setup();
    const confirm = vi.spyOn(window, "confirm")
      .mockReturnValueOnce(false)
      .mockReturnValueOnce(true);
    try {
      renderPage();
      await user.click(await screen.findByRole("tab", { name: "邮件模板" }));
      await user.click(await screen.findByRole("button", { name: "编辑签名" }));
      const brand = await screen.findByLabelText("品牌名");
      await user.clear(brand);
      await user.type(brand, "新品牌");

      await user.click(screen.getByRole("button", { name: "取消" }));
      expect(screen.getByLabelText("品牌名")).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "取消" }));
      expect(screen.queryByLabelText("品牌名")).not.toBeInTheDocument();
      expect(confirm).toHaveBeenCalledTimes(2);
    } finally {
      confirm.mockRestore();
    }
  });

  it("only shows outbox actions for records the member can manage", async () => {
    outboxItems = [outboxItem(1, true), outboxItem(2, false)];
    renderPage();
    expect(await screen.findByText("达人 1")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "取消" })).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "暂停" })).not.toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "选择 达人 1" })).toBeEnabled();
    expect(screen.getByRole("checkbox", { name: "选择 达人 2" })).toBeDisabled();
  });
});
