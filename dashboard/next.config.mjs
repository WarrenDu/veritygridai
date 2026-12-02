const gateway = (process.env.VERITYGRID_GATEWAY_URL ?? "http://127.0.0.1:8000").replace(/\/+$/, "");
const dashboardRoutes = ["approvals", "agents"];

export default {
  async headers() {
    return dashboardRoutes.map((route) => ({
      source: `/api/${route}/:path*`, headers: [{ key: "Cache-Control", value: "no-store" }],
    }));
  },
  async rewrites() {
    return dashboardRoutes.map((route) => ({
      source: `/api/${route}/:path*`, destination: `${gateway}/api/v1/${route}/:path*`,
    }));
  },
};
