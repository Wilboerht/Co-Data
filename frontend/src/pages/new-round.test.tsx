import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { vi } from "vitest";
import { NewRoundPage } from "./new-round";
import { api } from "@/shared/api";

vi.mock("@/shared/api", () => ({
  api: {
    getKeywords: vi.fn(),
    createRound: vi.fn(),
  },
}));

vi.mock("@/shared/auth-context", () => ({
  useAuth: () => ({ user: { id: 1, role: "admin", can_collect: true } }),
}));

const providers = [
  {
    id: "everyinfra",
    label: "EveryInfra",
    ready: true,
    enabled: true,
    auto_eligible: true,
    search_page_size: 20,
    search_cost_tokens: 40,
    user_cost_tokens: 40,
  },
  {
    id: "dataflow",
    label: "DataFlow",
    ready: true,
    enabled: true,
    auto_eligible: true,
    search_page_size: 20,
    search_cost_tokens: 45,
    user_cost_tokens: 45,
  },
];

vi.mock("@/shared/round-context", () => ({
  useRound: () => ({
    roundId: null,
    rounds: [],
    settings: {
      token_cny: 0.001,
      platforms: [
        {
          code: "xhs",
          label: "小红书",
          default_provider: "everyinfra",
          providers,
        },
      ],
    },
    refreshRounds: vi.fn(),
    setRoundId: vi.fn(),
  }),
}));

describe("NewRoundPage", () => {
  it("uses the loaded default provider without marking a pristine form dirty", async () => {
    vi.mocked(api.getKeywords).mockResolvedValue([]);
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const router = createMemoryRouter(
      [
        { path: "/", element: <NewRoundPage /> },
        { path: "/next", element: <p>已离开</p> },
      ],
      { initialEntries: ["/"] },
    );
    render(
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>,
    );

    await waitFor(() =>
      expect(screen.getByLabelText("采集服务商")).toHaveTextContent("EveryInfra"),
    );
    await act(async () => {
      await router.navigate("/next");
    });

    expect(await screen.findByText("已离开")).toBeInTheDocument();
  });
});
