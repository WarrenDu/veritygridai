export function connectionIssue(organization, token) {
  if (!organization) return { field: "organization", message: "Enter your organization ID." };
  if (/^(?:[a-f0-9]{64}|(?:sk|pk|rk)_(?:test|live)_.+|Bearer\s+.+)$/i.test(organization)) {
    return { field: "organization", message: "This looks like a credential. Enter the organization ID here." };
  }
  // Match OperatorIdentity before the ID can enter an API path or query string.
  if (!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,35}$/.test(organization)) {
    return { field: "organization", message: "Use 1 to 36 characters. Start with a letter or digit and use only letters, digits, dots, underscores or hyphens." };
  }
  if (!token) return { field: "token", message: "Paste your operator token." };
  if (/^(?:(?:sk|pk|rk)_(?:test|live)_|whsec_)/i.test(token)) {
    return { field: "token", message: "Use your VerityGrid token. Stripe keys cannot sign you in." };
  }
  if (/^(?:Bearer\s|PS\s|wsl(?:\.exe)?\s)|^["']|["']$/i.test(token)) {
    return { field: "token", message: "Paste only the token value, without commands, quotes or a Bearer prefix." };
  }
  return null;
}
