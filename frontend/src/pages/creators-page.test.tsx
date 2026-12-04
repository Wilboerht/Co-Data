import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, waitFor } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { vi } from "vitest";
import { CreatorsPage } from "./creators";
import { api } from "@/shared/api";

vi.mock("@/shared/api", () => ({
  api: {
    getCreators: vi.fn(),
    getFacets: vi.fn(),
    getCreatorOwners: vi.fn(),
  },
  downloadFile: vi.fn(),
}));

vi.mock("@/shared/auth-context", () => ({
  useAuth: () => ({ user: { id: 1, role: "admin", can_collect: true } }),
}));

vi.mock("@/shared/round-context", () => {
  const meta = {
    platforms: [
      { code: "xhs", label: "小红书" },
      { code: "douyin", label: "抖音" },
    ],
    statuses: [
      { code: "pending", label: "待审核" },
      { code: "adopted", label: "已采用" },
    ],
    cooperation_statuses: [],
  };
  const rounds: never[] = [];
  return {
    useRound: () => ({
      meta,
      rounds,
      round: null,
      refreshRounds: vi.fn(),
      loading: false,
      error: null,
    }),
  };
});

describe("CreatorsPage URL state", () => {
  it("restores platform and page state after history navigation", async () => {
    vi.mocked(api.getCreators).mockResolvedValue({
      items: [],
      total: 100,
      page: 1,
      page_size: 50,
    });
    vi.mocked(api.getFacets).mockResolvedValue({
      platforms: [
        { value: "xhs", count: 10 },
        { value: "douyin", count: 5 },
      ],
      statuses: [],
      cooperation_statuses: [],
      tiers: [],
      directions: [],
      sources: [],
      labels: [],
    });
    vi.mocked(api.getCreatorOwners).mockResolvedValue([]);

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const router = createMemoryRouter(
      [
        {
          path: "*",
          element: (
            <QueryClientProvider client={queryClient}>
              <CreatorsPage />
            </QueryClientProvider>
          ),
        },
      ],
      { initialEntries: ["/creators?platform=xhs&page=2"] },
    );
    render(<RouterProvider router={router} />);

    await waitFor(() => {
      expect(api.getCreators).toHaveBeenLastCalledWith(
        null,
        expect.objectContaining({ platform: "xhs", page: 2 }),
      );
    });

    await act(async () => {
      await router.navigate("/creators?platform=douyin&page=1");
    });
    await waitFor(() => {
      expect(api.getCreators).toHaveBeenLastCalledWith(
        null,
        expect.objectContaining({ platform: "douyin", page: 1 }),
      );
    });

    await act(async () => {
      await router.navigate(-1);
    });
    await waitFor(() => {
      expect(api.getCreators).toHaveBeenLastCalledWith(
        null,
        expect.objectContaining({ platform: "xhs", page: 2 }),
      );
    });
  });
});
