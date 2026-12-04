import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { vi } from "vitest";
import { TaskDetailPage } from "./task-detail";
import { api } from "@/shared/api";
import { TooltipProvider } from "@/components/ui/tooltip";

vi.mock("@/shared/api", () => ({
  api: {
    getRound: vi.fn(),
    getJob: vi.fn(),
    getCalls: vi.fn(),
    getLog: vi.fn(),
    getRoundJobs: vi.fn(),
  },
  downloadFile: vi.fn(),
}));

vi.mock("@/shared/auth-context", () => {
  const user = { id: 1, role: "admin", can_collect: true };
  return { useAuth: () => ({ user }) };
});

vi.mock("@/components/round-status-orb", () => ({
  RoundStatusOrb: () => null,
}));

vi.mock("@/shared/round-context", () => {
  const settings = { platforms: [] };
  const refreshRounds = vi.fn();
  return {
    useRound: () => ({
      settings,
      refreshRounds,
      meta: null,
      rounds: [],
      round: null,
      loading: false,
      error: null,
    }),
  };
});

const round = {
  id: 1,
  name: "测试轮次",
  category: null,
  status: "done",
  status_label: "已完成",
  pages: 2,
  max_creators: 50,
  platform: "xhs",
  platform_label: "小红书",
  provider: "dataflow",
  provider_label: "DataFlow",
  provider_fallback: true,
  collection_mode: "target_new",
  started_at: null,
  finished_at: null,
  cost_tokens: 0,
  error: null,
  created_at: "2026-01-01 00:00:00",
  archived: false,
  keywords: "美妆",
  keyword_details: [{ word: "美妆", category: null, pages: 2 }],
  summary: { creators: 0, leads: 0, notes: 0, note_hits: 0, cost: 0 },
} as const;

describe("TaskDetailPage diagnostics", () => {
  it("loads logs, jobs and calls only after diagnostics is opened", async () => {
    vi.mocked(api.getRound).mockResolvedValue(round);
    vi.mocked(api.getJob).mockResolvedValue(null);
    vi.mocked(api.getCalls).mockResolvedValue([]);
    vi.mocked(api.getLog).mockResolvedValue({ content: "", path: null });
    vi.mocked(api.getRoundJobs).mockResolvedValue({ items: [] });

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const router = createMemoryRouter(
      [{ path: "/tasks/:roundId", element: <TaskDetailPage /> }],
      { initialEntries: ["/tasks/1"] },
    );

    render(
      <QueryClientProvider client={queryClient}>
        <TooltipProvider>
          <RouterProvider router={router} />
        </TooltipProvider>
      </QueryClientProvider>,
    );

    expect(await screen.findByText("测试轮次")).toBeInTheDocument();
    await waitFor(() => expect(api.getRound).toHaveBeenCalledWith(1));
    expect(api.getCalls).not.toHaveBeenCalled();
    expect(api.getLog).not.toHaveBeenCalled();
    expect(api.getRoundJobs).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: /诊断/ }));

    await waitFor(() => {
      expect(api.getCalls).toHaveBeenCalledWith(1);
      expect(api.getLog).toHaveBeenCalledWith(1);
      expect(api.getRoundJobs).toHaveBeenCalledWith(1);
    });
  });
});
