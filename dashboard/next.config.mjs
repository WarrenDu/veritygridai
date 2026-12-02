const gateway = (process.env.VERITYGRID_GATEWAY_URL ?? "http://127.0.0.1:8000").replace(/\/+$/, "");

export default {
  async headers() {
    return [{ source: "/api/approvals/:path*", headers: [{ key: "Cache-Control", value: "no-store" }] }];
  },
  async rewrites() {
    return [{ source: "/api/approvals/:path*", destination: `${gateway}/api/v1/approvals/:path*` }];
  },
};
