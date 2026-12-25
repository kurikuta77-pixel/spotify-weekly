(() => {
  const FAV_KEY = "daily-crate-favorites-v2";

  const COUNTRY_KO = {
    US: "미국", GB: "영국", JP: "일본", KR: "한국", DE: "독일", FR: "프랑스",
    CA: "캐나다", AU: "호주", IT: "이탈리아", ES: "스페인", NL: "네덜란드",
    SE: "스웨덴", NO: "노르웨이", DK: "덴마크", FI: "핀란드", IS: "아이슬란드",
    BE: "벨기에", CH: "스위스", AT: "오스트리아", PL: "폴란드", CZ: "체코",
    PT: "포르투갈", GR: "그리스", HU: "헝가리", RO: "루마니아", UA: "우크라이나",
    RU: "러시아", TR: "튀르키예", IE: "아일랜드", NZ: "뉴질랜드",
    TW: "대만", HK: "홍콩", CN: "중국", IN: "인도", TH: "태국", ID: "인도네시아",
    PH: "필리핀", VN: "베트남", MY: "말레이시아", SG: "싱가포르",
    BR: "브라질", MX: "멕시코", AR: "아르헨티나", CL: "칠레", CO: "콜롬비아",
    PE: "페루", CU: "쿠바", JM: "자메이카", ZA: "남아공", NG: "나이지리아",
    EG: "이집트", MA: "모로코", KE: "케냐", GH: "가나", ET: "에티오피아",
    SN: "세네갈", IL: "이스라엘", LB: "레바논", IR: "이란",
    XW: "전 세계", XE: "유럽",
  };

  const state = {
    archive: { days: [], updated_at_kst: "" },
    mode: "day", // "day" | "all" | "favorites"
    selectedDate: null,
    decade: null,
    country: null,
    tag: null,
    query: "",
    sort: "order",
    openEmbeds: new Set(),
    highlightId: null,
    favorites: loadFavorites(),
  };

  function loadFavorites() {
    try {
      const raw = JSON.parse(localStorage.getItem(FAV_KEY) || "{}");
      return raw && typeof raw === "object" ? raw : {};
    } catch {
      return {};
    }
  }

  function saveFavorites() {
    try {
      localStorage.setItem(FAV_KEY, JSON.stringify(state.favorites));
    } catch {
      /* ignore quota errors */
    }
  }

  function flagEmoji(code) {
    const c = (code || "XW").toUpperCase();
    if (c === "XW") return "🌐";
    if (c === "XE") return "🇪🇺";
    if (!/^[A-Z]{2}$/.test(c)) return "🎵";
    return String.fromCodePoint(...[...c].map((ch) => 0x1f1e6 + ch.charCodeAt(0) - 65));
  }

  function countryLabel(code) {
    const c = (code || "XW").toUpperCase();
    return `${flagEmoji(c)} ${COUNTRY_KO[c] || c}`;
  }

  function formatDuration(ms) {
    const sec = Math.max(0, Math.round((ms || 0) / 1000));
    const m = Math.floor(sec / 60);
    const s = String(sec % 60).padStart(2, "0");
    return `${m}:${s}`;
  }

  function showToast(msg) {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.classList.add("hidden"), 2400);
  }

  function allArchiveTracks() {
    const rows = [];
    for (const day of state.archive.days || []) {
      (day.tracks || []).forEach((t, idx) => {
        rows.push({ ...t, _date: day.date, _order: idx });
      });
    }
    return rows;
  }

  function baseTracks() {
    if (state.mode === "favorites") {
      return Object.values(state.favorites).sort((a, b) =>
        String(b._savedAt || "").localeCompare(String(a._savedAt || ""))
      );
    }
    if (state.mode === "all") {
      return allArchiveTracks();
    }
    const day = (state.archive.days || []).find((d) => d.date === state.selectedDate);
    if (!day) return [];
    return (day.tracks || []).map((t, idx) => ({ ...t, _date: day.date, _order: idx }));
  }

  function filteredTracks() {
    let list = baseTracks();
    if (state.decade) {
      const start = Number(state.decade);
      list = list.filter((t) => typeof t.year === "number" && t.year >= start && t.year < start + 10);
    }
    if (state.country) {
      list = list.filter((t) => (t.country || "XW").toUpperCase() === state.country);
    }
    if (state.tag) {
      list = list.filter((t) => (t.tags || []).includes(state.tag));
    }
    const q = state.query.trim().toLowerCase();
    if (q) {
      list = list.filter((t) => {
        const hay = [
          t.name,
          ...(t.artists || []),
          t.album,
          t.country,
          COUNTRY_KO[(t.country || "").toUpperCase()] || "",
          t.year ? String(t.year) : "",
          ...(t.tags || []),
        ]
          .join(" ")
          .toLowerCase();
        return hay.includes(q);
      });
    }

    const sorted = [...list];
    switch (state.sort) {
      case "obscure":
        sorted.sort((a, b) => (a.popularity ?? 999) - (b.popularity ?? 999));
        break;
      case "popular":
        sorted.sort((a, b) => (b.popularity ?? -1) - (a.popularity ?? -1));
        break;
      case "oldest":
        sorted.sort((a, b) => (a.year ?? 9999) - (b.year ?? 9999));
        break;
      case "newest":
        sorted.sort((a, b) => (b.year ?? 0) - (a.year ?? 0));
        break;
      case "duration":
        sorted.sort((a, b) => (b.duration_ms || 0) - (a.duration_ms || 0));
        break;
      default:
        break;
    }
    return sorted;
  }

  function renderKPIs() {
    const days = state.archive.days || [];
    const all = allArchiveTracks();
    const countries = new Set(all.map((t) => (t.country || "XW").toUpperCase()).filter((c) => c !== "XW"));
    const years = all.map((t) => t.year).filter((y) => typeof y === "number");
    const pops = all.map((t) => t.popularity).filter((p) => typeof p === "number");

    document.getElementById("kpi-days").textContent = `${days.length}일`;
    document.getElementById("kpi-tracks").textContent = `${all.length}곡`;
    document.getElementById("kpi-countries").textContent = `${countries.size}개국`;
    document.getElementById("kpi-years").textContent = years.length
      ? `${Math.min(...years)}~${Math.max(...years)}`
      : "-";
    document.getElementById("kpi-popularity").textContent = pops.length
      ? (pops.reduce((a, b) => a + b, 0) / pops.length).toFixed(1)
      : "-";
    document.getElementById("fav-badge").textContent = String(Object.keys(state.favorites).length);

    const upd = state.archive.updated_at_kst
      ? `최근 동기화: ${state.archive.updated_at_kst.replace("T", " ").slice(0, 16)} KST`
      : "아직 기록된 날짜가 없습니다";
    document.getElementById("last-updated").textContent = upd;
  }

  function renderDayBar() {
    const bar = document.getElementById("day-bar");
    bar.innerHTML = "";

    const allBtn = document.createElement("button");
    allBtn.type = "button";
    allBtn.className = `day-pill${state.mode === "all" ? " active" : ""}`;
    allBtn.textContent = `전체 아카이브 (${allArchiveTracks().length})`;
    allBtn.onclick = () => {
      state.mode = "all";
      render();
    };
    bar.appendChild(allBtn);

    (state.archive.days || []).forEach((day, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      const active = state.mode === "day" && state.selectedDate === day.date;
      btn.className = `day-pill${active ? " active" : ""}`;
      btn.textContent = idx === 0 ? `✨ ${day.date} (${day.count})` : `${day.date} (${day.count})`;
      btn.onclick = () => {
        state.mode = "day";
        state.selectedDate = day.date;
        render();
      };
      bar.appendChild(btn);
    });

    const favBtn = document.getElementById("btn-favorites-view");
    favBtn.classList.toggle("active", state.mode === "favorites");
    document.getElementById("fav-toolbar").classList.toggle("hidden", state.mode !== "favorites");
  }

  function renderAnalytics(sourceList) {
    // 1. Decades
    const decMap = new Map();
    for (const t of sourceList) {
      if (typeof t.year === "number") {
        const d = Math.floor(t.year / 10) * 10;
        decMap.set(d, (decMap.get(d) || 0) + 1);
      }
    }
    const decEl = document.getElementById("chart-decades");
    decEl.innerHTML = "";
    const decades = [...decMap.entries()].sort((a, b) => a[0] - b[0]);
    const maxDec = Math.max(1, ...decades.map((x) => x[1]));
    if (!decades.length) {
      decEl.innerHTML = '<span class="panel-hint">표시할 연도 데이터가 없습니다.</span>';
    } else {
      for (const [dec, cnt] of decades) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `bar-col${state.decade === dec ? " active" : ""}`;
        btn.onclick = () => {
          state.decade = state.decade === dec ? null : dec;
          render();
        };
        const c = document.createElement("span");
        c.className = "bar-count";
        c.textContent = String(cnt);
        const fill = document.createElement("div");
        fill.className = "bar-fill";
        fill.style.height = `${Math.max(8, Math.round((cnt / maxDec) * 96))}px`;
        const lbl = document.createElement("span");
        lbl.className = "bar-label";
        lbl.textContent = `${String(dec).slice(2)}s`;
        btn.append(c, fill, lbl);
        decEl.appendChild(btn);
      }
    }

    // 2. Countries
    const cMap = new Map();
    for (const t of sourceList) {
      const code = (t.country || "XW").toUpperCase();
      cMap.set(code, (cMap.get(code) || 0) + 1);
    }
    const cList = [...cMap.entries()].sort((a, b) => b[1] - a[1]).slice(0, 10);
    const maxC = Math.max(1, ...cList.map((x) => x[1]));
    const cEl = document.getElementById("chart-countries");
    cEl.innerHTML = "";
    if (!cList.length) {
      cEl.innerHTML = '<span class="panel-hint">표시할 국가 데이터가 없습니다.</span>';
    } else {
      for (const [code, cnt] of cList) {
        const row = document.createElement("button");
        row.type = "button";
        row.className = `rank-row${state.country === code ? " active" : ""}`;
        row.onclick = () => {
          state.country = state.country === code ? null : code;
          render();
        };
        const name = document.createElement("span");
        name.className = "rank-name";
        name.textContent = countryLabel(code);
        const track = document.createElement("div");
        track.className = "rank-track";
        const bar = document.createElement("div");
        bar.className = "rank-bar";
        bar.style.width = `${Math.round((cnt / maxC) * 100)}%`;
        track.appendChild(bar);
        const val = document.createElement("span");
        val.className = "rank-val";
        val.textContent = String(cnt);
        row.append(name, track, val);
        cEl.appendChild(row);
      }
    }

    // 3. Popularity tiers + Tag cloud
    const tiers = [
      { label: "초희귀 (0~9)", min: 0, max: 9, count: 0 },
      { label: "언더그라운드 (10~29)", min: 10, max: 29, count: 0 },
      { label: "인디·중견 (30~59)", min: 30, max: 59, count: 0 },
      { label: "인기곡 (60~100)", min: 60, max: 100, count: 0 },
    ];
    const tagMap = new Map();
    for (const t of sourceList) {
      if (typeof t.popularity === "number") {
        const tier = tiers.find((x) => t.popularity >= x.min && t.popularity <= x.max);
        if (tier) tier.count++;
      }
      for (const tag of t.tags || []) {
        tagMap.set(tag, (tagMap.get(tag) || 0) + 1);
      }
    }
    const maxTier = Math.max(1, ...tiers.map((x) => x.count));
    const popEl = document.getElementById("chart-popularity");
    popEl.innerHTML = "";
    for (const tier of tiers) {
      const row = document.createElement("div");
      row.className = "pop-row";
      const lbl = document.createElement("span");
      lbl.textContent = tier.label;
      const track = document.createElement("div");
      track.className = "pop-track";
      const fill = document.createElement("div");
      fill.className = "pop-fill";
      fill.style.width = `${Math.round((tier.count / maxTier) * 100)}%`;
      track.appendChild(fill);
      const val = document.createElement("span");
      val.className = "rank-val";
      val.textContent = `${tier.count}곡`;
      row.append(lbl, track, val);
      popEl.appendChild(row);
    }

    const cloudEl = document.getElementById("tag-cloud");
    cloudEl.innerHTML = "";
    const topTags = [...tagMap.entries()].sort((a, b) => b[1] - a[1]).slice(0, 14);
    if (!topTags.length) {
      cloudEl.innerHTML = '<span class="panel-hint">MusicBrainz 태그 없음</span>';
    } else {
      for (const [tag, cnt] of topTags) {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = `tag-chip${state.tag === tag ? " active" : ""}`;
        chip.textContent = `#${tag} (${cnt})`;
        chip.onclick = () => {
          state.tag = state.tag === tag ? null : tag;
          render();
        };
        cloudEl.appendChild(chip);
      }
    }
  }

  function renderActiveFilters() {
    const wrap = document.getElementById("active-filters");
    wrap.innerHTML = "";
    const chips = [];
    if (state.decade) chips.push({ label: `연대: ${state.decade}s ✕`, clear: () => (state.decade = null) });
    if (state.country) chips.push({ label: `국가: ${countryLabel(state.country)} ✕`, clear: () => (state.country = null) });
    if (state.tag) chips.push({ label: `태그: #${state.tag} ✕`, clear: () => (state.tag = null) });
    if (state.query.trim()) chips.push({ label: `검색: "${state.query.trim()}" ✕`, clear: () => { state.query = ""; document.getElementById("search-input").value = ""; } });

    wrap.classList.toggle("hidden", chips.length === 0);
    for (const c of chips) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "filter-chip";
      btn.textContent = c.label;
      btn.onclick = () => { c.clear(); render(); };
      wrap.appendChild(btn);
    }
  }

  function renderTracks(tracks) {
    const container = document.getElementById("track-list");
    container.innerHTML = "";
    document.getElementById("result-count").textContent = `${tracks.length}곡`;

    if (!tracks.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent =
        state.mode === "favorites"
          ? "아직 보관함에 저장된 곡이 없습니다. 마음에 드는 곡의 ☆ 버튼을 눌러 보관해 보세요!"
          : "조건에 맞는 곡이 없습니다.";
      container.appendChild(empty);
      return;
    }

    for (const t of tracks) {
      const card = document.createElement("article");
      const key = `${t._date || "fav"}:${t.id}`;
      card.className = `track-card${state.highlightId === t.id ? " highlight" : ""}`;
      card.dataset.trackId = t.id;

      const main = document.createElement("div");
      main.className = "track-main";

      const coverWrap = document.createElement("div");
      coverWrap.className = "cover-wrap";
      if (t.cover) {
        const img = document.createElement("img");
        img.src = t.cover;
        img.alt = `${t.album || t.name} 앨범 커버`;
        img.loading = "lazy";
        coverWrap.appendChild(img);
      } else {
        coverWrap.textContent = "🎵";
      }

      const info = document.createElement("div");
      info.className = "track-info";

      const titleRow = document.createElement("div");
      titleRow.className = "track-title-row";
      const title = document.createElement("h3");
      title.className = "track-title";
      title.textContent = t.name || "(제목 없음)";
      title.title = t.name || "";
      titleRow.appendChild(title);

      const artist = document.createElement("p");
      artist.className = "track-artist";
      artist.textContent = (t.artists || []).join(", ") || "Unknown Artist";

      const album = document.createElement("p");
      album.className = "track-album";
      album.textContent = t.album || "";

      const meta = document.createElement("div");
      meta.className = "track-meta";
      if (state.mode !== "day" && t._date) {
        meta.appendChild(makeBadge(t._date, "badge badge-date"));
      }
      if (t.year) meta.appendChild(makeBadge(`${t.year}년`));
      meta.appendChild(makeBadge(countryLabel(t.country)));
      if (t.duration_ms) meta.appendChild(makeBadge(formatDuration(t.duration_ms)));
      if (typeof t.popularity === "number") {
        const cls = t.popularity <= 15 ? "badge badge-gem" : "badge";
        meta.appendChild(makeBadge(`인기도 ${t.popularity}`, cls));
      }
      for (const tag of (t.tags || []).slice(0, 2)) {
        meta.appendChild(makeBadge(`#${tag}`));
      }

      info.append(titleRow, artist, album, meta);
      main.append(coverWrap, info);

      const actions = document.createElement("div");
      actions.className = "track-actions";
      const left = document.createElement("div");
      left.className = "action-group";

      const isFav = Boolean(state.favorites[t.id]);
      const favBtn = document.createElement("button");
      favBtn.type = "button";
      favBtn.className = `mini-btn${isFav ? " fav-on" : ""}`;
      favBtn.textContent = isFav ? "★ 보관됨" : "☆ 보관";
      favBtn.onclick = () => {
        if (state.favorites[t.id]) {
          delete state.favorites[t.id];
          showToast("보관함에서 제거했습니다.");
        } else {
          state.favorites[t.id] = { ...t, _savedAt: new Date().toISOString() };
          showToast(`"${t.name}" 보관함에 저장!`);
        }
        saveFavorites();
        render();
      };
      left.appendChild(favBtn);

      if (t.id) {
        const embedBtn = document.createElement("button");
        embedBtn.type = "button";
        const isOpen = state.openEmbeds.has(key);
        embedBtn.className = "mini-btn";
        embedBtn.textContent = isOpen ? "⏹ 닫기" : "▶ 미리듣기";
        embedBtn.onclick = () => {
          if (state.openEmbeds.has(key)) state.openEmbeds.delete(key);
          else state.openEmbeds.add(key);
          renderTracks(filteredTracks());
        };
        left.appendChild(embedBtn);
      }

      const right = document.createElement("div");
      right.className = "action-group";
      if (t.url) {
        const spLink = document.createElement("a");
        spLink.className = "mini-btn";
        spLink.href = t.url;
        spLink.target = "_blank";
        spLink.rel = "noopener noreferrer";
        spLink.textContent = "Spotify ↗";
        right.appendChild(spLink);
      }
      if (t.mbid) {
        const mbLink = document.createElement("a");
        mbLink.className = "mini-btn";
        mbLink.href = `https://musicbrainz.org/recording/${encodeURIComponent(t.mbid)}`;
        mbLink.target = "_blank";
        mbLink.rel = "noopener noreferrer";
        mbLink.textContent = "MB ↗";
        right.appendChild(mbLink);
      }

      actions.append(left, right);
      card.append(main, actions);

      if (t.id && state.openEmbeds.has(key)) {
        const ew = document.createElement("div");
        ew.className = "embed-wrap";
        const iframe = document.createElement("iframe");
        iframe.src = `https://open.spotify.com/embed/track/${encodeURIComponent(t.id)}?utm_source=generator&theme=0`;
        iframe.allow = "autoplay; clipboard-write; encrypted-media; fullscreen; picture-in-picture";
        iframe.loading = "lazy";
        ew.appendChild(iframe);
        card.appendChild(ew);
      }

      container.appendChild(card);
    }
  }

  function makeBadge(text, cls = "badge") {
    const s = document.createElement("span");
    s.className = cls;
    s.textContent = text;
    return s;
  }

  function render() {
    renderKPIs();
    renderDayBar();
    renderAnalytics(baseTracks());
    renderActiveFilters();
    renderTracks(filteredTracks());
  }

  function bindEvents() {
    document.getElementById("search-input").addEventListener("input", (e) => {
      state.query = e.target.value;
      render();
    });
    document.getElementById("sort-select").addEventListener("change", (e) => {
      state.sort = e.target.value;
      render();
    });
    document.getElementById("btn-favorites-view").addEventListener("click", () => {
      state.mode = state.mode === "favorites" ? "day" : "favorites";
      render();
    });
    document.getElementById("btn-roulette").addEventListener("click", () => {
      const pool = filteredTracks();
      if (!pool.length) {
        showToast("추첨할 곡이 없습니다.");
        return;
      }
      const pick = pool[Math.floor(Math.random() * pool.length)];
      const key = `${pick._date || "fav"}:${pick.id}`;
      state.highlightId = pick.id;
      state.openEmbeds.add(key);
      render();
      const el = document.querySelector(`[data-track-id="${CSS.escape(pick.id)}"]`);
      if (el) el.scrollIntoView({ behavior: "smooth", block: "center" });
      showToast(`🎲 오늘의 디깅: ${pick.name} — ${(pick.artists || []).join(", ")}`);
    });
    document.getElementById("btn-copy-uris").addEventListener("click", async () => {
      const uris = Object.values(state.favorites).map((t) => t.uri).filter(Boolean);
      if (!uris.length) {
        showToast("복사할 보관함 곡이 없습니다.");
        return;
      }
      try {
        await navigator.clipboard.writeText(uris.join("\n"));
        showToast(`Spotify URI ${uris.length}개 복사 완료! Spotify에서 Ctrl+V로 붙여넣으세요.`);
      } catch {
        showToast("클립보드 복사 권한을 확인해 주세요.");
      }
    });
    document.getElementById("btn-export-fav").addEventListener("click", () => {
      const data = Object.values(state.favorites);
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `daily-crate-favorites-${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      URL.revokeObjectURL(a.href);
      showToast("보관함 JSON을 저장했습니다.");
    });
  }

  async function init() {
    bindEvents();
    try {
      const res = await fetch("data/archive.json?t=" + Date.now(), { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = await res.json();
      state.archive = json && Array.isArray(json.days) ? json : { days: [] };
      if (state.archive.days.length > 0) {
        state.selectedDate = state.archive.days[0].date;
        state.mode = "day";
      } else {
        state.mode = "all";
      }
    } catch {
      state.archive = { days: [] };
      document.getElementById("last-updated").textContent = "아카이브 로딩 실패";
    }
    render();
  }

  init();
})();
