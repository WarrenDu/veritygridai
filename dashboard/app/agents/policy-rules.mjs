export function builderRules(text) {
  let rules;
  try {
    rules = JSON.parse(text);
  } catch {
    return null;
  }
  const toolList = list => Array.isArray(list) && list.every(tool => typeof tool === "string");
  if (!toolList(rules?.allow_tools) || !toolList(rules?.deny_tools)) return null;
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

export function permission(rules, tool) {
  if (rules.deny_tools.includes(tool)) return "deny";
  return rules.allow_tools.includes(tool) ? "allow" : "unset";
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
