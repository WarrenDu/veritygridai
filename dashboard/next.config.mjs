const gateway = (process.env.VERITYGRID_GATEWAY_URL ?? "http://127.0.0.1:8000").replace(/\/+$/, "");
const dashboardRoutes = [
  { source: "approvals/:path*" },
  { source: "agents/:path*" },
  { source: "refund-holds" },
  { source: "audit/:operation(records|verify)", destination: "audit/:operation" },
  { source: "evaluations/synthetic-refund" },
  {
    source: "organizations/:organization/:operation(controls|pause|resume|overview|budget|tools)",
    destination: "organizations/:organization/:operation",
  },
];

export default {
  output: "standalone",
  async headers() {
    return dashboardRoutes.map(({ source }) => ({
      source: `/api/${source}`, headers: [{ key: "Cache-Control", value: "no-store" }],
    }));
  },
  async rewrites() {
    return dashboardRoutes.map(({ source, destination = source }) => ({
      source: `/api/${source}`,
      destination: `${gateway}/api/v1/${destination}`,
    }));
  },
};
