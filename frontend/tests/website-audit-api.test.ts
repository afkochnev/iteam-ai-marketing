import { beforeEach, describe, expect, it, vi } from "vitest";
import { websiteAuditApi } from "@/lib/website-audit";

const { request } = vi.hoisted(() => ({ request: vi.fn() }));
vi.mock("@/lib/api", () => ({ request }));

describe("Website audit GET adapter", () => {
  beforeEach(() => { vi.resetAllMocks(); request.mockResolvedValue({}); });
  it("encodes repeated literal phrases as GET query values and keeps an injection-looking phrase literal", async () => {
    const signal = new AbortController().signal;
    await websiteAuditApi.read("campaign", { topics: ["measured service", "SEO&url=https://unapproved.example"], max_observation_age_seconds: 3600 }, signal);
    const [path, init] = request.mock.calls[0];
    const url = new URL(path, "http://test");
    expect(url.searchParams.getAll("topic")).toEqual(["measured service", "SEO&url=https://unapproved.example"]);
    expect(url.searchParams.has("url")).toBe(false);
    expect(url.searchParams.get("max_observation_age_seconds")).toBe("3600");
    expect(init).toEqual({ signal });
    expect(init.method).toBeUndefined(); expect(init.body).toBeUndefined();
  });
  it("sends no implicit topic or age criterion on opening", async () => {
    await websiteAuditApi.read("campaign", { topics: [], max_observation_age_seconds: null });
    expect(request).toHaveBeenCalledWith("/campaigns/campaign/website-audit", { signal: undefined });
  });
});
