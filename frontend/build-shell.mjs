import { readFileSync, readdirSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { loadEnv } from "vite";

const env = {...loadEnv("production", process.cwd(), ""), ...process.env};
const site = new URL(env.SITE_URL || env.URL || "http://localhost:8000").origin;
const api = env.VITE_API_BASE ? new URL(env.VITE_API_BASE).origin : "";
const dist = "dist/";
const index = readFileSync(dist+"index.html","utf8").replace('content="/og.png"', 'content="'+site+'/og.png"');
writeFileSync(dist+"index.html",index);
writeFileSync(dist+"robots.txt","User-agent: *\nAllow: /\nDisallow: /api/\nSitemap: "+site+"/sitemap.xml\n");
writeFileSync(dist+"sitemap.xml",'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>'+site+'/</loc></url></urlset>');
const files = ["/","/index.html","/hero.svg","/logo.svg","/icon-192.png","/icon-512.png","/manifest.webmanifest",
  ...readdirSync(dist+"assets").map(name => "/assets/"+name)];
const hash = createHash("sha256");
for (const f of files.slice(1)) hash.update(readFileSync(dist+f.slice(1)));
const cache = "redzsave-"+hash.digest("hex").slice(0,16);
writeFileSync(dist+"sw.js",`const cache=${JSON.stringify(cache)}, files=${JSON.stringify(files)};
self.addEventListener("install", e=>e.waitUntil(caches.open(cache).then(c=>c.addAll(files)).then(()=>self.skipWaiting())));
self.addEventListener("activate", e=>e.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(k=>k.startsWith("redzsave-")&&k!==cache).map(k=>caches.delete(k)))).then(()=>self.clients.claim())));
self.addEventListener("fetch", e=>{
  const u=new URL(e.request.url);
  if(e.request.method!=="GET" || u.origin!==self.location.origin || !files.includes(u.pathname)) return;
  if(e.request.mode==="navigate") e.respondWith(fetch(e.request).catch(()=>caches.open(cache).then(c=>c.match("/index.html",{ignoreVary:true}))));
  else e.respondWith(caches.open(cache).then(c=>c.match(u.pathname,{ignoreVary:true})).then(r=>r||fetch(e.request)));
});`);
writeFileSync(dist+"_headers",`/*
  X-Content-Type-Options: nosniff
  Referrer-Policy: no-referrer
  X-Frame-Options: DENY
  Permissions-Policy: camera=(), microphone=(), geolocation=()
  Strict-Transport-Security: max-age=31536000
  Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self' ${api}; img-src 'self' blob: ${api}; font-src 'self'; worker-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'
/sw.js
  Cache-Control: no-cache
/index.html
  Cache-Control: no-cache
`);

