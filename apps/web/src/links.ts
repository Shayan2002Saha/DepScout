// Evidence links come from tool results and the model, so they're untrusted: only an absolute
// http(s) address becomes a link. Anything else (javascript:, data:, a relative path) is shown as
// plain text, never followed.
export function safeHttpUrl(value: string | null | undefined): string | null {
  if (!value) return null;
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
  } catch {
    return null;
  }
}
