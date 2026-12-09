/* ============================================================
   FOYDALI MANBALAR VA FILMLAR
   ------------------------------------------------------------
   Ustoz repititorlik guruhlariga har qanday faylni (PDF, Word,
   Excel, PowerPoint, rasm, video...) va filmlarni yuklaydi.
   O'quvchi o'z guruhidagi manbalarni/filmlarni ko'radi.
   Fayl o'chirilganda R2 yoki Supabase Storage'dan ham, bazadan ham
   butunlay o'chiriladi.
   Film pleyeri: pauza, ±10 soniya, to'liq ekran, subtitr.
   Ko'rilgan vaqt faqat uzluksiz (pauzasiz, o'tkazib yuborishsiz)
   oqimdan hisoblanadi va botga xabar qilinadi.
   ============================================================ */
(function () {
  'use strict';

  var KEYS = {
    resources: 'et_library_resources',
    movies: 'et_library_movies',
    cues: 'et_library_cues',
    watch: 'et_library_watch',
    notified: 'et_library_notified'
  };
  var WATCH_NOTIFY_EVERY_SEC = 300;      /* har 5 daqiqa uzluksiz ko'rish */
  var SUBS_POLL_MS = 4000;
  var SUBS_POLL_TRIES = 450;             /* ~30 daqiqa: film transkripsiyasi uzoq davom etadi */
  var PULL_TTL_MS = 600000;   /* trafik kamayishi uchun: 10 daqiqada bir marta */

  var libClientCache = null;
  var libPullPromise = null;
  var libPullAt = 0;
  var libPlayer = null;
  var libSubsTimer = null;
  var libToastTimer = null;

  /* ---------------- ikonkalar (loyihadagi uslubda, emoji yo'q) ---------------- */
  function libIco(name, size) {
    var s = Number(size) || 18;
    var paths = {
      play: '<path d="M8 5v14l11-7z"/>',
      pause: '<path d="M6 5h4v14H6zM14 5h4v14h-4z"/>',
      back10: '<path d="M12 5V2L7 6l5 4V7a5 5 0 1 1-5 5H5a7 7 0 1 0 7-7z"/><text x="9" y="16" font-size="6" fill="currentColor">10</text>',
      fwd10: '<path d="M12 5V2l5 4-5 4V7a5 5 0 1 0 5 5h2a7 7 0 1 1-7-7z"/><text x="9" y="16" font-size="6" fill="currentColor">10</text>',
      expand: '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
      cc: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M10 10a2.5 2.5 0 1 0 0 4M17 10a2.5 2.5 0 1 0 0 4"/>',
      film: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16M17 4v16M3 9h4M3 15h4M17 9h4M17 15h4"/>',
      folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
      upload: '<path d="M12 16V4M7 9l5-5 5 5M4 20h16"/>',
      trash: '<path d="M4 7h16M9 7V4h6v3M7 7l1 13h8l1-13"/>',
      download: '<path d="M12 4v12M7 11l5 5 5-5M4 20h16"/>',
      close: '<path d="M6 6l12 12M18 6L6 18"/>',
      check: '<path d="M5 12l4 4 10-10"/>',
      alert: '<path d="M12 4l9 16H3zM12 10v4M12 17h.01"/>',
      eye: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
      groups: '<circle cx="9" cy="8" r="3.2"/><path d="M3.2 20c0-3.2 2.6-5.4 5.8-5.4s5.8 2.2 5.8 5.4"/><circle cx="17.3" cy="9.3" r="2.3"/><path d="M16.5 14.7c2.7.1 4.6 2.3 4.6 4.6"/>',
      checkCircle: '<circle cx="12" cy="12" r="9"/><path d="M8 12.5l2.6 2.6L16 9.7"/>',
      edit: '<path d="M4 20h4l10.5-10.5a2.1 2.1 0 0 0-3-3L5 17z"/><path d="M13.5 6.5l3 3"/>',
      link: '<path d="M10 13a5 5 0 0 0 7.1.1l2-2a5 5 0 0 0-7-7.1l-1.2 1.1"/><path d="M14 11a5 5 0 0 0-7.1-.1l-2 2a5 5 0 0 0 7 7.1l1.2-1.1"/>'
    };
    return '<svg class="lib-ico" width="' + s + '" height="' + s + '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + (paths[name] || paths.folder) + '</svg>';
  }

  /* ---------------- bulut klienti ---------------- */
  function libClient() {
    if (libClientCache) return libClientCache;
    if (!window.supabase || typeof window.supabase.createClient !== 'function') return null;
    try {
      libClientCache = window.supabase.createClient(
        window.SUPABASE_URL || 'https://hhkynisjqyprptzqpujh.supabase.co',
        window.SUPABASE_ANON_KEY || 'sb_publishable_HSTcPKXq2tu9q8dYBZ7Suw_-fAch55k'
      );
    } catch (e) { libClientCache = null; }
    return libClientCache;
  }

  /* ---------------- saqlash qatlami ----------------
     Asosiy yo'l — `library_*` jadvallari. Agar ustoz SQL qismini hali
     ishga tushirmagan bo'lsa (PGRST205), ma'lumot mavjud `bot_settings`
     jadvalida `lib_*` kalitlari bilan saqlanadi — bo'lim SQLsiz ham ishlaydi. */
  var LIB_STORE = '';            /* '' | 'tables' | 'kv' */
  var libStoreProbe = null;
  var KV = { res: 'lib_res_', mov: 'lib_mov_', cue: 'lib_cue_', watch: 'lib_watch_' };

  function libMissingTable(err) {
    var m = String((err && (err.message || err.details || err)) || '');
    return /PGRST205|schema cache|does not exist|could not find the table/i.test(m);
  }
  function libStoreMode(c) {
    if (LIB_STORE) return Promise.resolve(LIB_STORE);
    if (libStoreProbe) return libStoreProbe;
    libStoreProbe = c.from('library_movies').select('id').limit(1).then(function (res) {
      if (res && res.error && libMissingTable(res.error)) { LIB_STORE = 'kv'; return LIB_STORE; }
      /* Jadvallar bor, lekin avval bot_settings'ga saqlangan bo'lsa — o'shandan davom etamiz */
      return c.from('bot_settings').select('key').ilike('key', 'lib_*').limit(1).then(function (kv) {
        LIB_STORE = kv && !kv.error && kv.data && kv.data.length ? 'kv' : 'tables';
        return LIB_STORE;
      });
    }).catch(function () { LIB_STORE = 'tables'; return LIB_STORE; });
    return libStoreProbe;
  }
  function libKvId(prefix) {
    return prefix + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
  }
  /* Boshqa loyihadan ko'chirilgan jadvalda `id` ustuni avtomatik to'ldirilmay
     qolgan bo'lishi mumkin ("null value in column id ... not-null constraint").
     Shunda keyingi id'ni o'zimiz berib qayta yozamiz. */
  function libIdMissing(err) {
    var m = String((err && (err.message || err.details || err)) || '');
    return /null value in column "?id"? of relation/i.test(m) ||
      (String((err && err.code) || '') === '23502' && /"id"/.test(m));
  }
  async function libNextRowId(c, table) {
    try {
      var r = await c.from(table).select('id').order('id', { ascending: false }).limit(1);
      var first = r && !r.error && r.data && r.data[0];
      if (first && first.id != null && isFinite(Number(first.id))) return Math.floor(Number(first.id)) + 1;
    } catch (e) { /* pastdagi zaxira id ishlatiladi */ }
    return Date.now();
  }
  async function libInsertRow(c, table, row) {
    var res = await c.from(table).insert(row).select();
    if (res && res.error && libIdMissing(res.error)) {
      var withId = Object.assign({}, row);
      withId.id = await libNextRowId(c, table);
      res = await c.from(table).insert(withId).select();
    }
    return res;
  }
  function libKvParse(row) {
    try { return JSON.parse(row && row.value ? row.value : 'null'); } catch (e) { return null; }
  }
  async function libKvList(c, pattern) {
    var res = await c.from('bot_settings').select('key,value').ilike('key', pattern);
    if (res && res.error) throw res.error;
    return (res && res.data) || [];
  }
  async function libKvKeys(c, pattern) {
    var res = await c.from('bot_settings').select('key').ilike('key', pattern);
    if (res && res.error) throw res.error;
    return (res && res.data) || [];
  }
  async function libKvGet(c, key) {
    var res = await c.from('bot_settings').select('key,value').eq('key', key).limit(1);
    if (res && res.error) throw res.error;
    var row = res && res.data && res.data[0];
    return row ? libKvParse(row) : null;
  }
  async function libKvPut(c, key, value) {
    var raw = typeof value === 'string' ? value : JSON.stringify(value);
    var res = await c.from('bot_settings').upsert({ key: key, value: raw }, { onConflict: 'key' });
    if (res && res.error) throw res.error;
  }
  async function libKvDelete(c, pattern) {
    var res = await c.from('bot_settings').delete().ilike('key', pattern);
    if (res && res.error) throw res.error;
  }
  function libCueParts(key, movieDbId) {
    var rest = String(key).slice((KV.cue + movieDbId + '_').length);
    var bits = rest.split('_');
    return { status: bits[0] || 'pending', lang: bits[1] || '' };
  }

  /* ---------------- lokal saqlash ---------------- */
  function readList(key) {
    var v = store.get(key, []);
    return Array.isArray(v) ? v : [];
  }
  function writeList(key, list) { store.set(key, Array.isArray(list) ? list : []); }

  function resourcesAll() { return readList(KEYS.resources); }
  function moviesAll() { return readList(KEYS.movies); }
  function cuesMetaAll() { return readList(KEYS.cues); }
  function watchAll() { return readList(KEYS.watch); }

  function tutoringGroups() {
    return getGroups().filter(function (g) { return !!g && groupTypeOf(g) === 'tutoring'; });
  }
  function groupDbId(gid) {
    var g = groupById(gid);
    return g && g.dbId != null ? g.dbId : null;
  }
  function groupName(gid) {
    var g = groupById(gid);
    return g ? g.name : '';
  }
  function groupStudents(gid) {
    return getStudents().filter(function (s) { return String(s.groupId) === String(gid); });
  }
  /* ---------------- bitta manba/film — bir nechta guruh ---------------- */
  /* Har bir qo'shimcha guruh uchun bazada nusxa qator yoziladi; nusxalar bir
     xil sarlavha, yaratilgan vaqt va fayl havolalari bilan guruhlanadi. Shu
     tufayli yangi guruhni keyinchalik qo'shish uchun sxema o'zgartirish kerak emas. */
  function shareKeyOf(row) {
    return [
      String((row && row.title) || ''),
      String((row && row.createdAt) || ''),
      String((row && row.videoUrl) || ''),
      ((row && row.files) || []).map(function (f) { return String((f && f.url) || ''); }).join(',')
    ].join('|');
  }
  function shareRows(kind, row) {
    if (!row) return [];
    var list = kind === 'movie' ? moviesAll() : resourcesAll();
    var key = shareKeyOf(row);
    return list.filter(function (x) { return shareKeyOf(x) === key; });
  }
  function shareGroupIds(share) {
    var rows = share && share.rows ? share.rows : (Array.isArray(share) ? share : []);
    var seen = {}, out = [];
    rows.forEach(function (r) {
      var gid = String((r && r.groupId) || '');
      if (!gid || seen[gid]) return;
      seen[gid] = 1;
      out.push(gid);
    });
    return out;
  }
  function libGroupByShare(list) {
    var map = {}, out = [];
    (list || []).forEach(function (row) {
      var key = shareKeyOf(row);
      if (!map[key]) {
        map[key] = {
          key: key, title: row.title, files: row.files || [], createdAt: row.createdAt,
          videoUrl: row.videoUrl, videoName: row.videoName, rows: []
        };
        out.push(map[key]);
      }
      map[key].rows.push(row);
    });
    return out;
  }
  function isStudentUser() { return !isTeacher() && !isSupport(); }
  function currentStudent() { return isStudentUser() ? linkedStudent() : null; }

  /* ---------------- fayl turlari ---------------- */
  function libExt(name) {
    var m = String(name || '').toLowerCase().match(/\.([a-z0-9]{1,8})(?:\?|$)/);
    return m ? m[1] : '';
  }
  function libFileKind(f) {
    var mime = String((f && f.type) || '').toLowerCase();
    var ext = libExt(f && f.name);
    if (mime.indexOf('image/') === 0 || ['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'bmp', 'heic'].indexOf(ext) >= 0) return 'image';
    if (mime.indexOf('video/') === 0 || ['mp4', 'mkv', 'mov', 'avi', 'webm', 'm4v', '3gp', 'wmv', 'flv'].indexOf(ext) >= 0) return 'video';
    if (mime.indexOf('audio/') === 0 || ['mp3', 'wav', 'm4a', 'aac', 'ogg', 'opus', 'flac'].indexOf(ext) >= 0) return 'audio';
    if (ext === 'pdf' || mime === 'application/pdf') return 'pdf';
    if (['doc', 'docx', 'rtf', 'odt', 'txt'].indexOf(ext) >= 0) return 'word';
    if (['xls', 'xlsx', 'ods', 'csv'].indexOf(ext) >= 0) return 'excel';
    if (['ppt', 'pptx', 'odp'].indexOf(ext) >= 0) return 'powerpoint';
    if (['zip', 'rar', '7z', 'tar', 'gz'].indexOf(ext) >= 0) return 'archive';
    return 'file';
  }
  function libKindLabel(kind) {
    return {
      image: 'Rasm', video: 'Video', audio: 'Audio', pdf: 'PDF',
      word: 'Word', excel: 'Excel', powerpoint: 'PowerPoint',
      archive: 'Arxiv', file: 'Fayl'
    }[kind] || 'Fayl';
  }
  function libKindIcon(kind) {
    if (kind === 'image') return 'image';
    if (kind === 'video') return 'video';
    if (kind === 'audio') return 'headphones';
    if (kind === 'folder') return 'folder';
    return 'fileText';
  }
  function normFiles(raw) {
    var v = raw;
    if (typeof v === 'string') { try { v = JSON.parse(v); } catch (e) { v = null; } }
    if (!Array.isArray(v)) return [];
    return v.filter(function (f) { return f && typeof f === 'object' && f.url; }).map(function (f) {
      return {
        url: String(f.url),
        type: String(f.type || 'file').toLowerCase(),
        name: String(f.name || ''),
        size: Number(f.size) || 0
      };
    });
  }

  /* ---------------- mapping ---------------- */
  function mapResource(r) {
    return {
      id: 'lr' + r.id,
      dbId: r.id,
      groupId: r.group_id != null ? 'g' + r.group_id : '',
      title: r.title || '',
      files: normFiles(r.files),
      createdAt: r.created_at || ''
    };
  }
  function mapMovie(r) {
    return {
      id: 'lm' + r.id,
      dbId: r.id,
      groupId: r.group_id != null ? 'g' + r.group_id : '',
      title: r.title || '',
      videoUrl: r.video_url || '',
      videoName: r.video_name || '',
      posterUrl: r.poster_url || '',
      allowDownload: r.allow_download === true || r.allow_download === 'true',
      createdAt: r.created_at || ''
    };
  }
  function mapCueMeta(r) {
    return {
      id: 'lc' + r.id,
      dbId: r.id,
      movieDbId: r.movie_id,
      lang: r.lang || '',
      status: r.status || 'pending',
      error: r.error || '',
      updatedAt: r.updated_at || ''
    };
  }
  function mapWatch(r) {
    return {
      id: r.id,
      sid: 's' + r.student_id,
      movieDbId: r.movie_id,
      seconds: Number(r.seconds) || 0,
      streak: Number(r.streak_seconds) || 0,
      lastPosition: Number(r.last_position) || 0,
      updatedAt: r.updated_at || ''
    };
  }

  /* ---------------- bulutdan olish ---------------- */
  function libPull(force) {
    var c = libClient();
    if (!c) return Promise.resolve(false);
    if (libPullPromise) return libPullPromise;
    if (!force && Date.now() - libPullAt < PULL_TTL_MS) return Promise.resolve(false);
    libPullAt = Date.now();
    var before = JSON.stringify([resourcesAll(), moviesAll(), cuesMetaAll(), watchAll()]);
    var stu = currentStudent();
    var groupDb = stu ? groupDbId(stu.groupId) : null;
    if (stu && groupDb == null) return Promise.resolve(false);

    libPullPromise = (async function () {
      var mode = await libStoreMode(c);
      if (mode === 'kv') {
        await libPullKv(c, stu, groupDb);
        return JSON.stringify([resourcesAll(), moviesAll(), cuesMetaAll(), watchAll()]) !== before;
      }
      var rq = c.from('library_resources').select('*').order('created_at', { ascending: false });
      if (stu) rq = rq.eq('group_id', groupDb);
      var mq = c.from('library_movies').select('*').order('created_at', { ascending: false });
      if (stu) mq = mq.eq('group_id', groupDb);

      return Promise.all([rq, mq]).then(function (out) {
        var rRes = out[0], mRes = out[1];
        if (rRes.error && !/does not exist|could not find/i.test(String(rRes.error.message || ''))) {
          console.warn('[library] resources:', rRes.error.message || rRes.error);
        }
        if (!rRes.error) {
          var keepR = resourcesAll().filter(function (x) { return x.dbId == null; });
          writeList(KEYS.resources, (rRes.data || []).map(mapResource).concat(keepR));
        }
        if (!mRes.error) {
          var keepM = moviesAll().filter(function (x) { return x.dbId == null; });
          writeList(KEYS.movies, (mRes.data || []).map(mapMovie).concat(keepM));
        }
        var movies = moviesAll().filter(function (m) { return m.dbId != null; });
        if (!movies.length) { writeList(KEYS.cues, []); return false; }
        var ids = movies.map(function (m) { return m.dbId; });
        return c.from('library_movie_cues').select('id, movie_id, lang, status, error, updated_at')
          .in('movie_id', ids).then(function (cRes) {
            if (!cRes.error) writeList(KEYS.cues, (cRes.data || []).map(mapCueMeta));
            if (!stu) return false;
            return c.from('library_movie_watch').select('*').eq('student_id', stu.dbId)
              .then(function (wRes) {
                if (!wRes.error) writeList(KEYS.watch, (wRes.data || []).map(mapWatch));
                return false;
              });
          });
      }).then(function () {
        return JSON.stringify([resourcesAll(), moviesAll(), cuesMetaAll(), watchAll()]) !== before;
      }).catch(function (e) {
        console.warn('[library] pull:', (e && e.message) || e);
        return false;
      });
    })();
    libPullPromise.then(function () { libPullPromise = null; }, function () { libPullPromise = null; });
    return libPullPromise;
  }

  async function libPullKv(c, stu, groupDb) {
    var resRows = (await libKvList(c, KV.res + '*')).map(libKvParse).filter(Boolean);
    var movRows = (await libKvList(c, KV.mov + '*')).map(libKvParse).filter(Boolean);
    if (stu) {
      resRows = resRows.filter(function (r) { return String(r.group_id) === String(groupDb); });
      movRows = movRows.filter(function (m) { return String(m.group_id) === String(groupDb); });
    }
    var desc = function (a, b) { return String(b.created_at || '').localeCompare(String(a.created_at || '')); };
    resRows.sort(desc);
    movRows.sort(desc);
    writeList(KEYS.resources, resRows.map(mapResource));
    writeList(KEYS.movies, movRows.map(mapMovie));

    if (!movRows.length) {
      writeList(KEYS.cues, []);
      if (stu) writeList(KEYS.watch, []);
      return;
    }
    var movieIds = movRows.map(function (m) { return String(m.id); });
    var cueKeys = await libKvKeys(c, KV.cue + '*');
    var metas = cueKeys.map(function (row) {
      var mid = String(row.key || '').slice(KV.cue.length);
      var movieId = mid.split('_')[0];
      var p = libCueParts(row.key, movieId);
      return { id: row.key, movie_id: movieId, status: p.status, lang: p.lang, error: '', updated_at: '' };
    }).filter(function (m) { return movieIds.indexOf(String(m.movie_id)) >= 0; });
    metas.sort(function (a, b) { return (a.status === 'ready' ? 0 : 1) - (b.status === 'ready' ? 0 : 1); });
    var seen = {};
    var unique = metas.filter(function (m) {
      if (seen[String(m.movie_id)]) return false;
      seen[String(m.movie_id)] = true;
      return true;
    });
    writeList(KEYS.cues, unique.map(mapCueMeta));

    if (stu) {
      var wRows = (await libKvList(c, KV.watch + '*')).map(libKvParse).filter(Boolean)
        .filter(function (w) { return String(w.student_id) === String(stu.dbId); });
      writeList(KEYS.watch, wRows.map(mapWatch));
    }
  }

  function libRefreshIf(scr) {
    libPull().then(function (changed) {
      if (!changed) return;
      if (state.screen === scr) render();
    }).catch(function () {});
  }

  /* ---------------- o'chirish (R2 + Supabase Storage) ---------------- */
  async function deleteCloudFile(url) {
    var u = String(url || '');
    if (!u) return false;
    if (isR2Url(u)) return deleteFileFromR2(u);
    var m = u.match(/\/storage\/v1\/object\/public\/([^/]+)\/(.+?)(?:\?|$)/);
    if (!m) return false;
    var c = libClient();
    if (!c) return false;
    try {
      var res = await c.storage.from(m[1]).remove([decodeURIComponent(m[2])]);
      return !res.error;
    } catch (e) {
      console.warn('[library] storage delete:', (e && e.message) || e);
      return false;
    }
  }
  async function deleteCloudFiles(urls) {
    var list = Array.isArray(urls) ? urls : [];
    for (var i = 0; i < list.length; i++) {
      try { await deleteCloudFile(list[i]); } catch (e) { /* davom etamiz */ }
    }
  }

  /* ---------------- bot xabarnomalari ---------------- */
  function libAppLink() {
    try {
      if (typeof mockAppLink === 'function') return mockAppLink();
      var loc = window.location || {};
      if (loc.protocol !== 'http:' && loc.protocol !== 'https:') return '';
      return String(loc.origin || '') + String(loc.pathname || '/');
    } catch (e) { return ''; }
  }
  async function notifyGroupStudents(gid, text) {
    if (!CloudSync || !CloudSync.ready()) return 0;
    var list = groupStudents(gid).filter(function (s) { return !!s.telegramChatId; });
    if (!list.length) return 0;
    try {
      await CloudSync.queueMessages(list.map(function (s) {
        return {
          chat_id: String(s.telegramChatId),
          student_id: s.dbId == null ? null : s.dbId,
          status: 'pending',
          text: text
        };
      }));
      return list.length;
    } catch (e) {
      console.warn('[library] notify:', (e && e.message) || e);
      return 0;
    }
  }
  function linkHTML(label) {
    var link = libAppLink();
    return link ? '<a href="' + esc(link) + '">' + esc(label) + '</a>' : '<b>' + esc(label) + '</b>';
  }
  /* Bitta film/manba bitta guruhga faqat bir marta xabar qilinadi: tahrirlashda
     eski guruhlarga xabar qayta ketmaydi, faqat yangi guruh o'quvchilari oladi. */
  function libNotifyKey(kind, row) {
    var id = row && row.dbId != null ? 'd' + row.dbId : 'k' + shareKeyOf(row);
    return kind + '|' + id + '|' + String((row && row.groupId) || '');
  }
  function libNotifiedLoad() {
    try {
      var raw = localStorage.getItem(KEYS.notified);
      var obj = raw ? JSON.parse(raw) : {};
      return obj && typeof obj === 'object' ? obj : {};
    } catch (e) { return {}; }
  }
  function libNotifiedHas(key) {
    return !!libNotifiedLoad()[key];
  }
  function libNotifiedMark(key) {
    try {
      var obj = libNotifiedLoad();
      obj[key] = new Date().toISOString();
      localStorage.setItem(KEYS.notified, JSON.stringify(obj));
    } catch (e) { /* xabar yuborilgan bo'lsa ham davom etamiz */ }
  }
  async function notifyResourceAdded(row, count, total) {
    var nkey = libNotifyKey('r', row);
    if (libNotifiedHas(nkey)) return 0;
    var gname = groupName(row.groupId);
    var text = '📚 <b>YANGI FOYDALI MANBA!</b>\n\n' +
      '📁 <b>' + esc(row.title) + '</b>\n' +
      '👥 Guruh: <b>' + esc(gname || '—') + '</b>\n' +
      '📎 Fayllar: <b>' + esc(String(count)) + ' ta</b>\n\n' +
      "Ilovadagi <b>Foydali manbalar</b> bo'limidan ochib yuklab oling. " + linkHTML('Ilovani ochish');
    var rsent = await notifyGroupStudents(row.groupId, text);
    if (rsent) libNotifiedMark(nkey);
    return rsent;
  }
  async function notifyMovieAdded(row) {
    var mkey = libNotifyKey('m', row);
    if (libNotifiedHas(mkey)) return 0;
    var gname = groupName(row.groupId);
    var text = '🎬 <b>YANGI FILM QO\'SHILDI!</b>\n\n' +
      '🎞 <b>' + esc(row.title) + '</b>\n' +
      '👥 Guruh: <b>' + esc(gname || '—') + '</b>\n\n' +
      "Ilovadagi <b>Filmlar</b> bo'limidan tomosha qiling. " + linkHTML('Ilovani ochish');
    var msent = await notifyGroupStudents(row.groupId, text);
    if (msent) libNotifiedMark(mkey);
    return msent;
  }
  async function notifyWatch(movie, st, streakSec, totalSec) {
    if (!CloudSync || !CloudSync.ready() || !st) return false;
    var mins = Math.max(1, Math.floor(streakSec / 60));
    var totalMins = Math.max(1, Math.floor(totalSec / 60));
    var teacherText = '🎬 <b>FILM KO\'RILDI</b>\n\n' +
      "👤 <b>O'quvchi:</b> " + esc(st.fullName) + '\n' +
      '🎞 <b>Film:</b> ' + esc(movie.title) + '\n' +
      '⏱ <b>Uzluksiz:</b> ' + mins + ' daqiqa\n' +
      '📊 <b>Jami:</b> ' + totalMins + ' daqiqa\n\n' +
      "Faqat uzluksiz (pauzasiz va o'tkazib yuborishsiz) ko'rilgan vaqt hisobga olindi.";
    var rows = [{ chat_id: '0', student_id: st.dbId == null ? null : st.dbId, status: 'pending', text: teacherText }];
    if (st.telegramChatId) {
      rows.push({
        chat_id: String(st.telegramChatId),
        student_id: st.dbId == null ? null : st.dbId,
        status: 'pending',
        text: '🎬 <b>Film ko\'rildi</b>\n\n<b>' + esc(movie.title) + '</b> filmini ' +
          mins + ' daqiqa uzluksiz ko\'rdingiz.\n📊 Jami: <b>' + totalMins + ' daqiqa</b>.'
      });
    }
    try { await CloudSync.queueMessages(rows); return true; }
    catch (e) { console.warn('[library] watch notify:', (e && e.message) || e); return false; }
  }

  /* ---------------- ustoz: ekranlar ---------------- */
  function libResourcesScreen() {
    if (!isTeacher()) return blockedScreen("Bu bo'lim faqat o'qituvchi uchun");
    libRefreshIf('resources');
    var list = resourcesAll().slice().sort(function (a, b) {
      return String(b.createdAt).localeCompare(String(a.createdAt));
    });
    return backRowHTML('home') + '\n' +
      '<div class="screen-head">\n' +
      '  <div>\n' +
      '    <h2 class="screen-title">' + libIco('folder', 17) + ' ' + t('Foydali manbalar') + '</h2>\n' +
      '    <div class="muted small">' + t('Repititorlik guruhlari uchun fayllar') + '</div>\n' +
      '  </div>\n' +
      '  <button type="button" class="btn btn-primary btn-sm" data-lib-act="add-resource">+ ' + t("Manba qo'shish") + '</button>\n' +
      '</div>\n' +
      (list.length ? libGroupByShare(list).map(resourceCardTeacher).join('') : emptyState("Hozircha manba yo'q", 'folder'));
  }

  function libMoviesScreen() {
    if (!isTeacher()) return blockedScreen("Bu bo'lim faqat o'qituvchi uchun");
    if (state.libMovieId) {
      var playing = moviesAll().filter(function (x) { return x.id === state.libMovieId; })[0];
      if (playing) return moviePlayerHTML(playing, currentStudent());
      state.libMovieId = '';
    }
    libRefreshIf('movies');
    var list = moviesAll().slice().sort(function (a, b) {
      return String(b.createdAt).localeCompare(String(a.createdAt));
    });
    return backRowHTML('home') + '\n' +
      '<div class="screen-head lib-movie-head">\n' +
      '  <div>\n' +
      '    <h2 class="screen-title">' + libIco('film', 17) + ' ' + t('Filmlar') + '</h2>\n' +
      '    <div class="muted small">' + t("O'quvchilar uchun video filmlar") + '</div>\n' +
      '  </div>\n' +
      '  <div class="lib-movie-add-row">\n' +
      '    <button type="button" class="btn btn-primary btn-sm" data-lib-act="add-movie">' + libIco('film', 15) + ' ' + t("Film qo'shish") + '</button>\n' +
      '    <button type="button" class="btn btn-primary btn-sm" data-lib-act="add-movie-link">' + libIco('link', 15) + ' ' + t("Link qo'shish") + '</button>\n' +
      '  </div>\n' +
      '</div>\n' +
      (list.length ? libGroupByShare(list).map(movieCardTeacher).join('') : emptyState("Hozircha film yo'q", 'video'));
  }

  function resourceCardTeacher(share) {
    var files = share.files || [];
    var primary = (share.rows && share.rows[0]) || share;
    return '<div class="card lib-card">\n' +
      '  <div class="row between lib-card-head">\n' +
      '    <div class="col">\n' +
      '      <strong>' + esc(share.title) + '</strong>\n' +
      '    </div>\n' +
      '    <div class="lib-card-actions">\n' +
      '      <button type="button" class="btn btn-xs ghost" data-lib-act="edit-resource" data-id="' + esc(primary.id) + '" aria-label="' + esc(t('Tahrirlash')) + '">' + libIco('edit', 14) + '</button>\n' +
      '      <button type="button" class="btn btn-xs danger" data-lib-act="del-resource" data-id="' + esc(primary.id) + '" aria-label="' + esc(t("O'chirish")) + '">' + libIco('trash', 14) + '</button>\n' +
      '    </div>\n' +
      '  </div>\n' +

      '  <div class="muted small">' + files.length + ' ta fayl · ' + fmtDMY(String(share.createdAt || '').slice(0, 10)) + '</div>\n' +
      '  <div class="lib-file-list">' + files.map(fileRowHTML).join('') + '</div>\n' +
      '</div>';
  }

  function movieCardTeacher(share) {
    var primary = (share.rows && share.rows[0]) || share;
    var m = primary;
    var meta = cuesMetaAll().filter(function (c) { return String(c.movieDbId) === String(m.dbId); })[0];
    var dlBadge = m.allowDownload && !movieIsLink(m)
      ? '<span class="pill">' + libIco('download', 12) + ' ' + esc(t('Yuklab olish mumkin')) + '</span>'
      : '';
    var linkBadge = movieIsLink(m)
      ? '<span class="pill">' + libIco('link', 12) + ' ' + esc(t('Link')) + '</span>'
      : '';
    var subBadge = meta && meta.status === 'ready'
      ? '<span class="pill lib-sub-ok">' + libIco('cc', 12) + ' ' + esc(meta.lang || 'sub') + '</span>'
      : (meta && (meta.status === 'pending' || meta.status === 'processing')
        ? '<span class="pill lib-sub-wait">' + libIco('cc', 12) + ' ' + esc(t('Tayyorlanmoqda')) + '</span>'
        : '<span class="pill lib-sub-none">' + libIco('cc', 12) + ' ' + esc(t('Subtitr yo\'q')) + '</span>');
    var tgBadge = movieIsTelegram(m)
      ? '<span class="pill">' + libIco('play', 12) + ' ' + esc(t('Bot')) + '</span>'
      : '';
    return '<div class="card lib-card lib-movie-card">\n' +
      '  <div class="lib-movie-main">\n' +
      '    <div class="lib-movie-thumb">' + moviePosterHTML(m) + '</div>\n' +
      '    <div class="lib-movie-info">\n' +
      '      <strong class="lib-movie-name">' + esc(share.title) + '</strong>\n' +
      '      <div class="muted small">' + fmtDMY(String(share.createdAt || '').slice(0, 10)) + '</div>\n' +
      '      <div class="lib-movie-pills">' + tgBadge + linkBadge + dlBadge + subBadge + '</div>\n' +
      '    </div>\n' +
      '  </div>\n' +
      '  <div class="lib-movie-actions">\n' +
      '    <button type="button" class="btn btn-sm btn-primary" data-lib-act="movie-open" data-id="' + esc(m.id) + '">' + libIco('play', 15) + ' ' + t('Ko\'rish') + '</button>\n' +
      '    <button type="button" class="btn btn-xs ghost" data-lib-act="edit-movie" data-id="' + esc(m.id) + '" aria-label="' + esc(t('Tahrirlash')) + '">' + libIco('edit', 14) + '</button>\n' +
      '    <button type="button" class="btn btn-xs danger" data-lib-act="del-movie" data-id="' + esc(m.id) + '" aria-label="' + esc(t("O'chirish")) + '">' + libIco('trash', 14) + '</button>\n' +
      '  </div>\n' +
      '</div>';
  }

  function fileRowHTML(f) {
    var kind = f.type || libFileKind({ name: f.name, type: '' });
    return '<div class="lib-file-row">\n' +
      '  <span class="lib-file-ico">' + libIco('file', 15) + '</span>\n' +
      '  <span class="lib-file-body">\n' +
      '    <span class="lib-file-name">' + esc(f.name || t('Fayl')) + '</span>\n' +
      '    <span class="lib-file-meta">' + esc(libKindLabel(kind)) + (f.size ? ' · ' + fmtFileSize(f.size) : '') + '</span>\n' +
      '  </span>\n' +
      '  <a class="btn btn-xs ghost" href="' + esc(f.url) + '" target="_blank" rel="noopener" download data-lib-dl data-url="' + esc(f.url) + '" data-name="' + esc(f.name || '') + '" aria-label="' + esc(t('Yuklab olish')) + '">' + libIco('download', 14) + '</a>\n' +
      '</div>';
  }

  /* Tahrirlash oynasidagi fayl qatori: yonida olib tashlash/qaytarish tugmasi bor */
  function editFileRowHTML(f) {
    var kind = f.type || libFileKind({ name: f.name, type: '' });
    return '<div class="lib-file-row" data-url="' + esc(f.url) + '">\n' +
      '  <span class="lib-file-ico">' + libIco('file', 15) + '</span>\n' +
      '  <span class="lib-file-body">\n' +
      '    <span class="lib-file-name">' + esc(f.name || t('Fayl')) + '</span>\n' +
      '    <span class="lib-file-meta">' + esc(libKindLabel(kind)) + (f.size ? ' · ' + fmtFileSize(f.size) : '') + '</span>\n' +
      '  </span>\n' +
      '  <button type="button" class="btn btn-xs danger" data-lib-act="edit-file-rm" aria-label="' + esc(t("Faylni olib tashlash")) + '">' + libIco('trash', 14) + '</button>\n' +
      '</div>';
  }

  /* ---------------- ustoz: manba qo'shish ---------------- */
  function openResourceModal() {
    if (!isTeacher()) { toast("Ruxsat yo'q", 'error'); return; }
    var groups = tutoringGroups();
    openModal(
      '<div class="modal-head">\n' +
      '  <h3>' + libIco('folder', 17) + ' ' + t("Foydali manba qo'shish") + '</h3>\n' +
      '  <button type="button" class="icon-btn" data-act="close-modal" aria-label="' + esc(t('Yopish')) + '">✕</button>\n' +
      '</div>\n' +
      '<label class="field-label" for="lib-res-group">' + t('Guruh (ixtiyoriy)') + '</label>\n' +
      '<select class="input" id="lib-res-group">' + groups.map(function (g) {
        return '<option value="' + esc(g.id) + '">' + esc(g.name) + '</option>';
      }).join('') + '<option value="">' + t('Guruh tanlanmagan') + '</option></select>\n' +
      '<label class="field-label" for="lib-res-title" style="margin-top:8px">' + t('Nomi') + '</label>\n' +
      '<input class="input" id="lib-res-title" type="text" placeholder="' + esc(t('Masalan: Grammar qo\'llanma')) + '" />\n' +
      '<label class="field-label" style="margin-top:8px">' + t('Fayllar') + '</label>\n' +
      libPickHTML('lib-res-files', t('Fayllarni tanlash'), '', t('Fayl tanlanmagan'), true) +
      '<p class="muted small" id="lib-res-hint">' + t('PDF, Word, Excel, PowerPoint, rasm, video va boshqa fayllar (bir nechtasini tanlash mumkin)') + '</p>\n' +
      '<div class="field-error" id="lib-res-error"></div>\n' +
      '<div class="modal-actions">\n' +
      '  <button type="button" class="btn btn-ghost" data-act="close-modal">' + t('Bekor qilish') + '</button>\n' +
      '  <button type="button" class="btn btn-primary" data-lib-act="save-resource">' + libIco('upload', 15) + ' ' + t('Yuklash') + '</button>\n' +
      '</div>'
    );
  }

  function libErrText(e) {
    var m = String((e && (e.message || e.error || e.details)) || e || 'xatolik');
    if (/could not find the table|does not exist|schema cache|PGRST205/i.test(m)) {
      m += " — Supabase'da supabase.sql 18-bo'limini Run qiling";
    } else if (/allow_download/i.test(m)) {
      m += " — Supabase'da supabase.sql faylidagi 'library_movies allow_download' qatorini Run qiling";
    } else if (/(null value in column .group_id.|23502)/i.test(m)) {
      /* Eski sahifa keshi yoki eski baza: guruh ixtiyoriy bo'lishi uchun
         supabase-telegram.sql dagi drop not null qatorlari kerak. */
      m += " — sahifani yangilang (Ctrl+Shift+R); yana chiqsa Supabase'da " +
        "supabase-telegram.sql faylini Run qiling";
    } else if (/Cloudflare R2/i.test(m)) {
      m += " — film fayllari faqat Cloudflare R2'ga yuboriladi; tarmoqni almashtirib qayta urinib ko'ring";
    }
    return m;
  }
  function libShowError(text) {
    var el = $('#lib-res-error') || $('#lib-movie-error') || $('#lib-del-error') || $('#lib-groups-error');
    if (el) { el.textContent = text; el.classList.add('show'); }
    else toast(text, 'error');
  }

  async function saveResource() {
    if (!isTeacher()) { toast("Ruxsat yo'q", 'error'); return; }
    var gsel = $('#lib-res-group');
    var tInp = $('#lib-res-title');
    var fInp = $('#lib-res-files');
    var gid = gsel ? gsel.value : '';
    var g = gid ? groupById(gid) : null;
    var gdb = g && g.dbId != null ? g.dbId : null;
    var files = fInp && fInp.files ? Array.prototype.slice.call(fInp.files) : [];
    var title = String((tInp && tInp.value) || '').trim();
    if (!files.length) { libShowError("Kamida bitta fayl tanlang"); return; }
    if (!title) title = files[0].name || 'Manba';
    var c = libClient();
    if (!c) { libShowError("Baza bilan aloqa yo'q"); return; }

    var btn = $('[data-lib-act="save-resource"]');
    var hint = $('#lib-res-hint');
    if (btn) btn.disabled = true;
    var uploaded = [];
    try {
      for (var i = 0; i < files.length; i++) {
        if (hint) hint.textContent = t('Yuklanmoqda') + ' ' + (i + 1) + '/' + files.length + '…';
        var up = await uploadFileToR2(files[i], 'library/' + (gdb == null ? 'guruhsiz' : gdb) + '/resources');
        uploaded.push({ url: up.url, type: libFileKind(files[i]), name: files[i].name || up.name || '', size: Number(files[i].size) || 0 });
      }
      var mode = await libStoreMode(c);
      var row;
      if (mode === 'kv') {
        var kid = libKvId('r');
        var rawRes = { id: kid, group_id: gdb, title: title, files: uploaded, created_at: new Date().toISOString() };
        await libKvPut(c, KV.res + kid, rawRes);
        row = mapResource(rawRes);
      } else {
        var res = await libInsertRow(c, 'library_resources', {
          group_id: gdb, title: title, files: uploaded
        });
        if (res.error) throw res.error;
        row = mapResource((res.data && res.data[0]) || { id: 'local' + Date.now(), group_id: gdb, title: title, files: uploaded });
      }
      writeList(KEYS.resources, [row].concat(resourcesAll().filter(function (x) { return x.id !== row.id; })));
      try { await notifyResourceAdded(row, uploaded.length); } catch (e) { /* xabar ixtiyoriy */ }
      closeModal();
      render();
      toast("Manba qo'shildi ✓");
    } catch (e) {
      await deleteCloudFiles(uploaded.map(function (u) { return u.url; }));
      if (hint) hint.textContent = t('PDF, Word, Excel, PowerPoint, rasm, video va boshqa fayllar');
      if (btn) btn.disabled = false;
      libShowError("Yuklab bo'lmadi: " + libErrText(e));
    }
  }

  /* ---------------- ustoz: film qo'shish ---------------- */
  /* Fayl tanlash: yashirin input + ko'rinadigan tugma (native input "oddiy matn"
     bo'lib ko'rinmasin, fayl nomi esa tanlanganda ko'rsatiladi) */
  function libPickHTML(id, btnText, accept, emptyText, multiple) {
    return '<div class="lib-pick">\n' +
      '<input class="hw-file-input" id="' + id + '" type="file"' + (accept ? ' accept="' + esc(accept) + '"' : '') + (multiple ? ' multiple' : '') + ' />\n' +
      '<label class="lib-pick-btn" for="' + id + '">' + libIco('upload', 15) + ' <span>' + esc(btnText) + '</span></label>\n' +
      '<div class="lib-pick-name" id="' + id + '-name">' + esc(emptyText) + '</div>\n' +
      '</div>';
  }
  function openMovieModal() {
    if (!isTeacher()) { toast("Ruxsat yo'q", 'error'); return; }
    var groups = tutoringGroups();
    openModal(
      '<div class="modal-head">\n' +
      '  <h3>' + libIco('film', 17) + ' ' + t("Film qo'shish") + '</h3>\n' +
      '  <button type="button" class="icon-btn" data-act="close-modal" aria-label="' + esc(t('Yopish')) + '">✕</button>\n' +
      '</div>\n' +
      '<label class="field-label" for="lib-movie-group">' + t('Guruh (ixtiyoriy)') + '</label>\n' +
      '<select class="input" id="lib-movie-group">' + groups.map(function (g) {
        return '<option value="' + esc(g.id) + '">' + esc(g.name) + '</option>';
      }).join('') + '<option value="">' + t('Guruh tanlanmagan') + '</option></select>\n' +
      '<label class="field-label" for="lib-movie-title" style="margin-top:8px">' + t('Film nomi (ixtiyoriy)') + '</label>\n' +
      '<input class="input" id="lib-movie-title" type="text" placeholder="' + esc(t('Masalan: The Pursuit of Happyness')) + '" />\n' +
      '<label class="field-label" style="margin-top:8px">' + t('Video manbasi') + '</label>\n' +
      '<div class="lib-src-tabs" role="tablist">\n' +
      '  <button type="button" class="lib-src-tab on" data-lib-act="movie-src" data-src="file" role="tab">' + libIco('upload', 15) + ' ' + t('Fayl yuklash') + '</button>\n' +
      '  <button type="button" class="lib-src-tab" data-lib-act="movie-src" data-src="link" role="tab">' + libIco('link', 15) + ' ' + t("Link qo'shish") + '</button>\n' +
      '</div>\n' +
      '<div id="lib-movie-file-wrap">\n' +
      libPickHTML('lib-movie-file', t('Video faylni tanlash'), 'video/*,.mp4,.mkv,.mov,.avi,.webm,.m4v,.3gp,.wmv', t('Fayl tanlanmagan')) +
      '<p class="muted small">' + t('3 GB gacha video yuklash mumkin') + '</p>\n' +
      '</div>\n' +
      '<div id="lib-movie-link-wrap" hidden>\n' +
      '  <input class="input" id="lib-movie-link" type="url" inputmode="url" autocomplete="off" placeholder="https://t.me/...?start=m_..." />\n' +
      '  <p class="muted small">' + t("Havola o'quvchilarga ko'rinmaydi — film sayt ichida ochiladi") + '</p>\n' +
      '  <label class="field-label" style="margin-top:8px">' + t('Film rasmi (poster)') + '</label>\n' +
      libPickHTML('lib-movie-poster', t('Rasm tanlash'), 'image/*', t('Fayl tanlanmagan')) +
      '  <p class="muted small">' + t("Rasm pastida o'quvchiga faqat «Kinoni tomosha qilish» tugmasi ko'rinadi") + '</p>\n' +
      '</div>\n' +
      '<label class="field-label" style="margin-top:8px">' + t('Subtitr fayli (ixtiyoriy)') + '</label>\n' +
      libPickHTML('lib-movie-subs', t('Subtitr faylini tanlash (.vtt / .srt)'), '.vtt,.srt,text/vtt,text/plain', t('Fayl tanlanmagan')) +
      '<p class="muted small" id="lib-movie-hint">' + t('Subtitr yuklanmasa, o\'quvchi yoqqanda avtomatik tayyorlanadi') + '</p>\n' +
      '<div class="field-error" id="lib-movie-error"></div>\n' +
      '<div class="modal-actions">\n' +
      '  <button type="button" class="btn btn-ghost" data-act="close-modal">' + t('Bekor qilish') + '</button>\n' +
      '  <button type="button" class="btn btn-primary" data-lib-act="save-movie">' + libIco('upload', 15) + ' ' + t('Yuklash') + '</button>\n' +
      '</div>'
    );
  }

  /* Video manbasi: fayl yoki tashqi havola */
  function setMovieSrc(mode) {
    var isLink = mode === 'link';
    var fw = $('#lib-movie-file-wrap');
    var lw = $('#lib-movie-link-wrap');
    if (fw) fw.hidden = isLink;
    if (lw) lw.hidden = !isLink;
    var tabs = document.querySelectorAll('[data-lib-act="movie-src"]');
    Array.prototype.forEach.call(tabs, function (b) {
      b.classList.toggle('on', (b.getAttribute('data-src') || 'file') === mode);
    });
  }

  /* Faylni matn sifatida o'qish: FileReader (brauzer + jsdom) yoki Blob.text() */
  function readFileText(file) {
    return new Promise(function (resolve, reject) {
      try {
        if (typeof FileReader === 'function') {
          var fr = new FileReader();
          fr.onload = function () { resolve(String(fr.result == null ? '' : fr.result)); };
          fr.onerror = function () { reject((fr && fr.error) || new Error("faylni o'qib bo'lmadi")); };
          fr.readAsText(file);
        } else if (file && typeof file.text === 'function') {
          file.text().then(resolve, reject);
        } else {
          reject(new Error("faylni o'qib bo'lmadi"));
        }
      } catch (e) { reject(e); }
    });
  }

  async function saveMovie(force) {
    if (!isTeacher()) { toast("Ruxsat yo'q", 'error'); return; }
    var gsel = $('#lib-movie-group');
    var tInp = $('#lib-movie-title');
    var vInp = $('#lib-movie-file');
    var sInp = $('#lib-movie-subs');
    var gid = gsel ? gsel.value : '';
    var g = gid ? groupById(gid) : null;
    var gdb = g && g.dbId != null ? g.dbId : null;
    var video = vInp && vInp.files ? vInp.files[0] : null;
    var subFile = sInp && sInp.files ? sInp.files[0] : null;
    var title = String((tInp && tInp.value) || '').trim();
    var linkWrap = $('#lib-movie-link-wrap');
    var linkMode = !!(linkWrap && !linkWrap.hidden);
    var linkInp = $('#lib-movie-link');
    var linkUrl = String((linkInp && linkInp.value) || '').trim();
    var pInp = $('#lib-movie-poster');
    var posterFile = pInp && pInp.files ? pInp.files[0] : null;
    if (linkMode) {
      if (!/^https?:\/\/\S+$/i.test(linkUrl)) { libShowError("To'g'ri havola kiriting (https://...)"); return; }
      if (!title) title = 'Film';
      /* Bot havolasida start=m_<token> bo'lmasa o'quvchi kinoni ocholmaydi —
         saqlashdan oldin ogohlantiramiz (baribir saqlash mumkin). */
      if (!force && isTgHost(linkUrl) && !movieIsTelegram({ videoUrl: linkUrl })) {
        libShowError("⚠️ Bu havolada start=m_... qismi yo'q — o'quvchi kinoni botda ocholmaydi.");
        toastAction("⚠️ Telegram havolasi noto'g'ri: start=m_... qismi yo'q. Baribir saqlansinmi?",
          t('Baribir saqlash'), function () { saveMovie(true); });
        return;
      }
    } else {
      if (!video) { libShowError("Video faylni tanlang"); return; }
      if (!/^video\//i.test(String(video.type || '')) && !/\.(mp4|mkv|mov|avi|webm|m4v|3gp|wmv)$/i.test(video.name || '')) {
        libShowError("Faqat video fayl yuklash mumkin"); return;
      }
      if (Number(video.size) > MOVIE_MAX_BYTES) {
        libShowError("Fayl hajmi 3 GB dan oshmasligi kerak: " + fmtFileSize(video.size)); return;
      }
      if (!title) title = String(video.name || '').replace(/\.[a-z0-9]{1,8}$/i, '') || 'Film';
    }
    var c = libClient();
    if (!c) { libShowError("Baza bilan aloqa yo'q"); return; }

    var btn = $('[data-lib-act="save-movie"]');
    var hint = $('#lib-movie-hint');
    if (btn) btn.disabled = true;
    var videoUp = null;
    var cues = [];
    try {
      if (subFile) {
        var subText = await readFileText(subFile);
        var parsed = libParseCues(subText);
        if (!parsed.ok) throw new Error("Subtitr fayli noto'g'ri (VTT yoki SRT kerak)");
        cues = parsed.cues;
      }
      if (!linkMode) {
        if (hint) hint.textContent = t('Video yuklanmoqda…');
        /* Film faqat Cloudflare R2'ga yuklanadi (Supabase Storage'ga emas).
           Katta fayl bo'laklarga bo'linib yuboriladi (3 GB gacha). */
        videoUp = await uploadFileToR2Big(video, 'library/' + (gdb == null ? 'guruhsiz' : gdb) + '/movies', function (f) {
          if (hint) hint.textContent = t('Video yuklanmoqda…') + ' ' + Math.round(f * 100) + '%';
        });
      }
      var movieUrl = linkMode ? linkUrl : String((videoUp && videoUp.url) || '');
      var movieName = linkMode ? '' : String(video.name || '');
      /* Poster ixtiyoriy: yuklanmasa film baribir saqlanadi */
      var posterUrl = '';
      if (posterFile) {
        try {
          var pUp = await uploadFileToR2(posterFile, 'library/' + (gdb == null ? 'guruhsiz' : gdb) + '/posters');
          posterUrl = String((pUp && pUp.url) || '');
        } catch (ePoster) { posterUrl = ''; }
      }

      var mode = await libStoreMode(c);
      var row;
      if (mode === 'kv') {
        var mid = libKvId('m');
        var rawMov = {
          id: mid, group_id: gdb, title: title,
          video_url: movieUrl, video_name: movieName,
          poster_url: posterUrl,
          allow_download: false,
          created_at: new Date().toISOString()
        };
        await libKvPut(c, KV.mov + mid, rawMov);
        row = mapMovie(rawMov);
      } else {
        var newRow = {
          group_id: gdb,
          title: title,
          video_url: movieUrl,
          video_name: movieName,
          poster_url: posterUrl
        };
        var res = await libInsertRow(c, 'library_movies', newRow);
        /* poster_url ustuni hali qo'shilmagan bo'lsa (supabase-telegram.sql) — postersiz saqlanadi */
        if (res.error && /poster_url|PGRST204/i.test(String((res.error && res.error.message) || res.error))) {
          delete newRow.poster_url;
          res = await libInsertRow(c, 'library_movies', newRow);
        }
        if (res.error) throw res.error;
        row = mapMovie((res.data && res.data[0]) || { id: 'local' + Date.now(), group_id: gdb, title: title, video_url: movieUrl });
      }
      writeList(KEYS.movies, [row].concat(moviesAll().filter(function (x) { return x.id !== row.id; })));

      if (cues.length && row.dbId != null) {
        if (mode === 'kv') {
          await libKvDelete(c, KV.cue + row.dbId + '_*');
          await libKvPut(c, KV.cue + row.dbId + '_ready_manual',
            { lang: 'manual', cues: cues, updated_at: new Date().toISOString() });
          writeList(KEYS.cues, cuesMetaAll().filter(function (x) { return String(x.movieDbId) !== String(row.dbId); })
            .concat([mapCueMeta({ id: 'k' + row.dbId, movie_id: row.dbId, lang: 'manual', status: 'ready' })]));
        } else {
          var cRes = await libInsertRow(c, 'library_movie_cues', {
            movie_id: row.dbId, lang: 'manual', status: 'ready', cues: cues
          });
          if (!cRes.error) {
            writeList(KEYS.cues, cuesMetaAll().concat([mapCueMeta(cRes.data[0])]));
          } else {
            /* Subtitr saqlanmasa "subtitle tugmasi bosilganda hech narsa chiqmaydi" bo'lib qolmasin */
            toast(t('Film yuklandi, lekin subtitr saqlanmadi: ') + libErrText(cRes.error), 'error');
          }
        }
      }
      try { await notifyMovieAdded(row); } catch (e) { /* xabar ixtiyoriy */ }
      closeModal();
      render();
      toast("Film qo'shildi ✓");
    } catch (e) {
      if (videoUp) await deleteCloudFiles([videoUp.url]);
      if (hint) hint.textContent = t('Subtitr yuklanmasa, o\'quvchi yoqqanda avtomatik tayyorlanadi');
      if (btn) btn.disabled = false;
      libShowError("Yuklab bo'lmadi: " + libErrText(e));
    }
  }

  /* ---------------- ustoz: manba/filmni tahrirlash ---------------- */
  function openEditModal(kind, id) {
    if (!isTeacher()) { toast("Ruxsat yo'q", 'error'); return; }
    var list = kind === 'movie' ? moviesAll() : resourcesAll();
    var row = list.filter(function (x) { return x.id === id; })[0];
    if (!row) return;
    var cur = shareGroupIds(shareRows(kind, row));
    var groups = tutoringGroups();
    openModal(
      '<div class="modal-head">\n' +
      '  <h3>' + libIco('edit', 17) + ' ' + t('Tahrirlash') + '</h3>\n' +
      '  <button type="button" class="icon-btn" data-act="close-modal" aria-label="' + esc(t('Yopish')) + '">✕</button>\n' +
      '</div>\n' +
      '<label class="field-label" for="lib-edit-title">' + t(kind === 'movie' ? 'Film nomi' : 'Nomi') + '</label>\n' +
      '<input class="input" id="lib-edit-title" type="text" value="' + esc(row.title) + '" />\n' +
      (kind === 'movie'
        ? '<label class="field-label" style="margin-top:8px">' + t('Film rasmi (poster)') + '</label>\n' +
          (row.posterUrl
            ? '<div class="lib-poster lib-poster-thumb"><img src="' + esc(row.posterUrl) + '" alt="" loading="lazy" referrerpolicy="no-referrer" /></div>\n'
            : '') +
          libPickHTML('lib-edit-poster', t('Rasm tanlash'), 'image/*', t('Fayl tanlanmagan')) +
          '<p class="muted small">' + t("Rasm o'quvchiga «Kinoni tomosha qilish» tugmasi ustida ko'rinadi") + '</p>\n' +
          '<label class="field-label" style="margin-top:8px">' + t('Video havolasi (link)') + '</label>\n' +
          '<input class="input" id="lib-edit-link" type="url" inputmode="url" autocomplete="off" placeholder="https://..." value="' + esc(movieIsLink(row) ? row.videoUrl : '') + '" />\n' +
          '<p class="muted small">' + t("Havola kiritilsa film shu linkdan ochiladi va o'quvchiga ko'rinmaydi. Bo'sh qoldirilsa manba o'zgarmaydi.") + '</p>\n' +
          '<div class="switch-row">\n' +
          '  <span class="switch-row-label">' + libIco('download', 16) + ' ' + t('Yuklab olishga ruxsat') + '</span>\n' +
          '  <button type="button" class="switch' + (row.allowDownload ? ' on' : '') + '" id="lib-edit-download"\n' +
          '          data-lib-act="movie-dl-toggle" role="switch" aria-checked="' + (row.allowDownload ? 'true' : 'false') + '"\n' +
          '          aria-label="' + esc(t('Yuklab olishga ruxsat')) + '"></button>\n' +
          '</div>\n' +
          '<p class="muted small">' + t("O'chirilgan bo'lsa o'quvchilar filmni yuklab ololmaydi") + '</p>\n'
        : '<label class="field-label" style="margin-top:8px">' + t('Fayllar') + '</label>\n' +
          '<div class="lib-file-list" id="lib-edit-files-list">' + (row.files || []).map(editFileRowHTML).join('') + '</div>\n' +
          libPickHTML('lib-edit-files', t("Yangi fayl qo'shish"), '', t('Fayl tanlanmagan'), true) +
          '<p class="muted small">' + t("Yangi fayl tanlansa mavjud fayllarga qo'shiladi. Keraksiz faylni olib tashlash uchun yonidagi tugmani bosing") + '</p>\n') +
      '<label class="field-label" style="margin-top:8px">' + t('Guruhlar') + '</label>\n' +
      '<div class="lib-group-list" id="lib-groups-form">' + groups.map(function (g) {
        var checked = cur.indexOf(String(g.id)) >= 0;
        return '<label class="lib-group-opt"><input type="checkbox" value="' + esc(g.id) + '"' + (checked ? ' checked' : '') + ' /> ' +
          '<span class="lib-group-opt-name">' + esc(g.name) + '</span>' +
          '<span class="muted small">' + groupStudents(g.id).length + ' ' + t("o'quvchi") + '</span></label>';
      }).join('') + '</div>\n' +
      '<p class="muted small">' + t("Guruh tanlanmasa ham ma'lumot saqlanadi — guruhni keyin ham biriktirish mumkin") + '</p>\n' +
      '<div class="field-error" id="lib-groups-error"></div>\n' +
      '<div class="modal-actions">\n' +
      '  <button type="button" class="btn btn-ghost" data-act="close-modal">' + t('Bekor qilish') + '</button>\n' +
      '  <button type="button" class="btn btn-primary" data-lib-act="save-edit" data-kind="' + esc(kind) + '" data-id="' + esc(row.id) + '">' + libIco('checkCircle', 15) + ' ' + t('Saqlash') + '</button>\n' +
      '</div>'
    );
  }

  /* Nomi o'zgarsa barcha guruh nusxalarida bir xil saqlanadi */
  async function renameShare(kind, row, title) {
    var rows = shareRows(kind, row);
    var c = libClient();
    if (!c) throw new Error("Baza bilan aloqa yo'q");
    var mode = await libStoreMode(c);
    var table = kind === 'movie' ? 'library_movies' : 'library_resources';
    for (var i = 0; i < rows.length; i++) {
      var r = rows[i];
      if (r.dbId == null) continue;
      if (mode === 'kv') {
        var key = (kind === 'movie' ? KV.mov : KV.res) + r.dbId;
        var raw = (await libKvGet(c, key)) || { id: key.slice(4), group_id: r.groupId, created_at: r.createdAt };
        raw.title = title;
        if (kind === 'movie') {
          raw.video_url = raw.video_url || r.videoUrl;
          raw.video_name = raw.video_name || r.videoName || '';
        } else {
          raw.files = raw.files || r.files || [];
        }
        await libKvPut(c, key, raw);
      } else {
        var res = await c.from(table).update({ title: title }).eq('id', r.dbId);
        if (res && res.error) throw res.error;
      }
    }
    var ids = {};
    rows.forEach(function (x) { ids[x.id] = 1; });
    var all = (kind === 'movie' ? moviesAll() : resourcesAll()).map(function (x) {
      if (!ids[x.id]) return x;
      var nx = {};
      for (var k in x) nx[k] = x[k];
      nx.title = title;
      return nx;
    });
    writeList(kind === 'movie' ? KEYS.movies : KEYS.resources, all);
  }

  /* Filmni yuklab olishga ruxsat — barcha guruh nusxalariga bir xil yoziladi */
  async function setMovieDownload(row, allowed) {
    var rows = shareRows('movie', row);
    var c = libClient();
    if (!c) throw new Error("Baza bilan aloqa yo'q");
    var mode = await libStoreMode(c);
    for (var i = 0; i < rows.length; i++) {
      var r = rows[i];
      if (r.dbId == null) continue;
      if (mode === 'kv') {
        var key = KV.mov + r.dbId;
        var raw = (await libKvGet(c, key)) || {
          id: r.dbId, group_id: groupDbId(r.groupId), title: r.title,
          video_url: r.videoUrl, video_name: r.videoName || '', created_at: r.createdAt
        };
        raw.allow_download = !!allowed;
        await libKvPut(c, key, raw);
      } else {
        var res = await c.from('library_movies').update({ allow_download: !!allowed }).eq('id', r.dbId);
        if (res && res.error) throw res.error;
      }
    }
    var ids = {};
    rows.forEach(function (x) { ids[x.id] = 1; });
    writeList(KEYS.movies, moviesAll().map(function (x) {
      if (!ids[x.id]) return x;
      var nx = {};
      for (var k in x) nx[k] = x[k];
      nx.allowDownload = !!allowed;
      return nx;
    }));
  }

  /* Film manbasi (link) — barcha guruh nusxalariga bir xil yoziladi */
  async function setMovieLink(row, url) {
    var rows = shareRows('movie', row);
    var c = libClient();
    if (!c) throw new Error("Baza bilan aloqa yo'q");
    var mode = await libStoreMode(c);
    var link = String(url || '').trim();
    if (!link) throw new Error("Havola bo'sh");
    for (var i = 0; i < rows.length; i++) {
      var r = rows[i];
      if (r.dbId == null) continue;
      if (mode === 'kv') {
        var key = KV.mov + r.dbId;
        var raw = (await libKvGet(c, key)) || {
          id: r.dbId, group_id: groupDbId(r.groupId), title: r.title,
          video_url: r.videoUrl, video_name: r.videoName || '', created_at: r.createdAt
        };
        raw.video_url = link;
        raw.video_name = '';
        raw.allow_download = false;
        await libKvPut(c, key, raw);
      } else {
        var res = await c.from('library_movies').update({ video_url: link, video_name: '' }).eq('id', r.dbId);
        if (res && res.error) throw res.error;
      }
    }
    var ids = {};
    rows.forEach(function (x) { ids[x.id] = 1; });
    writeList(KEYS.movies, moviesAll().map(function (x) {
      if (!ids[x.id]) return x;
      var nx = {};
      for (var k in x) nx[k] = x[k];
      nx.videoUrl = link;
      nx.videoName = '';
      nx.allowDownload = false;
      return nx;
    }));
  }

  /* Film rasmi (poster) — barcha guruh nusxalariga bir xil yoziladi */
  async function setMoviePoster(row, url) {
    var rows = shareRows('movie', row);
    var c = libClient();
    if (!c) throw new Error("Baza bilan aloqa yo'q");
    var mode = await libStoreMode(c);
    var poster = String(url || '');
    for (var i = 0; i < rows.length; i++) {
      var r = rows[i];
      if (r.dbId == null) continue;
      if (mode === 'kv') {
        var key = KV.mov + r.dbId;
        var raw = (await libKvGet(c, key)) || {
          id: r.dbId, group_id: groupDbId(r.groupId), title: r.title,
          video_url: r.videoUrl, video_name: r.videoName || '', created_at: r.createdAt
        };
        raw.poster_url = poster;
        await libKvPut(c, key, raw);
      } else {
        var res = await c.from('library_movies').update({ poster_url: poster }).eq('id', r.dbId);
        if (res && res.error) throw res.error;
      }
    }
    var ids = {};
    rows.forEach(function (x) { ids[x.id] = 1; });
    writeList(KEYS.movies, moviesAll().map(function (x) {
      if (!ids[x.id]) return x;
      var nx = {};
      for (var k in x) nx[k] = x[k];
      nx.posterUrl = poster;
      return nx;
    }));
  }

  /* Manba fayllari — barcha guruh nusxalariga bir xil yoziladi */
  async function setResourceFiles(rows, files) {
    var c = libClient();
    if (!c) throw new Error("Baza bilan aloqa yo'q");
    var mode = await libStoreMode(c);
    var next = Array.isArray(files) ? files : [];
    for (var i = 0; i < rows.length; i++) {
      var r = rows[i];
      if (r.dbId == null) continue;
      if (mode === 'kv') {
        var key = KV.res + r.dbId;
        var raw = (await libKvGet(c, key)) || { id: r.dbId, group_id: groupDbId(r.groupId), title: r.title, created_at: r.createdAt };
        raw.files = next;
        await libKvPut(c, key, raw);
      } else {
        var res = await c.from('library_resources').update({ files: next }).eq('id', r.dbId);
        if (res && res.error) throw res.error;
      }
    }
    var ids = {};
    rows.forEach(function (x) { ids[x.id] = 1; });
    writeList(KEYS.resources, resourcesAll().map(function (x) {
      if (!ids[x.id]) return x;
      var nx = {};
      for (var k in x) nx[k] = x[k];
      nx.files = next;
      return nx;
    }));
  }

  async function saveEdit(kind, id) {
    if (!isTeacher()) { toast("Ruxsat yo'q", 'error'); return; }
    var row = (kind === 'movie' ? moviesAll() : resourcesAll()).filter(function (x) { return x.id === id; })[0];
    if (!row) return;
    var shareList = shareRows(kind, row);
    var titleInp = $('#lib-edit-title');
    var title = String((titleInp && titleInp.value) || '').trim();
    if (!title) { libShowError("Nomi bo'sh bo'lmasin"); return; }
    var linkInp = kind === 'movie' ? $('#lib-edit-link') : null;
    var newLink = String((linkInp && linkInp.value) || '').trim();
    var posterInp = kind === 'movie' ? $('#lib-edit-poster') : null;
    var posterFile = posterInp && posterInp.files ? posterInp.files[0] : null;
    if (linkInp && newLink && !/^https?:\/\/\S+$/i.test(newLink)) {
      libShowError("To'g'ri havola kiriting (https://...)"); return;
    }
    var linkChanged = !!linkInp && !!newLink && newLink !== String(row.videoUrl || '');
    var checked = [];
    var form = $('#lib-groups-form');
    if (form) {
      Array.prototype.forEach.call(form.querySelectorAll('input[type="checkbox"]'), function (box) {
        if (box.checked) checked.push(box.value);
      });
    }
    var cur = shareGroupIds(shareRows(kind, row)).slice().sort().join(',');
    var next = checked.slice().sort().join(',');
    var btn = $('[data-lib-act="save-edit"]');
    if (btn) btn.disabled = true;
    var dlBtn = $('#lib-edit-download');
    var dlAllowed = !!(dlBtn && dlBtn.classList.contains('on'));
    var dlChanged = kind === 'movie' && !!dlBtn && dlAllowed !== !!row.allowDownload;
    var filesInp = kind === 'resource' ? $('#lib-edit-files') : null;
    var addFiles = filesInp && filesInp.files ? Array.prototype.slice.call(filesInp.files) : [];
    var removedUrls = [];
    var filesBox = $('#lib-edit-files-list');
    if (filesBox) {
      Array.prototype.forEach.call(filesBox.querySelectorAll('.lib-file-row.is-removed'), function (el) {
        var u = el.getAttribute('data-url');
        if (u) removedUrls.push(String(u));
      });
    }
    try {
      if (title !== row.title) await renameShare(kind, row, title);
      if (kind === 'resource' && (addFiles.length || removedUrls.length)) {
        var keepFiles = (row.files || []).filter(function (f) { return removedUrls.indexOf(String(f.url)) < 0; });
        var addedFiles = [];
        if (addFiles.length) {
          var gdbF = groupDbId((shareList[0] || row).groupId);
          var dirF = 'library/' + (gdbF == null ? 'guruhsiz' : gdbF) + '/resources';
          for (var fi = 0; fi < addFiles.length; fi++) {
            var upF = await uploadFileToR2(addFiles[fi], dirF);
            addedFiles.push({ url: upF.url, type: libFileKind(addFiles[fi]), name: addFiles[fi].name || upF.name || '', size: Number(addFiles[fi].size) || 0 });
          }
        }
        if (!keepFiles.length && !addedFiles.length) {
          if (btn) btn.disabled = false;
          libShowError("Kamida bitta fayl qolsin");
          return;
        }
        await setResourceFiles(shareList, keepFiles.concat(addedFiles));
        if (removedUrls.length) { try { await deleteCloudFiles(removedUrls); } catch (eDel) { /* fayl xotirada qoladi */ } }
      }
      if (linkChanged) await setMovieLink(row, newLink);
      if (dlChanged) await setMovieDownload(row, dlAllowed);
      if (kind === 'movie' && posterFile) {
        var firstRow = shareRows('movie', row)[0] || row;
        var gdbP = groupDbId(firstRow.groupId);
        try {
          var pUp2 = await uploadFileToR2(posterFile, 'library/' + (gdbP == null ? '0' : gdbP) + '/posters');
          if (pUp2 && pUp2.url) await setMoviePoster(row, pUp2.url);
        } catch (eP) { /* poster ixtiyoriy */ }
      }
    } catch (e) {
      if (btn) btn.disabled = false;
      libShowError("Saqlab bo'lmadi: " + libErrText(e));
      return;
    }
    if (cur === next) { closeModal(); render(); toast('Saqlandi ✓'); return; }
    if (btn) btn.disabled = false;
    await saveGroups(kind, id, checked);
  }

  /* ---------------- ustoz: guruhlarni keyin qo'shish ---------------- */
  function openGroupsModal(kind, id) {
    if (!isTeacher()) { toast("Ruxsat yo'q", 'error'); return; }
    var list = kind === 'movie' ? moviesAll() : resourcesAll();
    var row = list.filter(function (x) { return x.id === id; })[0];
    if (!row) return;
    var rows = shareRows(kind, row);
    var cur = shareGroupIds(rows);
    var groups = tutoringGroups();
    if (!groups.length) { toast("Repititorlik guruhi topilmadi", 'error'); return; }
    openModal(
      '<div class="modal-head">\n' +
      '  <h3>' + libIco('groups', 17) + ' ' + t(kind === 'movie' ? "Film guruhlari" : "Manba guruhlari") + '</h3>\n' +
      '  <button type="button" class="icon-btn" data-act="close-modal" aria-label="' + esc(t('Yopish')) + '">✕</button>\n' +
      '</div>\n' +
      '<p class="muted small">' + t("Guruhlarni tanlang — qo'shilgan yangi guruhlarga fayllar va xabar yuboriladi") + '</p>\n' +
      '<div class="lib-group-list" id="lib-groups-form">' + groups.map(function (g) {
        var checked = cur.indexOf(String(g.id)) >= 0;
        return '<label class="lib-group-opt"><input type="checkbox" value="' + esc(g.id) + '"' + (checked ? ' checked' : '') + ' /> ' +
          '<span class="lib-group-opt-name">' + esc(g.name) + '</span>' +
          '<span class="muted small">' + groupStudents(g.id).length + ' ' + t("o'quvchi") + '</span></label>';
      }).join('') + '</div>\n' +
      '<div class="field-error" id="lib-groups-error"></div>\n' +
      '<div class="modal-actions">\n' +
      '  <button type="button" class="btn btn-ghost" data-act="close-modal">' + t('Bekor qilish') + '</button>\n' +
      '  <button type="button" class="btn btn-primary" data-lib-act="save-groups" data-kind="' + esc(kind) + '" data-id="' + esc(id) + '">' + libIco('checkCircle', 15) + ' ' + t('Saqlash') + '</button>\n' +
      '</div>'
    );
  }

  /* Qo'shimcha guruh uchun bazada nusxa qator yozadi (fayl/video havolalari bir xil) */
  async function insertShareRow(c, mode, kind, gdb, src) {
    var nowIso = src.createdAt || new Date().toISOString();
    if (kind === 'movie') {
      if (mode === 'kv') {
        var mid = libKvId('m');
        var rawM = { id: mid, group_id: gdb, title: src.title, video_url: src.videoUrl,
          video_name: src.videoName || '', poster_url: src.posterUrl || '',
          allow_download: !!src.allowDownload, created_at: nowIso };
        await libKvPut(c, KV.mov + mid, rawM);
        return mapMovie(rawM);
      }
      var movieIns = {
        group_id: gdb, title: src.title, video_url: src.videoUrl,
        video_name: src.videoName || '', created_at: nowIso
      };
      /* ustun eski bazada bo'lmasa ham nusxa yozilaveradi */
      if (src.allowDownload) movieIns.allow_download = true;
      /* Poster ham nusxaga ko'chadi — aks holda yangi guruh o'quvchilarida
         rasm ko'rinmay qoladi. */
      if (src.posterUrl) movieIns.poster_url = src.posterUrl;
      var mres = await libInsertRow(c, 'library_movies', movieIns);
      if (mres.error && movieIns.poster_url && /poster_url|PGRST204/i.test(String(mres.error.message || mres.error))) {
        delete movieIns.poster_url;
        mres = await libInsertRow(c, 'library_movies', movieIns);
      }
      if (mres.error) throw mres.error;
      var movie = mapMovie((mres.data && mres.data[0]) || { id: 'local' + Date.now(), group_id: gdb,
        title: src.title, video_url: src.videoUrl, video_name: src.videoName || '', created_at: nowIso });
      if (!movie.createdAt) movie.createdAt = nowIso;
      return movie;
    }
    if (mode === 'kv') {
      var rid = libKvId('r');
      var rawR = { id: rid, group_id: gdb, title: src.title, files: src.files || [], created_at: nowIso };
      await libKvPut(c, KV.res + rid, rawR);
      return mapResource(rawR);
    }
    var rres = await libInsertRow(c, 'library_resources', {
      group_id: gdb, title: src.title, files: src.files || [], created_at: nowIso
    });
    if (rres.error) throw rres.error;
    var resRow = mapResource((rres.data && rres.data[0]) || { id: 'local' + Date.now(), group_id: gdb,
      title: src.title, files: src.files || [], created_at: nowIso });
    if (!resRow.createdAt) resRow.createdAt = nowIso;
    return resRow;
  }

  /* Film nusxasiga subtitrni ham ko'chirish */
  async function copyMovieCues(c, mode, fromDbId, toDbId) {
    if (fromDbId == null || toDbId == null) return;
    try {
      if (mode === 'kv') {
        var info = await fetchCues(fromDbId);
        if (!info || !info.cues || !info.cues.length) return;
        var st = info.status || 'ready';
        var lang = info.lang || 'auto';
        await libKvPut(c, KV.cue + toDbId + '_' + st + '_' + lang,
          { lang: lang, cues: info.cues, updated_at: new Date().toISOString() });
        writeList(KEYS.cues, cuesMetaAll().concat([mapCueMeta({ id: 'k' + toDbId, movie_id: toDbId, lang: lang, status: st })]));
        return;
      }
      var got = await c.from('library_movie_cues').select('*').eq('movie_id', fromDbId).limit(1);
      if (got.error || !got.data || !got.data[0]) return;
      var src = got.data[0];
      var ins = await libInsertRow(c, 'library_movie_cues', {
        movie_id: toDbId, lang: src.lang || '', status: src.status || 'ready', cues: src.cues || []
      });
      if (!ins.error && ins.data && ins.data[0]) writeList(KEYS.cues, cuesMetaAll().concat([mapCueMeta(ins.data[0])]));
    } catch (e) { /* subtitr ko'chirilmasa ham film ko'rinadi */ }
  }

  async function deleteRowOnly(c, kind, row) {
    if (!c || !row || row.dbId == null) return;
    var mode = await libStoreMode(c);
    if (mode === 'kv') {
      await libKvDelete(c, (kind === 'movie' ? KV.mov : KV.res) + row.dbId);
      return;
    }
    var res = await c.from(kind === 'movie' ? 'library_movies' : 'library_resources').delete().eq('id', row.dbId);
    if (res && res.error) throw res.error;
  }
  function removeLocalRow(kind, id) {
    if (kind === 'movie') writeList(KEYS.movies, moviesAll().filter(function (x) { return x.id !== id; }));
    else writeList(KEYS.resources, resourcesAll().filter(function (x) { return x.id !== id; }));
  }

  /* Guruh bulutga yozilishi (dbId olishi) uchun qisqa kutish */
  async function waitGroupDbId(gid, tries) {
    var n = Number(tries) || 25;
    for (var i = 0; i < n; i++) {
      var g = groupById(gid);
      if (g && g.dbId != null) return g.dbId;
      await new Promise(function (r) { setTimeout(r, 100); });
    }
    return null;
  }

  /* Guruhsiz saqlash: bitta nusxa qoladi, group_id null bo'ladi */
  async function clearShareGroups(c, mode, kind, rows) {
    var keep = rows[0];
    for (var i = 1; i < rows.length; i++) {
      await deleteRowOnly(c, kind, rows[i]);
      removeLocalRow(kind, rows[i].id);
    }
    if (!keep || keep.dbId == null) return;
    if (mode === 'kv') {
      var key = (kind === 'movie' ? KV.mov : KV.res) + keep.dbId;
      var raw = (await libKvGet(c, key)) || {};
      raw.group_id = null;
      await libKvPut(c, key, raw);
    } else {
      var res = await c.from(kind === 'movie' ? 'library_movies' : 'library_resources')
        .update({ group_id: null }).eq('id', keep.dbId);
      if (res && res.error) throw res.error;
    }
    var list = kind === 'movie' ? moviesAll() : resourcesAll();
    writeList(kind === 'movie' ? KEYS.movies : KEYS.resources, list.map(function (x) {
      if (String(x.id) !== String(keep.id)) return x;
      var nx = {};
      for (var k in x) nx[k] = x[k];
      nx.groupId = '';
      return nx;
    }));
  }

  /* Guruhlarni saqlash: yangi guruhlarga nusxa yoziladi va xabar yuboriladi,
     olib tashlangan guruhlarning nusxalari o'chiriladi. */
  async function saveGroups(kind, id, wanted) {
    if (!isTeacher()) { toast("Ruxsat yo'q", 'error'); return; }
    var list = kind === 'movie' ? moviesAll() : resourcesAll();
    var row = list.filter(function (x) { return x.id === id; })[0];
    if (!row) return;
    var rows = shareRows(kind, row);
    var cur = shareGroupIds(rows);
    var allowed = tutoringGroups().map(function (g) { return String(g.id); });
    var next = allowed.filter(function (gid) { return (wanted || []).map(String).indexOf(gid) >= 0; });
    if (!next.length) {
      /* Hech qanday guruh tanlanmasa — ma'lumot o'chmaydi, guruhsiz saqlanadi */
      if (!cur.length) { closeModal(); return; }
      var c0 = libClient();
      if (!c0) { libShowError("Baza bilan aloqa yo'q"); return; }
      var b0 = $('[data-lib-act="save-groups"]');
      if (b0) b0.disabled = true;
      try {
        var mode0 = await libStoreMode(c0);
        await clearShareGroups(c0, mode0, kind, rows);
        closeModal();
        render();
        toast("Guruhsiz saqlandi ✓");
      } catch (e) {
        if (b0) b0.disabled = false;
        libShowError("Saqlab bo'lmadi: " + libErrText(e));
      }
      return;
    }
    var add = next.filter(function (gid) { return cur.indexOf(gid) < 0; });
    var remove = cur.filter(function (gid) { return next.indexOf(gid) < 0; });
    if (!add.length && !remove.length) { closeModal(); return; }
    var c = libClient();
    if (!c) { libShowError("Baza bilan aloqa yo'q"); return; }
    var btn = $('[data-lib-act="save-groups"]');
    if (btn) btn.disabled = true;
    try {
      var mode = await libStoreMode(c);
      var added = [];
      var addDb = [];
      for (var p = 0; p < add.length; p++) {
        var gdbId = await waitGroupDbId(add[p]);
        if (gdbId == null) throw new Error("Guruh bazaga saqlanmadi — birozdan so'ng qayta urinib ko'ring");
        addDb.push({ gid: add[p], dbId: gdbId });
      }
      for (var i = 0; i < addDb.length; i++) {
        var copy = await insertShareRow(c, mode, kind, addDb[i].dbId, row);
        if (kind === 'movie') await copyMovieCues(c, mode, row.dbId, copy.dbId);
        if (kind === 'movie') writeList(KEYS.movies, [copy].concat(moviesAll()));
        else writeList(KEYS.resources, [copy].concat(resourcesAll()));
        added.push(copy);
      }
      for (var j = 0; j < remove.length; j++) {
        var gone = rows.filter(function (r) { return String(r.groupId) === String(remove[j]); });
        for (var k = 0; k < gone.length; k++) {
          await deleteRowOnly(c, kind, gone[k]);
          removeLocalRow(kind, gone[k].id);
        }
      }
      for (var n = 0; n < added.length; n++) {
        try {
          if (kind === 'movie') await notifyMovieAdded(added[n]);
          else await notifyResourceAdded(added[n], (added[n].files || []).length);
        } catch (e) { /* xabar ixtiyoriy */ }
      }
      closeModal();
      render();
      toast(add.length ? "Yangi guruhlarga yuborildi ✓" : "Guruhlar yangilandi ✓");
    } catch (e) {
      if (btn) btn.disabled = false;
      libShowError("Saqlab bo'lmadi: " + libErrText(e));
    }
  }

  /* ---------------- o'chirish modallari ---------------- */
  function confirmDelete(kind, id) {
    if (!isTeacher()) { toast("Ruxsat yo'q", 'error'); return; }
    var row = kind === 'resource'
      ? resourcesAll().filter(function (x) { return x.id === id; })[0]
      : moviesAll().filter(function (x) { return x.id === id; })[0];
    if (!row) return;
    openModal(
      '<div class="modal-head"><h3>' + (kind === 'resource' ? t("Manbani o'chirish") : t("Filmni o'chirish")) + '</h3>' +
      '<button type="button" class="icon-btn" data-act="close-modal" aria-label="' + esc(t('Yopish')) + '">✕</button></div>\n' +
      '<p><b>' + esc(row.title) + '</b> ' + t('butunlay o\'chiriladi: fayl xotiradan (baza va saqlashdan) ham yo\'qoladi.') + '</p>\n' +
      '<div class="field-error" id="lib-del-error"></div>\n' +
      '<div class="modal-actions">\n' +
      '  <button type="button" class="btn btn-ghost" data-act="close-modal">' + t('Bekor qilish') + '</button>\n' +
      '  <button type="button" class="btn btn-danger" data-lib-act="do-del-' + kind + '" data-id="' + esc(id) + '">' + libIco('trash', 15) + ' ' + t("Ha, o'chirish") + '</button>\n' +
      '</div>'
    );
  }

  async function doDeleteResource(id) {
    var row = resourcesAll().filter(function (x) { return x.id === id; })[0];
    if (!row) return;
    var rows = shareRows('resource', row);
    var btn = $('[data-lib-act="do-del-resource"]');
    if (btn) btn.disabled = true;
    try {
      await deleteCloudFiles((row.files || []).map(function (f) { return f.url; }));
      var c = libClient();
      for (var i = 0; i < rows.length; i++) {
        await deleteRowOnly(c, 'resource', rows[i]);
        removeLocalRow('resource', rows[i].id);
      }
      closeModal();
      render();
      toast("Manba butunlay o'chirildi");
    } catch (e) {
      if (btn) btn.disabled = false;
      libShowError("O'chirib bo'lmadi: " + ((e && (e.message || e.error || e)) || 'xatolik'));
    }
  }

  async function doDeleteMovie(id) {
    var row = moviesAll().filter(function (x) { return x.id === id; })[0];
    if (!row) return;
    var rows = shareRows('movie', row);
    var btn = $('[data-lib-act="do-del-movie"]');
    if (btn) btn.disabled = true;
    try {
      await deleteCloudFiles([row.videoUrl, row.posterUrl]);
      var c = libClient();
      if (c) {
        var mode = await libStoreMode(c);
        for (var i = 0; i < rows.length; i++) {
          var r = rows[i];
          if (r.dbId == null) continue;
          if (mode === 'kv') {
            await libKvDelete(c, KV.mov + r.dbId);
            await libKvDelete(c, KV.cue + r.dbId + '_*');
            await libKvDelete(c, KV.watch + r.dbId + '_*');
          } else {
            try { await c.from('library_movie_watch').delete().eq('movie_id', r.dbId); } catch (e) {}
            try { await c.from('library_movie_cues').delete().eq('movie_id', r.dbId); } catch (e) {}
            var res = await c.from('library_movies').delete().eq('id', r.dbId);
            if (res.error) throw res.error;
          }
        }
        var goneIds = rows.map(function (x) { return String(x.dbId); });
        writeList(KEYS.cues, cuesMetaAll().filter(function (x) { return goneIds.indexOf(String(x.movieDbId)) < 0; }));
        writeList(KEYS.watch, watchAll().filter(function (x) { return goneIds.indexOf(String(x.movieDbId)) < 0; }));
      }
      rows.forEach(function (x) { removeLocalRow('movie', x.id); });
      if (state.libMovieId === id) state.libMovieId = '';
      closeModal();
      render();
      toast("Film butunlay o'chirildi");
    } catch (e) {
      if (btn) btn.disabled = false;
      libShowError("O'chirib bo'lmadi: " + ((e && (e.message || e.error || e)) || 'xatolik'));
    }
  }

  /* ---------------- o'quvchi: manbalar ---------------- */
  function studentResourcesHTML(st) {
    libRefreshIf(state.screen);
    var list = resourcesAll().filter(function (r) { return String(r.groupId) === String(st.groupId); })
      .sort(function (a, b) { return String(b.createdAt).localeCompare(String(a.createdAt)); });
    if (!list.length) return emptyState("Hozircha foydali manba yo'q", 'folder');
    return list.map(function (r) {
      return '<div class="card lib-card">\n' +
        '  <div class="lib-card-head"><strong>' + esc(r.title) + '</strong></div>\n' +
        '  <div class="muted small">' + fmtDMY(String(r.createdAt || '').slice(0, 10)) + '</div>\n' +
        '  <div class="lib-file-list">' + (r.files || []).map(studentFileHTML).join('') + '</div>\n' +
        '  <button type="button" class="btn btn-xs ghost btn-block lib-dl-all" data-lib-act="dl-resource" data-id="' + esc(r.id) + '">' + libIco('download', 14) + ' ' + t('Barcha fayllarni yuklab olish') + '</button>\n' +
        '</div>';
    }).join('');
  }

  function studentFileHTML(f) {
    var kind = f.type || libFileKind({ name: f.name, type: '' });
    var media = '';
    if (kind === 'image') {
      media = '<a href="' + esc(f.url) + '" target="_blank" rel="noopener" class="lib-file-img"><img src="' + esc(f.url) + '" alt="' + esc(f.name || 'Rasm') + '" loading="lazy" /></a>';
    } else if (kind === 'video') {
      media = '<video class="lib-file-video" controls playsinline preload="metadata" src="' + esc(f.url) + '"></video>';
    } else if (kind === 'audio') {
      media = '<audio class="lib-file-audio" controls preload="metadata" src="' + esc(f.url) + '"></audio>';
    }
    return '<div class="lib-file-item">' +
      '<div class="lib-file-row">' +
      '<span class="lib-file-ico">' + libIco('file', 15) + '</span>' +
      '<span class="lib-file-body"><span class="lib-file-name">' + esc(f.name || t('Fayl')) + '</span>' +
      '<span class="lib-file-meta">' + esc(libKindLabel(kind)) + (f.size ? ' · ' + fmtFileSize(f.size) : '') + '</span></span>' +
      '<a class="btn btn-xs ghost" href="' + esc(f.url) + '" target="_blank" rel="noopener" download data-lib-dl data-url="' + esc(f.url) + '" data-name="' + esc(f.name || '') + '" aria-label="' + esc(t('Yuklab olish')) + '">' + libIco('download', 14) + '</a>' +
      '</div>' + media + '</div>';
  }

  /* ---------------- yuklab olish (barcha fayllar) ---------------- */
  async function libDownload(url, name) {
    var u = String(url || '');
    if (!u) return;
    try {
      var res = await fetch(u);
      if (!res || !res.ok) throw new Error('http');
      var blob = await res.blob();
      var objUrl = URL.createObjectURL(blob);
      var a = document.createElement('a');
      a.href = objUrl;
      a.download = String(name || 'file');
      document.body.appendChild(a);
      a.click();
      if (a.parentNode) a.parentNode.removeChild(a);
      setTimeout(function () { try { URL.revokeObjectURL(objUrl); } catch (e) {} }, 4000);
    } catch (e) {
      /* CORS yoki tarmoq xatosi — havola yangi oynada ochiladi (brauzer o'zi yuklaydi) */
      try { window.open(u, '_blank'); } catch (err) { /* hech narsa */ }
    }
  }
  function libDownloadMovie(id) {
    var m = moviesAll().filter(function (x) { return x.id === id; })[0];
    if (!m) return;
    if (!m.allowDownload) { toast("Ustoz yuklab olishni cheklagan", 'error'); return; }
    libDownload(m.videoUrl, movieFileName(m));
  }

  async function libDownloadResource(id) {
    var row = resourcesAll().filter(function (x) { return x.id === id; })[0];
    if (!row) return;
    var files = row.files || [];
    for (var i = 0; i < files.length; i++) {
      await libDownload(files[i].url, files[i].name);
      if (i + 1 < files.length) await new Promise(function (r) { setTimeout(r, 500); });
    }
  }

  /* ---------------- o'quvchi: filmlar ---------------- */
  function studentMoviesHTML(st) {
    if (state.libMovieId) {
      var m = moviesAll().filter(function (x) { return x.id === state.libMovieId; })[0];
      if (m) return moviePlayerHTML(m, st);
      state.libMovieId = '';
    }
    libRefreshIf(state.screen);
    var list = moviesAll().filter(function (x) { return String(x.groupId) === String(st.groupId); })
      .sort(function (a, b) { return String(b.createdAt).localeCompare(String(a.createdAt)); });
    if (!list.length) return emptyState("Hozircha film yo'q", 'video');
    return list.map(function (m) {
      if (movieIsTelegram(m)) {
        return '<div class="card lib-card lib-tg-card">\n' +
          '  <div class="lib-tg-title">' + esc(m.title) + '</div>\n' +
          moviePosterHTML(m) +
          '  <button type="button" class="btn btn-primary btn-block lib-btn-green" data-lib-act="movie-tg" data-id="' + esc(m.id) + '">' + libIco('play', 16) + ' ' + t('Kinoni tomosha qilish') + '</button>\n' +
          '</div>';
      }
      var w = watchFor(m.dbId, st.id);
      var dlOk = !!m.allowDownload && !movieIsLink(m);
      var mins = Math.floor((w ? w.seconds : 0) / 60);
      return '<div class="card lib-card">\n' +
        '  <div class="lib-card-head"><strong>' + libIco('film', 15) + ' ' + esc(m.title) + '</strong></div>\n' +
        '  <div class="muted small">' + (mins ? t('Ko\'rilgan:') + ' ' + mins + ' ' + t('daqiqa') : t("Hali ko'rilmagan")) + '</div>\n' +
        '  <button type="button" class="btn btn-primary btn-sm btn-block" data-lib-act="movie-open" data-id="' + esc(m.id) + '">' + libIco('play', 15) + ' ' + t('Ko\'rish') + '</button>\n' +
        (dlOk
          ? '  <button type="button" class="btn btn-ghost btn-xs btn-block lib-dl-all" data-lib-act="dl-movie" data-id="' + esc(m.id) + '">' + libIco('download', 14) + ' ' + t('Yuklab olish') + '</button>\n'
          : '') +
        '</div>';
    }).join('');
  }

  function watchFor(movieDbId, sid) {
    var key = String(movieDbId) + ':' + String(sid);
    return watchAll().filter(function (w) { return String(w.movieDbId) + ':' + String(w.sid) === key; })[0] || null;
  }

  function movieFileName(m) {
    var name = String((m && (m.videoName || m.title)) || 'film');
    return /\.[a-z0-9]{2,5}$/i.test(name) ? name : name + '.mp4';
  }

  /* ---------------- tashqi havola (link) bilan qo'shilgan filmlar ---------------- */
  /* R2'ga yuklangan fayl emas, tashqi saytdagi havola */
  function movieIsLink(m) {
    var u = String((m && m.videoUrl) || '');
    if (!/^https?:\/\//i.test(u)) return false;
    if (typeof isR2Url === 'function' && isR2Url(u)) return false;
    if (typeof R2_PUBLIC_BASE === 'string' && R2_PUBLIC_BASE && u.indexOf(R2_PUBLIC_BASE) === 0) return false;
    if (typeof R2_UPLOAD_URL === 'string' && R2_UPLOAD_URL && u.indexOf(R2_UPLOAD_URL) === 0) return false;
    return true;
  }

  /* Telegram botga qo'shilgan film: havola t.me/...?start=m_<token> ko'rinishida.
     O'quvchi tugmani bosganda botga o'tadi va filmni faqat shu yerda ko'radi. */
  function movieIsTelegram(m) {
    var u = String((m && m.videoUrl) || '');
    return /^https?:\/\/(?:www\.)?(?:t|telegram)\.me\/[^?\s]+\?[^#\s]*\bstart=m_[A-Za-z0-9_-]+/i.test(u);
  }

  /* Havola Telegram'ga (t.me / telegram.me) tegishlimi */
  function isTgHost(u) {
    return /^https?:\/\/(?:www\.)?(?:t|telegram)\.me(?:\/|$)/i.test(String(u || '').trim());
  }

  function movieTgLink(m) {
    var u = String((m && m.videoUrl) || '');
    return movieIsTelegram(m) ? u : '';
  }

  /* Rasm (poster) — link bo'limidagi film kartochkasi uchun */
  function moviePosterHTML(m, compact) {
    var p = String((m && m.posterUrl) || '');
    if (!p) {
      if (compact) return '';
      return '<div class="lib-poster lib-poster-empty">' + libIco('film', 34) + '</div>';
    }
    return '<div class="lib-poster' + (compact ? ' lib-poster-thumb' : '') + '">' +
      '<img src="' + esc(p) + '" alt="' + esc(m.title || '') + '" loading="lazy" referrerpolicy="no-referrer" />' +
      '</div>';
  }

  function libStreamSig(u) {
    var s = 'tmz' + String(u), h = 5381;
    for (var i = 0; i < s.length; i++) h = ((h * 33) ^ s.charCodeAt(i)) >>> 0;
    return h.toString(36);
  }

  /* Havola o'quvchiga ko'rinmasin: oqim Cloudflare worker orqali uzatiladi */
  function movieStreamUrl(u) {
    var url = String(u || '');
    if (!/^https?:\/\//i.test(url)) return url;
    if (typeof R2_UPLOAD_URL !== 'string' || !R2_UPLOAD_URL) return url;
    if (url.indexOf(R2_UPLOAD_URL) === 0) return url;
    return R2_UPLOAD_URL + '/stream?u=' + encodeURIComponent(url) + '&sig=' + libStreamSig(url);
  }

  /* YouTube / Google Drive / Vimeo — o'z pleyeri ichida ochiladi */
  function movieEmbedHTML(u) {
    var url = String(u || '');
    var title = esc(t('Film'));
    var yt = url.match(/(?:youtube(?:-nocookie)?\.com\/(?:watch\?[^#]*v=|embed\/|shorts\/|live\/)|youtu\.be\/)([A-Za-z0-9_-]{6,})/i);
    if (yt) {
      return '<iframe class="lib-movie-frame" src="https://www.youtube-nocookie.com/embed/' + esc(yt[1]) +
        '?rel=0&modestbranding=1&playsinline=1" allow="autoplay; encrypted-media; fullscreen; picture-in-picture" allowfullscreen referrerpolicy="no-referrer" loading="lazy" title="' + title + '"></iframe>';
    }
    var gd = url.match(/drive\.google\.com\/file\/d\/([A-Za-z0-9_-]{10,})/i) || url.match(/drive\.google\.com\/open\?id=([A-Za-z0-9_-]{10,})/i);
    if (gd) {
      return '<iframe class="lib-movie-frame" src="https://drive.google.com/file/d/' + esc(gd[1]) +
        '/preview" allow="autoplay; fullscreen" allowfullscreen referrerpolicy="no-referrer" loading="lazy" title="' + title + '"></iframe>';
    }
    var vm = url.match(/vimeo\.com\/(?:video\/)?(\d{6,})/i);
    if (vm) {
      return '<iframe class="lib-movie-frame" src="https://player.vimeo.com/video/' + esc(vm[1]) +
        '" allow="autoplay; fullscreen; picture-in-picture" allowfullscreen referrerpolicy="no-referrer" loading="lazy" title="' + title + '"></iframe>';
    }
    return '';
  }

  /* Telegram filmi: saytda pleyer yo'q — poster va bitta tugma. Havola HTML'da ko'rinmaydi. */
  function movieTelegramHTML(m) {
    return '<div class="lib-player-wrap" id="lib-player-wrap">\n' +
      '  <div class="lib-player-top">\n' +
      '    <button type="button" class="btn btn-xs ghost" data-lib-act="movie-back">' + libIco('close', 14) + ' ' + t('Orqaga') + '</button>\n' +
      '    <span class="lib-player-title">' + esc(m.title) + '</span>\n' +
      '  </div>\n' +
      '  <div class="lib-tg-player">\n' +
      moviePosterHTML(m) +
      '    <button type="button" class="btn btn-primary btn-block lib-btn-green" data-lib-act="movie-tg" data-id="' + esc(m.id) + '">' + libIco('play', 16) + ' ' + t('Kinoni tomosha qilish') + '</button>\n' +
      '    <p class="muted small">' + t("Film Telegram botda ochiladi — havola ko'rinmaydi.") + '</p>\n' +
      '  </div>\n' +
      '</div>';
  }

  function moviePlayerHTML(m, st) {
    if (movieIsTelegram(m)) return movieTelegramHTML(m);
    var w = st ? watchFor(m.dbId, st.id) : null;
    var watched = Math.floor(((w && w.seconds) || 0) / 60);
    var link = movieIsLink(m);
    var embed = link ? movieEmbedHTML(m.videoUrl) : '';
    var head = '<div class="lib-player-top">\n' +
      '    <button type="button" class="btn btn-xs ghost" data-lib-act="movie-back">' + libIco('close', 14) + ' ' + t('Orqaga') + '</button>\n' +
      (m.allowDownload && !link
        ? '    <a class="btn btn-xs ghost" href="' + esc(m.videoUrl) + '" download data-lib-dl data-url="' + esc(m.videoUrl) + '" data-name="' + esc(movieFileName(m)) + '">' + libIco('download', 14) + ' ' + t('Yuklab olish') + '</a>\n'
        : '') +
      '    <span class="lib-player-title">' + esc(m.title) + '</span>\n' +
      '  </div>\n';
    /* Tashqi pleyer (YouTube/Drive/Vimeo) — havola ham, manba ham ko'rinmaydi */
    if (embed) {
      return '<div class="lib-player-wrap" id="lib-player-wrap">\n' + head +
        '  <div class="lib-video-box lib-video-embed">\n' + embed + '\n  </div>\n' +
        '</div>';
    }
    return '<div class="lib-player-wrap" id="lib-player-wrap">\n' + head +
      '  <div class="lib-video-box">\n' +
      '    <video id="lib-movie-video" playsinline preload="metadata" referrerpolicy="no-referrer" src="' + esc(link ? movieStreamUrl(m.videoUrl) : m.videoUrl) + '"></video>\n' +
      '    <div class="lib-subtitle" id="lib-subtitle" hidden></div>\n' +
      '    <div class="lib-subtitle-status" id="lib-subtitle-status" hidden></div>\n' +
      '  </div>\n' +
      '  <div class="lib-controls">\n' +
      '    <button type="button" class="lib-ctrl" data-lib-act="ply-play" aria-label="' + esc(t('Ijro / pauza')) + '"><span id="lib-ico-play">' + libIco('play', 20) + '</span></button>\n' +
      '    <button type="button" class="lib-ctrl" data-lib-act="ply-back" aria-label="-10">' + libIco('back10', 22) + '</button>\n' +
      '    <button type="button" class="lib-ctrl" data-lib-act="ply-fwd" aria-label="+10">' + libIco('fwd10', 22) + '</button>\n' +
      '    <input class="lib-progress" id="lib-progress" type="range" min="0" max="1000" value="0" step="1" aria-label="' + esc(t('Vaqt')) + '" />\n' +
      '    <span class="lib-time" id="lib-time">0:00 / 0:00</span>\n' +
      '    <button type="button" class="lib-ctrl lib-cc" id="lib-btn-cc" data-lib-act="ply-cc" aria-pressed="false" aria-label="' + esc(t('Subtitr')) + '">' + libIco('cc', 20) + '</button>\n' +
      '    <button type="button" class="lib-ctrl" data-lib-act="ply-fs" aria-label="' + esc(t("To'liq ekran")) + '">' + libIco('expand', 20) + '</button>\n' +
      '  </div>\n' +
      '  <div class="lib-watch-info" id="lib-watch-info">' + t('Uzluksiz ko\'rilgan:') + ' ' + watched + ' ' + t('daqiqa') + '</div>\n' +
      '</div>';
  }

  function fmtClock(sec) {
    var s = Math.max(0, Math.floor(Number(sec) || 0));
    var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
    return (h ? h + ':' + String(m).padStart(2, '0') : String(m)) + ':' + String(r).padStart(2, '0');
  }

  /* ---------------- pleyer: subtitr va ko'rish hisobi ---------------- */
  function initPlayer() {
    var vid = document.getElementById('lib-movie-video');
    if (!vid) { libPlayer = null; return; }
    if (libPlayer && libPlayer.video === vid) return;

    var m = moviesAll().filter(function (x) { return x.id === state.libMovieId; })[0];
    if (!m) { libPlayer = null; return; }
    /* Link filmini worker oqimi orqali ochamiz; oqim ishlamasa to'g'ridan-to'g'ri havolaga
       qaytamiz (havola HTML'da ko'rinmaydi, faqat shu holatda ishlatiladi). */
    if (movieIsLink(m)) {
      vid.addEventListener('error', function () {
        if (vid.getAttribute('data-direct-tried')) return;
        vid.setAttribute('data-direct-tried', '1');
        vid.src = String(m.videoUrl || '');
      });
    }
    var st = currentStudent();
    var w = st ? watchFor(m.dbId, st.id) : null;

    libPlayer = {
      video: vid,
      movie: m,
      sid: st ? st.id : '',
      student: st,
      total: (w && w.seconds) || 0,
      base: (w && w.seconds) || 0,
      streak: 0,
      milestone: 0,
      lastPos: Number(vid.currentTime) || 0,
      cues: [],
      subOn: false,
      seeking: false,
      lastSaveAt: 0,
      best: 0,
      notified: (w && w.seconds) || 0,
      pollTimer: null
    };
    stopSubsPolling();

    vid.addEventListener('timeupdate', onPlayerTime);
    vid.addEventListener('play', function () { setPlayBtn(true); });
    vid.addEventListener('pause', function () {
      setPlayBtn(false);
      breakStreak();
      saveWatch(true);
    });
    vid.addEventListener('seeking', function () {
      if (!libPlayer) return;
      libPlayer.seeking = true;
      breakStreak();
    });
    vid.addEventListener('seeked', function () {
      if (!libPlayer) return;
      libPlayer.seeking = false;
      libPlayer.lastPos = Number(vid.currentTime) || 0;
    });
    vid.addEventListener('ended', function () {
      setPlayBtn(false);
      breakStreak();
      saveWatch(true);
    });
    if (w && w.lastPosition > 5 && w.lastPosition < (Number(vid.duration) || Infinity)) {
      try { vid.currentTime = w.lastPosition; } catch (e) {}
    }

    var prog = $('#lib-progress');
    if (prog) {
      prog.addEventListener('input', function () {
        var dur = Number(vid.duration) || 0;
        if (!dur) return;
        vid.currentTime = (Number(prog.value) / 1000) * dur;
      });
    }

    var wrap = $('#lib-player-wrap');
    if (wrap && !wrap.__libBound) {
      wrap.__libBound = true;
      wrap.addEventListener('click', function (e) {
        var b = e.target.closest ? e.target.closest('[data-lib-act]') : null;
        if (!b || !libPlayer) return;
        var act = b.getAttribute('data-lib-act');
        if (act === 'ply-play') togglePlay();
        else if (act === 'ply-back') seekBy(-10);
        else if (act === 'ply-fwd') seekBy(10);
        else if (act === 'ply-cc') toggleSubs();
        else if (act === 'ply-fs') toggleFullscreen();
      });
      vid.addEventListener('click', togglePlay);
      vid.addEventListener('dblclick', toggleFullscreen);
    }
    updateTimeUI();
    restoreCues();
    restoreWatchFromCloud(m, st);
  }

  /* Boshqa qurilmada ko'rilgan vaqt yo'qolmasin: bulutdagi kattaroq qiymatni olamiz */
  async function cloudWatchGet(c, movieDbId, studentId) {
    var mode = await libStoreMode(c);
    if (mode === 'kv') {
      var row = await libKvGet(c, KV.watch + movieDbId + '_' + studentId);
      return row ? { seconds: Number(row.seconds) || 0 } : null;
    }
    var res = await c.from('library_movie_watch').select('*')
      .eq('movie_id', movieDbId).eq('student_id', studentId).limit(1);
    return res && !res.error && res.data ? res.data[0] : null;
  }
  function restoreWatchFromCloud(movie, st) {
    var c = libClient();
    if (!c || !movie || !st || movie.dbId == null || st.dbId == null) return;
    cloudWatchGet(c, movie.dbId, st.dbId)
      .then(function (row) {
        if (!row || !libPlayer) return;
        var cloudSec = Number(row.seconds) || 0;
        var session = Math.max(0, libPlayer.total - libPlayer.base);
        if (cloudSec + session > libPlayer.total) {
          libPlayer.total = cloudSec + session;
          libPlayer.base = cloudSec;
          updateTimeUI();
        }
      }).catch(function () {});
  }

  function setPlayBtn(playing) {
    var box = document.getElementById('lib-ico-play');
    if (box) box.innerHTML = libIco(playing ? 'pause' : 'play', 20);
  }
  function togglePlay() {
    var v = libPlayer && libPlayer.video;
    if (!v) return;
    if (v.paused) { var p = v.play(); if (p && p.catch) p.catch(function () {}); }
    else v.pause();
  }
  function seekBy(delta) {
    var v = libPlayer && libPlayer.video;
    if (!v) return;
    breakStreak();
    var dur = Number(v.duration) || 0;
    var next = Math.max(0, Math.min(dur || (v.currentTime + delta), v.currentTime + delta));
    v.currentTime = next;
    libPlayer.lastPos = next;
  }
  function breakStreak() {
    if (!libPlayer) return;
    libPlayer.streak = 0;
    libPlayer.milestone = 0;
  }
  /* Uzluksiz ko'rish hisobi (test uchun alohida sof funksiya).
     Faqat haqiqiy ijro davomidagi 0 < delta <= 1.5 s qo'shiladi:
     pauza, orqaga/oldinga o'tkazish oqimni uzadi va hisoblanmaydi. */
  function libWatchStep(p, ct, playing, seeking) {
    if (!p) return p;
    var now = Number(ct) || 0;
    if (playing && !seeking) {
      var d = now - p.lastPos;
      if (d > 0 && d <= 1.5) {
        p.total += d;
        p.streak += d;
        if (!p.best || p.streak > p.best) p.best = p.streak;
      } else if (d > 1.5 || d < 0) {
        p.streak = 0;
        p.milestone = 0;
      }
    }
    p.lastPos = now;
    return p;
  }
  function onPlayerTime() {
    if (!libPlayer) return;
    var v = libPlayer.video;
    var ct = Number(v.currentTime) || 0;
    libWatchStep(libPlayer, ct, !v.paused, v.seeking || libPlayer.seeking);
    updateTimeUI();
    updateSubtitleText();
    if (libPlayer.streak >= (libPlayer.milestone + 1) * WATCH_NOTIFY_EVERY_SEC) {
      libPlayer.milestone += 1;
      if (libPlayer.student) {
        libPlayer.notified = libPlayer.total;
        notifyWatch(libPlayer.movie, libPlayer.student, libPlayer.streak, libPlayer.total);
      }
      saveWatch(true);
    } else if (Date.now() - libPlayer.lastSaveAt > 30000) {
      saveWatch(false);
    }
  }
  function updateTimeUI() {
    var v = libPlayer && libPlayer.video;
    if (!v) return;
    var cur = Number(v.currentTime) || 0;
    var dur = Number(v.duration) || 0;
    var time = document.getElementById('lib-time');
    if (time) time.textContent = fmtClock(cur) + ' / ' + fmtClock(dur);
    var prog = document.getElementById('lib-progress');
    if (prog && dur) prog.value = String(Math.round((cur / dur) * 1000));
    var info = document.getElementById('lib-watch-info');
    if (info && libPlayer.student) {
      var mins = Math.floor(libPlayer.total / 60);
      info.textContent = t('Uzluksiz ko\'rilgan:') + ' ' + Math.floor(libPlayer.streak / 60) + ' ' +
        t('daqiqa') + ' · ' + t('Jami:') + ' ' + mins + ' ' + t('daqiqa');
    }
  }
  function saveWatch(notifyStopped) {
    if (!libPlayer || !libPlayer.student) return;
    var w = libPlayer;
    var list = watchAll();
    var key = String(w.movie.dbId) + ':' + String(w.sid);
    var rec = list.filter(function (x) { return String(x.movieDbId) + ':' + String(x.sid) === key; })[0];
    if (!rec) {
      rec = { id: 'local' + Date.now(), sid: w.sid, movieDbId: w.movie.dbId, seconds: 0, streak: 0, lastPosition: 0, updatedAt: '' };
      list.push(rec);
    }
    rec.seconds = Math.round(w.total);
    rec.streak = Math.max(Number(rec.streak) || 0, Math.round(w.streak));
    rec.lastPosition = Math.round(Number(w.video.currentTime) || 0);
    rec.updatedAt = new Date().toISOString();
    writeList(KEYS.watch, list);
    w.lastSaveAt = Date.now();

    var c = libClient();
    var st = w.student;
    if (!c || !st || st.dbId == null || w.movie.dbId == null) return;
    var payload = {
      movie_id: w.movie.dbId,
      student_id: st.dbId,
      seconds: rec.seconds,
      streak_seconds: rec.streak,
      last_position: rec.lastPosition,
      updated_at: rec.updatedAt
    };
    (async function () {
      try {
        var mode = await libStoreMode(c);
        if (mode === 'kv') {
          await libKvPut(c, KV.watch + payload.movie_id + '_' + payload.student_id, payload);
          return;
        }
        if (rec.dbId != null) {
          await c.from('library_movie_watch').update(payload).eq('id', rec.dbId);
        } else {
          var res = await libInsertRow(c, 'library_movie_watch', payload);
          if (!res.error && res.data && res.data[0]) {
            rec.dbId = res.data[0].id;
            writeList(KEYS.watch, watchAll());
          }
        }
      } catch (e) { /* keyingi safar qayta yuboriladi */ }
    })();
  }

  function toggleFullscreen() {
    var wrap = document.getElementById('lib-player-wrap');
    var v = libPlayer && libPlayer.video;
    if (!wrap && !v) return;
    try {
      var fsEl = document.fullscreenElement || document.webkitFullscreenElement;
      if (!fsEl) {
        if (wrap.requestFullscreen) wrap.requestFullscreen().then(lockLandscape).catch(fallbackVideoFs);
        else if (wrap.webkitRequestFullscreen) wrap.webkitRequestFullscreen();
        else fallbackVideoFs();
      } else if (document.exitFullscreen) {
        document.exitFullscreen().catch(function () {});
      } else if (document.webkitExitFullscreen) {
        document.webkitExitFullscreen();
      }
    } catch (e) { fallbackVideoFs(); }
    function fallbackVideoFs() {
      if (v && v.webkitEnterFullscreen) { try { v.webkitEnterFullscreen(); } catch (e) {} }
    }
    function lockLandscape() {
      try {
        if (screen.orientation && screen.orientation.lock) screen.orientation.lock('landscape').catch(function () {});
      } catch (e) {}
    }
  }

  /* ---------------- subtitrlar ---------------- */
  function libParseCues(text) {
    var raw = String(text == null ? '' : text)
      .replace(/^\uFEFF/, '')
      .replace(/\r\n?/g, '\n');
    if (!raw.trim()) return { ok: false, cues: [], reason: "bo'sh" };
    var blocks = raw.split(/\n{2,}/);
    var cues = [];
    var bad = 0;
    blocks.forEach(function (block) {
      var lines = block.split('\n').filter(function (l) { return String(l).trim() !== ''; });
      if (!lines.length) return;
      if (/^WEBVTT\b/i.test(lines[0].trim())) lines.shift();
      while (lines.length && /^(NOTE|STYLE|REGION)\b/i.test(lines[0].trim())) return;
      if (!lines.length) return;
      var idx = 0;
      if (/^\d+$/.test(lines[0].trim())) idx = 1;
      var tl = String(lines[idx] || '');
      var mt = tl.match(/(\d{1,3}):(\d{2}):(\d{2})[.,](\d{1,3})\s*-->\s*(\d{1,3}):(\d{2}):(\d{2})[.,](\d{1,3})/);
      if (!mt) { bad++; return; }
      var a = (Number(mt[1]) * 3600) + (Number(mt[2]) * 60) + Number(mt[3]) + (Number(mt[4].padEnd(3, '0')) / 1000);
      var b = (Number(mt[5]) * 3600) + (Number(mt[6]) * 60) + Number(mt[7]) + (Number(mt[8].padEnd(3, '0')) / 1000);
      var txt = lines.slice(idx + 1).join('\n')
        .replace(/<[^>]*>/g, '')
        .replace(/\{\\[^}]*\}/g, '')
        .trim();
      if (!txt) { bad++; return; }
      if (!isFinite(a) || !isFinite(b)) { bad++; return; }
      if (b <= a) { bad++; return; }
      if (b - a > 3600) { bad++; return; }
      cues.push({ start: Math.round(a * 1000) / 1000, end: Math.round(b * 1000) / 1000, text: txt });
    });
    if (!cues.length) return { ok: false, cues: [], reason: 'vaqt belgilari topilmadi' };
    if (bad > cues.length) return { ok: false, cues: [], reason: "ko'p buzuq bloklar" };
    cues.sort(function (x, y) { return x.start - y.start || x.end - y.end; });
    var out = [];
    cues.forEach(function (c) {
      var last = out[out.length - 1];
      if (last && c.start < last.start) return;
      if (last && c.start === last.start && c.text === last.text) return;
      out.push(c);
    });
    return { ok: true, cues: out.slice(0, 10000), reason: '' };
  }

  function cuesRowFor(movieDbId) {
    var meta = cuesMetaAll().filter(function (c) { return String(c.movieDbId) === String(movieDbId); })[0];
    return meta || null;
  }

  async function fetchCues(movieDbId) {
    var c = libClient();
    if (!c || movieDbId == null) return null;
    try {
      var mode = await libStoreMode(c);
      if (mode === 'kv') {
        var rows = await libKvList(c, KV.cue + movieDbId + '_*');
        if (!rows.length) return null;
        rows.sort(function (a, b) { return (/ready/.test(a.key) ? 0 : 1) - (/ready/.test(b.key) ? 0 : 1); });
        var krow = rows[0];
        var p = libCueParts(krow.key, movieDbId);
        var data = libKvParse(krow) || {};
        return {
          status: p.status,
          lang: data.lang || p.lang || '',
          error: data.error || '',
          cues: normCues(data.cues)
        };
      }
      var res = await c.from('library_movie_cues').select('*').eq('movie_id', movieDbId).limit(1);
      if (res.error || !res.data || !res.data[0]) return null;
      var row = res.data[0];
      var parsed = normCues(row.cues);
      return { status: row.status || 'pending', lang: row.lang || '', error: row.error || '', cues: parsed };
    } catch (e) { return null; }
  }
  function normCues(raw) {
    var v = raw;
    if (typeof v === 'string') { try { v = JSON.parse(v); } catch (e) { v = null; } }
    if (!Array.isArray(v)) return [];
    return v.filter(function (c) {
      return c && isFinite(Number(c.start)) && isFinite(Number(c.end)) &&
        Number(c.end) > Number(c.start) && String(c.text || '').trim();
    }).map(function (c) {
      return { start: Number(c.start), end: Number(c.end), text: String(c.text).trim() };
    }).sort(function (a, b) { return a.start - b.start; });
  }

  function subStatusEl() { return document.getElementById('lib-subtitle-status'); }
  function setSubStatus(text) {
    var el = subStatusEl();
    if (!el) return;
    if (!text) { el.hidden = true; el.textContent = ''; return; }
    el.hidden = false;
    el.textContent = text;
  }
  function updateSubtitleText() {
    var el = document.getElementById('lib-subtitle');
    if (!el || !libPlayer) return;
    if (!libPlayer.subOn) { el.hidden = true; return; }
    var ct = Number(libPlayer.video.currentTime) || 0;
    var cues = libPlayer.cues || [];
    var lo = 0, hi = cues.length - 1, found = null;
    while (lo <= hi) {
      var mid = (lo + hi) >> 1;
      var c = cues[mid];
      if (ct < c.start) hi = mid - 1;
      else if (ct > c.end) lo = mid + 1;
      else { found = c; break; }
    }
    if (found) { el.textContent = found.text; el.hidden = false; }
    else { el.textContent = ''; el.hidden = true; }
  }
  function restoreCues() {
    if (!libPlayer || libPlayer.movie.dbId == null) return;
    fetchCues(libPlayer.movie.dbId).then(function (row) {
      if (!row || !libPlayer) return;
      if (row.status === 'ready' && row.cues.length) {
        libPlayer.cues = row.cues;
        if (libPlayer.subOn) updateSubtitleText();
      }
    });
  }
  async function toggleSubs() {
    if (!libPlayer) return;
    if (libPlayer.subOn) {
      libPlayer.subOn = false;
      setSubStatus('');
      updateSubtitleText();
      setCcPressed(false);
      return;
    }
    libPlayer.subOn = true;
    setCcPressed(true);
    if (libPlayer.cues && libPlayer.cues.length) { updateSubtitleText(); return; }
    if (libPlayer.movie.dbId == null) { setSubStatus(t('Subtitr mavjud emas')); return; }

    var row = await fetchCues(libPlayer.movie.dbId);
    if (!libPlayer || !libPlayer.subOn) return;
    if (row && row.status === 'ready' && row.cues.length) {
      libPlayer.cues = row.cues;
      setSubStatus('');
      updateSubtitleText();
      return;
    }
    setSubStatus(t('Subtitr tayyorlanmoqda…'));
    await ensureSubtitleJob(libPlayer.movie.dbId);
  }
  function setCcPressed(on) {
    var b = document.getElementById('lib-btn-cc');
    if (b) b.setAttribute('aria-pressed', on ? 'true' : 'false');
    if (b) b.classList.toggle('is-on', !!on);
  }
  async function ensureSubtitleJob(movieDbId) {
    var c = libClient();
    if (!c) { setSubStatus(t('Subtitr mavjud emas')); return; }
    try {
      var mode = await libStoreMode(c);
      if (mode === 'kv') {
        var rows = await libKvList(c, KV.cue + movieDbId + '_*');
        var hasWork = rows.some(function (r) {
          var st = libCueParts(r.key, movieDbId).status;
          return st === 'pending' || st === 'processing' || st === 'ready';
        });
        var failed = rows.filter(function (r) { return libCueParts(r.key, movieDbId).status === 'failed'; });
        if (!rows.length) {
          await libKvPut(c, KV.cue + movieDbId + '_pending',
            { updated_at: new Date().toISOString() });
        } else if (!hasWork && failed.length) {
          await libKvDelete(c, KV.cue + movieDbId + '_failed');
          await libKvPut(c, KV.cue + movieDbId + '_pending',
            { updated_at: new Date().toISOString() });
        }
      } else {
        var existing = await c.from('library_movie_cues').select('*').eq('movie_id', movieDbId).limit(1);
        var row = existing.data && existing.data[0];
        if (!existing.error && !row) {
          await libInsertRow(c, 'library_movie_cues', { movie_id: movieDbId, status: 'pending', lang: 'auto' });
        } else if (row && row.status === 'failed') {
          /* Kalit keyin sozlangan bo'lsa — qayta urinish uchun qayta navbatga qo'yamiz */
          await c.from('library_movie_cues').update({
            status: 'pending', error: null, job_id: null, updated_at: new Date().toISOString()
          }).eq('movie_id', movieDbId);
        }
      }
    } catch (e) { /* quyida polling davom etadi */ }
    startSubsPolling(movieDbId);
  }
  function startSubsPolling(movieDbId) {
    stopSubsPolling();
    var tries = 0;
    libSubsPollMs(movieDbId, tries);
  }
  function libSubsPollMs(movieDbId, tries) {
    clearTimeout(libSubsTimer);
    libSubsTimer = setTimeout(async function () {
      if (!libPlayer || !libPlayer.subOn || libPlayer.movie.dbId !== movieDbId) return;
      tries++;
      var row = await fetchCues(movieDbId);
      if (!libPlayer || !libPlayer.subOn) return;
      if (row && row.status === 'ready' && row.cues.length) {
        libPlayer.cues = row.cues;
        setSubStatus('');
        updateSubtitleText();
        var meta = cuesMetaAll().filter(function (m) { return String(m.movieDbId) === String(movieDbId); })[0];
        if (meta) { meta.status = 'ready'; meta.lang = row.lang || meta.lang; writeList(KEYS.cues, cuesMetaAll()); }
        return;
      }
      if (row && row.status === 'failed') {
        setSubStatus(t('Avtomatik subtitr hozircha ishlamayapti. Ustoz subtitle fayli yuklashi mumkin.'));
        return;
      }
      if (tries >= SUBS_POLL_TRIES) {
        setSubStatus(t('Subtitr hali tayyor emas. Keyinroq qayta urinib ko\'ring.'));
        return;
      }
      setSubStatus(t('Subtitr tayyorlanmoqda…') + ' (' + Math.floor((tries * SUBS_POLL_MS) / 1000) + 's)');
      libSubsPollMs(movieDbId, tries);
    }, SUBS_POLL_MS);
  }
  function stopSubsPolling() {
    clearTimeout(libSubsTimer);
    libSubsTimer = null;
  }

  /* ---------------- render hook ---------------- */
  function libAfterRender(scr) {
    if (scr === 'resources' || scr === 'movies') libRefreshIf(scr);
    if (scr === 'movies') {
      if (state.libMovieId) initPlayer();
      else { libPlayer = null; stopSubsPolling(); }
      return;
    }
    if (scr !== 'home' || isTeacher() || isSupport()) {
      if (scr !== 'home' && !document.getElementById('lib-movie-video')) { libPlayer = null; stopSubsPolling(); }
      return;
    }
    if (state.studentView !== 'movies') {
      state.libMovieId = '';
      libPlayer = null;
      stopSubsPolling();
      return;
    }
    if (state.studentView === 'movies') {
      libRefreshIf('home');
      if (state.libMovieId) initPlayer();
    }
  }

  /* Tanlangan fayl nomi tanlash tugmasi ostida ko'rinadi */
  document.addEventListener('change', function (e) {
    var inp = e.target;
    if (!inp || !inp.id || ['lib-movie-file', 'lib-movie-subs', 'lib-res-files', 'lib-movie-poster', 'lib-edit-poster', 'lib-edit-files'].indexOf(inp.id) < 0) return;
    var nameEl = document.getElementById(inp.id + '-name');
    if (!nameEl) return;
    var files = inp.files ? Array.prototype.slice.call(inp.files) : [];
    nameEl.textContent = files.length
      ? files.map(function (f) { return f.name; }).join(', ')
      : t('Fayl tanlanmagan');
    nameEl.classList.toggle('has-file', !!files.length);
  });

  /* Fayl yuklab olish: blob orqali (cross-origin `download` ishlamasa ham saqlanadi) */
  document.addEventListener('click', function (e) {
    var a = e.target && e.target.closest ? e.target.closest('[data-lib-dl]') : null;
    if (!a) return;
    e.preventDefault();
    libDownload(a.getAttribute('data-url') || a.getAttribute('href'), a.getAttribute('data-name') || '');
  });

  /* ---------------- click handling ---------------- */
  document.addEventListener('click', function (e) {
    var b = e.target && e.target.closest ? e.target.closest('[data-lib-act]') : null;
    if (!b) return;
    var act = b.getAttribute('data-lib-act');
    var id = b.getAttribute('data-id') || '';
    if (act === 'add-resource') { e.preventDefault(); openResourceModal(); }
    else if (act === 'edit-resource') { e.preventDefault(); openEditModal('resource', id); }
    else if (act === 'edit-movie') { e.preventDefault(); openEditModal('movie', id); }
    else if (act === 'save-edit') {
      e.preventDefault();
      saveEdit(b.getAttribute('data-kind') || 'resource', id);
    }
    else if (act === 'save-groups') {
      e.preventDefault();
      var kind = b.getAttribute('data-kind') || 'resource';
      var checked = [];
      var form = $('#lib-groups-form');
      if (form) {
        Array.prototype.forEach.call(form.querySelectorAll('input[type="checkbox"]'), function (box) {
          if (box.checked) checked.push(box.value);
        });
      }
      saveGroups(kind, id, checked);
    }
    else if (act === 'dl-resource') { e.preventDefault(); libDownloadResource(id); }
    else if (act === 'dl-movie') { e.preventDefault(); libDownloadMovie(id); }
    else if (act === 'movie-dl-toggle') {
      e.preventDefault();
      var on = !b.classList.contains('on');
      b.classList.toggle('on', on);
      b.setAttribute('aria-checked', on ? 'true' : 'false');
    }
    else if (act === 'edit-file-rm') {
      e.preventDefault();
      var frow = b.closest ? b.closest('.lib-file-row') : null;
      if (!frow) return;
      var off = frow.classList.toggle('is-removed');
      b.classList.toggle('danger', !off);
      b.classList.toggle('ghost', off);
      b.innerHTML = off ? libIco('checkCircle', 14) : libIco('trash', 14);
      b.setAttribute('aria-label', off ? t("Faylni qaytarish") : t("Faylni olib tashlash"));
    }
    else if (act === 'save-resource') { e.preventDefault(); saveResource(); }
    else if (act === 'del-resource') { e.preventDefault(); confirmDelete('resource', id); }
    else if (act === 'do-del-resource') { e.preventDefault(); doDeleteResource(id); }
    else if (act === 'add-movie') { e.preventDefault(); openMovieModal(); }
    else if (act === 'movie-src') { e.preventDefault(); setMovieSrc(b.getAttribute('data-src') || 'file'); }
    else if (act === 'add-movie-link') { e.preventDefault(); openMovieModal(); setMovieSrc('link'); }
    else if (act === 'save-movie') { e.preventDefault(); saveMovie(); }
    else if (act === 'del-movie') { e.preventDefault(); confirmDelete('movie', id); }
    else if (act === 'do-del-movie') { e.preventDefault(); doDeleteMovie(id); }
    else if (act === 'movie-tg') {
      e.preventDefault();
      var tgRow = moviesAll().filter(function (x) { return x.id === id; })[0];
      var tgUrl = tgRow ? movieTgLink(tgRow) : '';
      if (tgUrl) { try { window.open(tgUrl, '_blank', 'noopener'); } catch (eTg) {} }
      else toast("Havola topilmadi", 'error');
    }
    else if (act === 'movie-open') {
      e.preventDefault();
      state.libMovieId = id;
      if (!isStudentUser()) state.screen = 'movies';
      render();
      window.scrollTo(0, 0);
    } else if (act === 'movie-back') {
      e.preventDefault();
      if (libPlayer && libPlayer.student) {
        saveWatch(true);
        /* Sessiya yakunida ham xabar: faqat 1 daqiqadan ko'p yangi vaqt bo'lsa */
        if (libPlayer.total - libPlayer.notified >= 60) {
          libPlayer.notified = libPlayer.total;
          notifyWatch(libPlayer.movie, libPlayer.student,
            Math.max(libPlayer.best || 0, libPlayer.streak || 0), libPlayer.total);
        }
      }
      state.libMovieId = '';
      libPlayer = null;
      stopSubsPolling();
      render();
    }
  });

  /* ---------------- ro'yxatdan o'tkazish ---------------- */
  if (typeof SCREENS === 'object' && SCREENS) {
    SCREENS.resources = libResourcesScreen;
    SCREENS.movies = libMoviesScreen;
  }
  if (typeof TEACHER_SCREENS !== 'undefined' && Array.isArray(TEACHER_SCREENS)) {
    if (TEACHER_SCREENS.indexOf('resources') < 0) TEACHER_SCREENS.push('resources');
    if (TEACHER_SCREENS.indexOf('movies') < 0) TEACHER_SCREENS.push('movies');
  }

  /* Global API — app.js va testlar uchun */
  /* Ingliz tili rejimi uchun tarjimalar */
  if (typeof I18N_EN === 'object' && I18N_EN) {
    Object.assign(I18N_EN, {
      'Foydali manbalar': 'Useful resources',
      'Filmlar': 'Movies',
      'Repititorlik guruhlari uchun fayllar': 'Files for tutoring groups',
      "O'quvchilar uchun video filmlar": 'Video movies for students',
      "Manba qo'shish": 'Add resource',
      "Film qo'shish": 'Add movie',
      'Nomi': 'Title',
      'Fayllar': 'Files',
      "Yangi fayl qo'shish": 'Add new file',
      'Faylni olib tashlash': 'Remove file',
      'Faylni qaytarish': 'Restore file',
      "Yangi fayl tanlansa mavjud fayllarga qo'shiladi. Keraksiz faylni olib tashlash uchun yonidagi tugmani bosing":
        'A selected file is added to the existing ones. Press the button next to a file to remove it',
      'Kamida bitta fayl qolsin': 'Keep at least one file',
      'Guruh': 'Group',
      'Guruh (ixtiyoriy)': 'Group (optional)',
      'Guruh tanlanmagan': 'No group assigned',
      "Guruh tanlanmasa ham ma'lumot saqlanadi — guruhni keyin ham biriktirish mumkin":
        'The item is saved even without a group — you can assign a group later',
      'Guruhsiz saqlandi ✓': 'Saved without a group ✓',
      'Film nomi': 'Movie title',
      'Film nomi (ixtiyoriy)': 'Movie title (optional)',
      'Video fayl': 'Video file',
      'Video manbasi': 'Video source',
      'Fayl yuklash': 'Upload file',
      "Link qo'shish": 'Add link',
      '3 GB gacha video yuklash mumkin': 'You can upload a video up to 3 GB',
      "Havola o'quvchilarga ko'rinmaydi — film sayt ichida ochiladi":
        'The link is hidden from students — the movie plays inside the site',
      'Video havolasi (link)': 'Video link',
      "Havola kiritilsa film shu linkdan ochiladi va o'quvchiga ko'rinmaydi. Bo'sh qoldirilsa manba o'zgarmaydi.":
        'If a link is entered, the movie plays from it and the link is hidden from students. Leave empty to keep the current source.',
      'Link': 'Link',
      'Film': 'Movie',
      'Bot': 'Bot',
      'Kinoni tomosha qilish': 'Watch the movie',
      'Film rasmi (poster)': 'Movie poster',
      'Rasm tanlash': 'Choose an image',
      "Rasm pastida o'quvchiga faqat «Kinoni tomosha qilish» tugmasi ko'rinadi":
        'Below the image the student sees only the “Watch the movie” button',
      "Rasm o'quvchiga «Kinoni tomosha qilish» tugmasi ustida ko'rinadi":
        'The image is shown to the student above the “Watch the movie” button',
      "Film Telegram botda ochiladi — havola ko'rinmaydi.":
        'The movie opens in the Telegram bot — the link is hidden.',
      'Havola topilmadi': 'Link not found',
      'Baribir saqlash': 'Save anyway',
      "To'g'ri havola kiriting (https://...)": 'Enter a valid link (https://...)',
      'Film nomini kiriting': 'Enter the movie title',
      'Fayl hajmi 3 GB dan oshmasligi kerak': 'File size must not exceed 3 GB',
      'Subtitr fayli (ixtiyoriy)': 'Subtitle file (optional)',
      "Subtitr yuklanmasa, o'quvchi yoqqanda avtomatik tayyorlanadi": 'If no subtitle is uploaded, it is generated automatically when a student turns it on',
      'Yuklash': 'Upload',
      'Yuklanmoqda': 'Uploading',
      'Ko\'rish': 'Watch',
      'Ko\'rilgan:': 'Watched:',
      'daqiqa': 'min',
      "Hali ko'rilmagan": 'Not watched yet',
      "Uzluksiz ko'rilgan:": 'Continuously watched:',
      'Jami:': 'Total:',
      'Ijro / pauza': 'Play / pause',
      'Subtitr': 'Subtitles',
      "To'liq ekran": 'Fullscreen',
      'Vaqt': 'Time',
      "Manbani o'chirish": 'Delete resource',
      "Filmni o'chirish": 'Delete movie',
      "Ha, o'chirish": 'Yes, delete',
      'Tayyorlanmoqda': 'Preparing',
      "Subtitr yo'q": 'No subtitles',
      'Subtitr tayyorlanmoqda…': 'Preparing subtitles…',
      'Subtitr mavjud emas': 'Subtitles are not available',
      'Avtomatik subtitr hozircha ishlamayapti. Ustoz subtitle fayli yuklashi mumkin.':
        'Automatic subtitles are unavailable right now. The teacher can upload a subtitle file.',
      "Subtitr hali tayyor emas. Keyinroq qayta urinib ko'ring.": 'Subtitles are not ready yet. Please try again later.',
      "Hozircha manba yo'q": 'No resources yet',
      "Hozircha film yo'q": 'No movies yet',
      'Guruhlar': 'Groups',
      "Manba guruhlari": 'Resource groups',
      "Film guruhlari": 'Movie groups',
      "Guruhlarni tanlang — qo'shilgan yangi guruhlarga fayllar va xabar yuboriladi":
        'Choose groups — files and a notification are sent to newly added groups',
      "o'quvchi": 'students',
      'Barcha fayllarni yuklab olish': 'Download all files',
      'Yuklab olish': 'Download',
      'Kamida bitta guruhni tanlang': 'Choose at least one group',
      'Tahrirlash': 'Edit',
      'Saqlandi ✓': 'Saved ✓',
      "Nomi bo'sh bo'lmasin": 'Title must not be empty',
      'Yuklab olishga ruxsat': 'Allow downloads',
      "O'chirilgan bo'lsa o'quvchilar filmni yuklab ololmaydi": 'When off, students cannot download the movie',
      'Yuklab olish mumkin': 'Download allowed',
      'Ustoz yuklab olishni cheklagan': 'The teacher disabled downloads'
    });
  }

  window.LibraryApp = {
    resourcesScreen: libResourcesScreen,
    moviesScreen: libMoviesScreen,
    studentResourcesHTML: studentResourcesHTML,
    studentMoviesHTML: studentMoviesHTML,
    parseCues: libParseCues,
    afterRender: libAfterRender,
    openResourceModal: openResourceModal,
    openMovieModal: openMovieModal,
    movies: moviesAll,
    resources: resourcesAll,
    tutoringGroups: tutoringGroups,
    groupByShare: libGroupByShare,
    shareRows: shareRows,
    shareGroups: shareGroupIds,
    openGroupsModal: openGroupsModal,
    openEditModal: openEditModal,
    saveGroups: saveGroups,
    downloadFile: libDownload,
    deleteCloudFile: deleteCloudFile,
    fetchCues: fetchCues,
    pull: libPull,
    _useStore: function (mode) {
      if (mode) { LIB_STORE = mode; libStoreProbe = null; }
      return LIB_STORE;
    },
    watchStep: libWatchStep,
    notifyWatch: notifyWatch
  };
})();
