const gateway = (process.env.VERITYGRID_GATEWAY_URL ?? "http://127.0.0.1:8000").replace(/\/+$/, "");
const dashboardRoutes = [
  { source: "approvals/:path*" },
  { source: "agents/:path*" },
  {
    source: "organizations/:organization/:operation(controls|pause|resume)",
    destination: "organizations/:organization/:operation",
  },
];

export default {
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
