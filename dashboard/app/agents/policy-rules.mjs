export function builderRules(text) {
  let rules;
  try {
    rules = JSON.parse(text);
  } catch {
    return null;
  }
  const toolList = list => Array.isArray(list) && list.every(tool => typeof tool === "string");
  if (!toolList(rules?.allow_tools) || !toolList(rules?.deny_tools)) return null;
  const validScope = scope => scope && typeof scope === "object" && !Array.isArray(scope) &&
    (scope.allow_orders == null || toolList(scope.allow_orders)) &&
    (scope.deny_orders === undefined || toolList(scope.deny_orders));
  const scopes = rules.tool_order_scopes;
  if (!validScope(rules) || (scopes !== undefined && (!scopes || typeof scopes !== "object" ||
      Array.isArray(scopes) || !Object.values(scopes).every(validScope)))) return null;
  for (const overrides of [rules.agent_allows, rules.agent_denies]) {
    if (overrides !== undefined && (!overrides || typeof overrides !== "object" ||
        Array.isArray(overrides) || !Object.values(overrides).every(toolList))) return null;
  }
  const effects = rules.effect_rules;
  if (effects !== undefined && (!effects || typeof effects !== "object" || Array.isArray(effects) ||
      Object.values(effects).some(value => !["BLOCK", "REQUIRE_APPROVAL"].includes(value)))) return null;
  for (const field of ["daily_limit", "monthly_limit", "approval_threshold"]) {
    if (rules[field] != null && !["number", "string"].includes(typeof rules[field])) return null;
  }
  return rules;
}

export function setOrderList(rules, tool, field, orders) {
  if (!tool) return { ...rules, [field]: orders };
  const { tool_order_scopes, ...rest } = rules;
  const scopes = { ...tool_order_scopes };
  const scope = { ...scopes[tool], [field]: orders };
  // Only an absent or null allow list is unrestricted. Preserve [] as deny-all.
  if (scope.allow_orders == null) delete scope.allow_orders;
  if (!scope.deny_orders?.length) delete scope.deny_orders;
  if (Object.keys(scope).length) scopes[tool] = scope;
  else delete scopes[tool];
  return Object.keys(scopes).length ? { ...rest, tool_order_scopes: scopes } : rest;
}

function agentTools(map, id) {
  return map && Object.hasOwn(map, id) ? map[id] : [];
}

export function permission(rules, tool, agentId) {
  const general = agentId === undefined;
  const denied = general ? rules.deny_tools : agentTools(rules.agent_denies, agentId);
  const allowed = general ? rules.allow_tools : agentTools(rules.agent_allows, agentId);
  if (denied.includes(tool)) return "deny";
  return allowed.includes(tool) ? "allow" : "unset";
}

export function combinedPermission(rules, tool, agentId) {
  const choices = [permission(rules, tool), permission(rules, tool, agentId)];
  if (choices.includes("deny")) return "deny";
  return choices.includes("allow") ? "allow" : "unset";
}

export function setAgentPermission(rules, agentId, tool, access) {
  const next = { ...rules };
  for (const [field, choice] of [["agent_allows", "allow"], ["agent_denies", "deny"]]) {
    const map = { ...rules[field] };
    const tools = agentTools(map, agentId).filter(name => name !== tool);
    if (access === choice) tools.push(tool);
    delete map[agentId];
    if (tools.length) next[field] = { ...map, [agentId]: tools };
    else if (Object.keys(map).length) next[field] = map;
    else delete next[field];
  }
  return next;
}

export function setPermission(rules, tool, access) {
  const allow_tools = rules.allow_tools.filter(name => name !== tool);
  const deny_tools = rules.deny_tools.filter(name => name !== tool);
  if (access === "allow") allow_tools.push(tool);
  if (access === "deny") deny_tools.push(tool);
  return { ...rules, allow_tools, deny_tools };
}

export function setRestriction(rules, effect, restriction) {
  const { effect_rules, ...rest } = rules;
  const updated = { ...effect_rules };
  if (restriction) updated[effect] = restriction;
  else delete updated[effect];
  return Object.keys(updated).length ? { ...rest, effect_rules: updated } : rest;
}
