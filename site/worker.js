// Cloudflare Worker for ai.finux.tech: serves the Frozen AI user guide
// straight from this repo's main branch, so pushing site/index.html updates the site.
const SRC = "https://raw.githubusercontent.com/FrosTether/frozen-ai/main/site/index.html";

export default {
  async fetch(request) {
    const url = new URL(request.url);
    if (url.pathname !== "/" && url.pathname !== "/index.html") {
      return Response.redirect(url.origin + "/", 302);
    }
    const r = await fetch(SRC, { cf: { cacheTtl: 300, cacheEverything: true } });
    if (!r.ok) return new Response("The Frozen AI guide is updating. Try again in a minute.", { status: 503 });
    return new Response(r.body, { headers: {
      "content-type": "text/html; charset=utf-8",
      "cache-control": "public, max-age=300",
      "x-content-type-options": "nosniff",
      "referrer-policy": "strict-origin-when-cross-origin",
    }});
  },
};
