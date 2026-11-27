import { timingSafeEqual, createHash } from "node:crypto";
import { getStore } from "@netlify/blobs";

const digest = (value) => createHash("sha256").update(value).digest();
const response = (code, data) => Response.json(data, { status: code, headers: { "Cache-Control": "no-store" } });

export default async function quota(request, context) {
  if (request.method !== "POST") return response(405, {});
  const secret = Netlify.env.get("QUOTA_SECRET");
  if (!secret || secret.length < 32 || context.deploy.context !== "production") return response(503, {});
  if (!timingSafeEqual(digest(request.headers.get("Authorization") || ""), digest("Bearer " + secret))) return response(403, {});
  const store = getStore({name: "redzsave-capacity", consistency: "strong"});
  const month = new Date().toISOString().slice(0, 7);
  const {blobs} = await store.list({prefix: month + "/"});
  const used = new Set(blobs.map(blob => blob.key));
  for (let index = 0; index < 120; index++) {
    const key = month + "/" + index;
    if (used.has(key)) continue;
    // Each immutable slot can grant capacity once, even across overlapping deploys.
    const result = await store.set(key, "reserved", {onlyIfNew: true});
    if (result.modified) return response(200, {month, bytes: 25000000});
  }
  return response(429, {});
}
