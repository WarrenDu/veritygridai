"""Inspect both demo registrations without dispatching any tool."""

from local_gateway import demo_agent, local_gateway


def main():
    with local_gateway(order_status_demo=True) as (api, admin, _), demo_agent(api, "permitted") as client:
        registry = client.organization_tools(admin_token=admin)
        print(f"Settings version {registry.version}, execution paused = {registry.execution_paused}")
        for tool in registry.tools:
            effect = tool.side_effect if tool.supported else "unsupported"
            print(f"{tool.name} v{tool.tool_version} ({effect}), active = {tool.active}")


if __name__ == "__main__":
    main()
