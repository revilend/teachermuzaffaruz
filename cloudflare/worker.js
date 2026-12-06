/* ============================================================
   English Teacher — Cloudflare R2 fayl xizmati
   ------------------------------------------------------------
   Sayt barcha fayllarni shu worker orqali Cloudflare R2 ga yuklaydi.
   Ma'lumotlar (jadval ustunlari) Supabase'da, fayllarning o'zi R2 da.
   URL formati: PUBLIC_BASE_URL + "/" + key

   Endpointlar:
     GET  /                      — holat (health)
     GET  /health                — holat
     GET  /list?prefix=&limit=   — kalitlar ro'yxati (ixtiyoriy, tekshirish uchun)
     GET  /object?path=          — fayl metadatasi (mavjudligini tekshirish)
     POST /verify-turnstile      — Turnstile tekshiruvi (o'zgarmagan)
     POST /  (multipart yoki raw) — fayl yuklash
     PUT  /  (raw)               — fayl yuklash
     DELETE ?path=               — bitta faylni o'chirish
     DELETE ?prefix=             — papka/prefix bo'yicha barcha fayllarni o'chirish

   Env (Cloudflare dashboard → Worker → Settings → Variables):
     R2_BUCKET          — R2 bucket binding (majburiy)
     PUBLIC_BASE_URL    — public R2 domeni (ixtiyoriy; standart pastda)
     TURNSTILE_SECRET   — Turnstile maxfiy kaliti (ixtiyoriy)
     MAX_UPLOAD_MB      — maksimal fayl hajmi, MB (ixtiyoriy; standart 100)

   Eslatma: Cloudflare Worker so'rov tanasi limiti odatda 100 MB
   (ba'zi rejalarda 500 MB). Kattaroq film uchun limitni oshirish
   Cloudflare tomonida talab qilinadi; kod aniq xabar qaytaradi.
   ============================================================ */

const DEFAULT_PUBLIC_BASE = "https://pub-836df3817ab64cee9075b55d51fe6061.r2.dev";

const corsHeaders = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, HEAD, OPTIONS",
  "Access-Control-Allow-Headers":
    "Content-Type, Authorization, x-file-path, x-file-type, x-file-name, x-file-prefix",
  "Access-Control-Expose-Headers": "Content-Length, ETag",
  "Access-Control-Max-Age": "86400",
};

function jsonResp(obj, status) {
  return new Response(JSON.stringify(obj), {
    status: status ? status : 200,
    headers: Object.assign({}, corsHeaders, {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
    }),
  });
}

/* Yo'lni xavfsiz qiladi: bosh slash, bo'sh segment, "." va ".." olib tashlanadi. */
function cleanPath(p) {
  const raw = String(p == null ? "" : p).replace(/\\/g, "/").trim();
  return raw
    .split("/")
    .map((s) => s.trim())
    .filter((s) => s && s !== "." && s !== "..")
    .join("/");
}

function makeSafeName(name) {
  if (!name) return "file";
  return String(name)
    .replace(/[^a-zA-Z0-9._-]/g, "_")
    .replace(/_{2,}/g, "_")
    .slice(-180) || "file";
}

/* Brauzer ba'zi fayllarda Content-Type yubormaydi (bo'sh yoki octet-stream).
   Unda tur kengaytmadan aniqlanadi — aks holda rasm/video chatda ko'rinmaydi,
   fayl yuklab olinmaydi. */
const MIME_BY_EXT = {
  jpg: "image/jpeg", jpeg: "image/jpeg", png: "image/png", gif: "image/gif",
  webp: "image/webp", avif: "image/avif", svg: "image/svg+xml",
  heic: "image/heic", bmp: "image/bmp", ico: "image/x-icon",
  mp4: "video/mp4", m4v: "video/mp4", mov: "video/quicktime", webm: "video/webm",
  mkv: "video/x-matroska", ogv: "video/ogg",
  mp3: "audio/mpeg", m4a: "audio/mp4", wav: "audio/wav", ogg: "audio/ogg",
  oga: "audio/ogg", opus: "audio/opus", aac: "audio/aac", amr: "audio/amr",
  flac: "audio/flac", weba: "audio/webm",
  pdf: "application/pdf",
  doc: "application/msword",
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  xls: "application/vnd.ms-excel",
  xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  ppt: "application/vnd.ms-powerpoint",
  pptx: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  txt: "text/plain; charset=utf-8", csv: "text/csv; charset=utf-8",
  json: "application/json; charset=utf-8",
  zip: "application/zip", rar: "application/vnd.rar", "7z": "application/x-7z-compressed",
  apk: "application/vnd.android.package-archive", epubs: "application/epub+zip",
  epub: "application/epub+zip", srt: "text/plain; charset=utf-8",
};

function guessType(key, declared) {
  const t = String(declared || "").trim();
  const ext = /\.[a-z0-9]{1,10}$/i.exec(String(key || ""));
  const guessed = ext ? MIME_BY_EXT[ext[0].slice(1).toLowerCase()] || "" : "";
  if (!t || /^application\/octet-stream$/i.test(t) || t === "binary/octet-stream") {
    return guessed || t || "application/octet-stream";
  }
  return t;
}

function publicBase(env) {
  const base = String((env && env.PUBLIC_BASE_URL) || DEFAULT_PUBLIC_BASE);
  return base.replace(/\/+$/, "");
}

function publicUrl(env, key) {
  return publicBase(env) + "/" + key;
}

function maxBytes(env) {
  const mb = Number((env && env.MAX_UPLOAD_MB) || 0);
  const safe = mb > 0 && mb <= 500 ? mb : 100;
  return safe * 1024 * 1024;
}

/* /stream havolasi uchun yengil imzo (sayt kodidagi libStreamSig bilan bir xil) */
function streamSig(target) {
  const s = "tmz" + String(target);
  let h = 5381;
  for (let i = 0; i < s.length; i++) {
    h = ((h * 33) ^ s.charCodeAt(i)) >>> 0;
  }
  return h.toString(36);
}

function fmtMb(bytes) {
  return Math.round((Number(bytes) / (1024 * 1024)) * 10) / 10;
}

function bucketOf(env) {
  return env && env.R2_BUCKET ? env.R2_BUCKET : null;
}

async function deletePrefix(bucket, prefix, max) {
  const deleted = [];
  let cursor = undefined;
  const limit = Math.max(1, Math.min(Number(max) || 1000, 1000));
  while (deleted.length < limit) {
    const page = await bucket.list({
      prefix: prefix,
      limit: Math.min(1000, limit - deleted.length),
      cursor: cursor,
    });
    const keys = (page.objects || []).map((o) => o.key);
    if (!keys.length) break;
    await bucket.delete(keys);
    deleted.push.apply(deleted, keys);
    if (!page.truncated) break;
    cursor = page.cursor;
    if (!cursor) break;
  }
  return deleted;
}

export default {
  async fetch(request, env) {
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: corsHeaders });
    }

    const url = new URL(request.url);
    const bucket = bucketOf(env);
    if (!bucket) {
      return jsonResp(
        { ok: false, error: "R2_BUCKET binding sozlanmagan" },
        500
      );
    }

    /* ---------------- GET: holat, ro'yxat, metadata ---------------- */
    if (request.method === "GET" || request.method === "HEAD") {
      if (url.pathname === "/" || url.pathname === "/health") {
        return jsonResp(
          {
            ok: true,
            service: "teachermuzaffar-r2-upload",
            bucket: true,
            publicBase: publicBase(env),
            maxUploadMB: Math.round(maxBytes(env) / (1024 * 1024)),
          },
          200
        );
      }

      if (url.pathname === "/list") {
        const prefix = cleanPath(url.searchParams.get("prefix") || "");
        const limitRaw = Number(url.searchParams.get("limit") || 100);
        const limit = Math.max(1, Math.min(limitRaw || 100, 1000));
        try {
          const page = await bucket.list({ prefix: prefix, limit: limit });
          const items = (page.objects || []).map((o) => ({
            key: o.key,
            size: o.size,
            uploaded: o.uploaded ? new Date(o.uploaded).toISOString() : null,
            etag: o.etag || "",
            url: publicUrl(env, o.key),
          }));
          return jsonResp(
            { ok: true, prefix: prefix, truncated: !!page.truncated, items: items },
            200
          );
        } catch (err) {
          return jsonResp(
            { ok: false, error: (err && err.message) || "List error" },
            500
          );
        }
      }

      if (url.pathname === "/object") {
        const key = cleanPath(url.searchParams.get("path") || "");
        if (!key) return jsonResp({ ok: false, error: "No path provided" }, 400);
        try {
          const head = await bucket.head(key);
          if (!head) {
            return jsonResp({ ok: false, found: false, key: key }, 404);
          }
          return jsonResp(
            {
              ok: true,
              found: true,
              key: key,
              size: head.size,
              etag: head.httpEtag || head.etag || "",
              uploaded: head.uploaded ? new Date(head.uploaded).toISOString() : null,
              contentType:
                (head.httpMetadata && head.httpMetadata.contentType) ||
                "application/octet-stream",
              url: publicUrl(env, key),
            },
            200
          );
        } catch (err) {
          return jsonResp(
            { ok: false, error: (err && err.message) || "Head error" },
            500
          );
        }
      }

      return jsonResp({ ok: false, error: "Not found" }, 404);
    }

    /* ---------------- POST: Turnstile ---------------- */
    if (request.method === "POST" && url.pathname === "/verify-turnstile") {
      try {
        const body = await request.json().catch(() => null);
        const token = body && body.token ? String(body.token) : "";
        if (!token) {
          return jsonResp({ ok: false, error: "Missing Turnstile token" }, 400);
        }
        const secret = env.TURNSTILE_SECRET ? String(env.TURNSTILE_SECRET) : "";
        if (!secret) {
          return jsonResp(
            { ok: false, error: "TURNSTILE_SECRET not configured" },
            500
          );
        }
        /* Cloudflare'ning test kalitlari (1x/2x/3x...) haqiqiy tokenni ham rad
           etadi — saytga hech kim kira olmaydi. Aniq sozlama xatosi sifatida
           qaytaramiz (sayt buni fail-open deb qabul qiladi). */
        if (/^[123]x0{18,}/i.test(secret)) {
          return jsonResp(
            {
              ok: false,
              error:
                "TURNSTILE_SECRET test kalit — Cloudflare dashboarddagi haqiqiy secret bilan almashtiring",
              "error-codes": ["invalid-input-secret"],
            },
            500
          );
        }
        /* Har token bir marta tekshiriladi. Tarmoq xatosi yoki takroriy so'rovda
           Cloudflare "timeout-or-duplicate" qaytarmasligi uchun token bo'yicha
           barqaror idempotency_key yuboriladi. */
        const digest = await crypto.subtle.digest(
          "SHA-256",
          new TextEncoder().encode(token)
        );
        const hex = Array.from(new Uint8Array(digest))
          .map((b) => b.toString(16).padStart(2, "0"))
          .join("");
        const idempotencyKey =
          hex.slice(0, 8) + "-" + hex.slice(8, 12) + "-4" + hex.slice(13, 16) +
          "-a" + hex.slice(17, 20) + "-" + hex.slice(20, 32);
        const form = new FormData();
        form.append("secret", secret);
        form.append("response", token);
        form.append("idempotency_key", idempotencyKey);
        const clientIp = request.headers.get("CF-Connecting-IP");
        if (clientIp) form.append("remoteip", clientIp);
        const verifyRes = await fetch(
          "https://challenges.cloudflare.com/turnstile/v0/siteverify",
          {
            method: "POST",
            body: form,
            signal:
              typeof AbortSignal !== "undefined" && AbortSignal.timeout
                ? AbortSignal.timeout(8000)
                : undefined,
          }
        );
        const verifyData = await verifyRes.json();
        return jsonResp(
          { ok: Boolean(verifyData.success), data: verifyData },
          verifyData.success ? 200 : 403
        );
      } catch (err) {
        return jsonResp(
          {
            ok: false,
            error: (err && err.message) || "Turnstile verify error",
          },
          500
        );
      }
    }

    /* ---------------- GET: tashqi video oqimi (manba yashirin) ----------------
       Saytda film tashqi havoladan ochilganda havola to'g'ridan-to'g'ri
       ko'rsatilmaydi: oqim shu worker orqali (Range bilan) uzatiladi.
       Sig — havolani tasodifiy skanerlashdan saqlaydigan yengil tekshiruv. */
    if (url.pathname === "/stream") {
      const target = String(url.searchParams.get("u") || "");
      const sig = String(url.searchParams.get("sig") || "");
      if (!/^https?:\/\//i.test(target)) {
        return new Response("Bad url", { status: 400, headers: corsHeaders });
      }
      if (sig !== streamSig(target)) {
        return new Response("Forbidden", { status: 403, headers: corsHeaders });
      }
      const fwd = { "User-Agent": request.headers.get("user-agent") || "Mozilla/5.0" };
      const range = request.headers.get("range");
      if (range) fwd["Range"] = range;
      let upstream = null;
      try {
        upstream = await fetch(target, { headers: fwd, redirect: "follow" });
      } catch (err) {
        return new Response("Upstream error", { status: 502, headers: corsHeaders });
      }
      const out = new Headers(corsHeaders);
      [
        "content-type",
        "content-length",
        "content-range",
        "accept-ranges",
        "etag",
        "last-modified",
      ].forEach(function (h) {
        const v = upstream.headers.get(h);
        if (v) out.set(h, v);
      });
      out.set("Cache-Control", "private, max-age=0");
      if (!out.get("content-type")) out.set("content-type", "video/mp4");
      return new Response(request.method === "HEAD" ? null : upstream.body, {
        status: upstream.status,
        headers: out,
      });
    }

    /* ---------------- DELETE: bitta fayl yoki prefix ---------------- */
    if (request.method === "DELETE") {
      try {
        const prefixRaw =
          url.searchParams.get("prefix") ||
          request.headers.get("x-file-prefix") ||
          "";
        const prefix = cleanPath(prefixRaw);
        if (prefix) {
          if (prefix.length < 3 || prefix === "uploads") {
            return jsonResp(
              { ok: false, error: "Prefix juda qisqa — xavfsizlik uchun rad etildi" },
              400
            );
          }
          const dryRun = url.searchParams.get("dryRun") === "1";
          if (dryRun) {
            const page = await bucket.list({ prefix: prefix, limit: 1000 });
            return jsonResp(
              {
                ok: true,
                dryRun: true,
                prefix: prefix,
                keys: (page.objects || []).map((o) => o.key),
              },
              200
            );
          }
          const deleted = await deletePrefix(bucket, prefix, 1000);
          return jsonResp(
            { ok: true, prefix: prefix, deletedCount: deleted.length, deleted: deleted },
            200
          );
        }

        const p1 = url.searchParams.get("path");
        const p2 = request.headers.get("x-file-path");
        const key = cleanPath(p1 ? p1 : p2);
        if (!key) {
          return jsonResp(
            { ok: false, error: "No path or prefix provided" },
            400
          );
        }
        await bucket.delete(key);
        return jsonResp({ ok: true, deleted: key }, 200);
      } catch (err) {
        return jsonResp(
          { ok: false, error: (err && err.message) || "Delete error" },
          500
        );
      }
    }

    /* ---------------- POST/PUT: katta fayl (multipart) ----------------
       Brauzer katta filmni 64 MB bo'laklarda yuboradi, R2 ularni bitta
       obyektga yig'adi. Har bir so'rov Google/Cloudflare upload limitidan past. */
    if ((request.method === "POST" || request.method === "PUT") && url.pathname.indexOf("/mpu/") === 0) {
      try {
        if (url.pathname === "/mpu/create") {
          const body = await request.json().catch(() => null);
          const key = cleanPath((body && body.path) || "");
          if (!key) return jsonResp({ ok: false, error: "Invalid path" }, 400);
          const fileType = guessType(key, (body && body.type) || "");
          const mpu = await bucket.createMultipartUpload(key, {
            httpMetadata: {
              contentType: fileType,
              cacheControl: "public, max-age=31536000, immutable",
            },
          });
          return jsonResp(
            { ok: true, key: key, uploadId: mpu.uploadId, partSizeMB: Math.round(maxBytes(env) / (1024 * 1024)) },
            200
          );
        }

        if (url.pathname === "/mpu/part") {
          const uploadId = String(url.searchParams.get("uploadId") || "");
          const key = cleanPath(url.searchParams.get("key") || "");
          const partNumber = Number(url.searchParams.get("part") || 0);
          if (!uploadId || !key || !(partNumber >= 1 && partNumber <= 10000)) {
            return jsonResp({ ok: false, error: "Invalid part request" }, 400);
          }
          const max = maxBytes(env);
          const declared = Number(request.headers.get("content-length") || 0);
          if (declared && declared > max) {
            return jsonResp(
              { ok: false, error: "Bo'lak juda katta: " + fmtMb(declared) + " MB (limit " + fmtMb(max) + " MB)" },
              413
            );
          }
          const data = await request.arrayBuffer();
          if (!data || data.byteLength === 0) {
            return jsonResp({ ok: false, error: "Bo'lak bo'sh" }, 400);
          }
          if (data.byteLength > max) {
            return jsonResp(
              { ok: false, error: "Bo'lak juda katta: " + fmtMb(data.byteLength) + " MB (limit " + fmtMb(max) + " MB)" },
              413
            );
          }
          const mpu = bucket.resumeMultipartUpload(key, uploadId);
          const part = await mpu.uploadPart(partNumber, data);
          return jsonResp({ ok: true, key: key, partNumber: partNumber, etag: part.etag }, 200);
        }

        if (url.pathname === "/mpu/complete") {
          const body = await request.json().catch(() => null);
          const key = cleanPath((body && body.path) || "");
          const uploadId = String((body && body.uploadId) || "");
          const parts = Array.isArray(body && body.parts) ? body.parts : [];
          if (!key || !uploadId || !parts.length) {
            return jsonResp({ ok: false, error: "Invalid complete request" }, 400);
          }
          const mpu = bucket.resumeMultipartUpload(key, uploadId);
          const obj = await mpu.complete(
            parts.map(function (p) {
              return { partNumber: Number(p.partNumber), etag: String(p.etag) };
            })
          );
          return jsonResp(
            {
              ok: true,
              url: publicUrl(env, key),
              key: key,
              size: obj && obj.size ? obj.size : null,
              contentType: (obj && obj.httpMetadata && obj.httpMetadata.contentType) || guessType(key, ""),
            },
            200
          );
        }

        if (url.pathname === "/mpu/abort") {
          const body = await request.json().catch(() => null);
          const key = cleanPath((body && body.path) || "");
          const uploadId = String((body && body.uploadId) || "");
          if (!key || !uploadId) return jsonResp({ ok: false, error: "Invalid abort request" }, 400);
          await bucket.resumeMultipartUpload(key, uploadId).abort();
          return jsonResp({ ok: true, aborted: key }, 200);
        }

        return jsonResp({ ok: false, error: "Not found" }, 404);
      } catch (err) {
        return jsonResp({ ok: false, error: (err && err.message) || "Multipart error" }, 500);
      }
    }

    /* ---------------- POST/PUT: fayl yuklash ---------------- */
    if (request.method !== "POST" && request.method !== "PUT") {
      return jsonResp({ ok: false, error: "Method not allowed" }, 405);
    }

    try {
      const max = maxBytes(env);
      const declared = Number(request.headers.get("content-length") || 0);
      if (declared && declared > max) {
        return jsonResp(
          {
            ok: false,
            error:
              "Fayl juda katta: " +
              fmtMb(declared) +
              " MB (limit " +
              fmtMb(max) +
              " MB)",
          },
          413
        );
      }

      const cth = String(request.headers.get("content-type") || "");
      let key = "";
      let bodyData = null;
      let fileType = "application/octet-stream";
      let originalName = "";

      if (cth.includes("multipart/form-data")) {
        const formData = await request.formData();
        const file = formData.get("file");
        const customPath = formData.get("path");
        if (!file || typeof file === "string") {
          return jsonResp({ ok: false, error: "No file provided" }, 400);
        }
        originalName = file.name || "";
        const safeName = makeSafeName(originalName);
        key = customPath
          ? cleanPath(customPath)
          : "uploads/" + Date.now() + "_" + safeName;
        if (!key) {
          return jsonResp({ ok: false, error: "Invalid path" }, 400);
        }
        if (!/\.[a-z0-9]{1,10}$/i.test(key) && safeName) {
          key = key.replace(/\/+$/, "") + "/" + safeName;
        }
        fileType = file.type || "application/octet-stream";
        bodyData = await file.arrayBuffer();
      } else {
        const p1 = url.searchParams.get("path");
        const p2 = request.headers.get("x-file-path");
        const rawPath = p1 || p2 || "uploads/" + Date.now() + "_file";
        key = cleanPath(rawPath);
        if (!key) {
          return jsonResp({ ok: false, error: "Invalid path" }, 400);
        }
        const t1 = request.headers.get("x-file-type");
        fileType = t1 || cth || "application/octet-stream";
        originalName = String(request.headers.get("x-file-name") || "");
        bodyData = await request.arrayBuffer();
      }

      fileType = guessType(key, fileType);

      if (!bodyData || bodyData.byteLength === 0) {
        return jsonResp({ ok: false, error: "Fayl bo'sh" }, 400);
      }
      if (bodyData.byteLength > max) {
        return jsonResp(
          {
            ok: false,
            error:
              "Fayl juda katta: " +
              fmtMb(bodyData.byteLength) +
              " MB (limit " +
              fmtMb(max) +
              " MB)",
          },
          413
        );
      }

      await bucket.put(key, bodyData, {
        httpMetadata: {
          contentType: fileType,
          cacheControl: "public, max-age=31536000, immutable",
        },
        customMetadata: {
          originalName: originalName ? originalName.slice(0, 200) : "",
          uploadedAt: new Date().toISOString(),
        },
      });

      return jsonResp(
        {
          ok: true,
          url: publicUrl(env, key),
          key: key,
          size: bodyData.byteLength,
          contentType: fileType,
        },
        200
      );
    } catch (err) {
      return jsonResp(
        { ok: false, error: (err && err.message) || "Upload error" },
        500
      );
    }
  },
};
