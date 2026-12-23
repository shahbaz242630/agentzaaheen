// A key pasted into the chat by mistake (V1-REVIEW item 7): found here, before anything is sent or kept, so
// the chat can offer to save it in the vault instead. The server checks again and refuses such a question
// (`chat.key_in_question`) with these shapes and more.

export type KeyProvider = "anthropic" | "openai";

export interface FoundKey {
  key: string; // the key as pasted: held only in the page until it is saved or dismissed
  provider: KeyProvider | null; // whose it is, when the shape says so (null: another kind of secret)
}

const PROVIDER_KEY = /(?<![A-Za-z0-9])sk-(?:ant-|proj-|svcacct-|admin-)?[A-Za-z0-9_-]{12,}/;
const OTHER_SECRETS: readonly RegExp[] = [
  /\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})/,
  /\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{10,}/,
  /\b[sd]k_[A-Za-z0-9]{16,}/, // RevenueCat
  /\bwhsec_[A-Za-z0-9+/=]{10,}/,
  /\b(?:AKIA|ASIA)[A-Z0-9]{16}\b/,
  /\bxox[abposr]-[A-Za-z0-9-]{10,}/,
  /\beyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*/,
  /-----BEGIN [A-Z ]*PRIVATE KEY-----/,
];

// The first key or secret in `text`, or null when there is none.
export function findKey(text: string): FoundKey | null {
  const found = PROVIDER_KEY.exec(text);
  if (found !== null) {
    const key = found[0];
    return { key, provider: key.startsWith("sk-ant-") ? "anthropic" : "openai" };
  }
  for (const pattern of OTHER_SECRETS) {
    const other = pattern.exec(text);
    if (other !== null) return { key: other[0], provider: null };
  }
  return null;
}

export const PROVIDER_NAME: Record<KeyProvider, string> = { anthropic: "Claude", openai: "OpenAI" };
export const COMPANY_NAME: Record<KeyProvider, string> = { anthropic: "Anthropic", openai: "OpenAI" };
export const KEY_START: Record<KeyProvider, string> = { anthropic: "sk-ant-", openai: "sk-" };

// Whether `key` can be the provider's key (the server checks again).
export function keyFits(provider: KeyProvider, key: string): boolean {
  const start = KEY_START[provider];
  if (!key.startsWith(start) || key.length <= start.length || /\s/.test(key)) return false;
  return provider === "anthropic" || !key.startsWith("sk-ant-");
}
