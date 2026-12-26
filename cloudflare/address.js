// The same file is in cloudflare/ and extension/, so both agree on which addresses are the same article.

/** The address without what doesn't matter, as in edition.py. */
export function clean(address) {
  const url = new URL(address);
  url.hash = "";
  url.search = new URLSearchParams([...url.searchParams].filter(([k]) => !/^(utm_.*|fbclid|gclid)$/i.test(k)));
  return url.href;
}

/** A fingerprint of the address, for comparing without showing it. */
export async function mark(address) {
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(clean(address)));
  return [...new Uint8Array(bytes, 0, 12)].map((b) => b.toString(16).padStart(2, "0")).join("");
}
