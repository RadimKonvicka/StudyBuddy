// Grafy pokroku jako SVG – bez knihovny, aby stránka zůstala malá.
// Sloupcový graf XP po dnech (přehled) a čárový graf zvládnutí tématu v čase (téma, učitel u žáka).
//
// Pravidla: jedna řada = barva aplikace (accent), bez legendy (co graf ukazuje, říká nadpis).
// Popisky a osy mají barvu textu, ne barvu dat. Hodnoty jsou vidět po najetí myší nebo šipkami
// na klávesnici (graf jde označit klávesou Tab) a vždy i v tabulce pod grafem.
// Třídy Tailwindu jsou napsané celé, aby je Tailwind našel (fill-accent, stroke-line…).

const AXIS = "fill-muted text-[11px]";

const shortDate = (d) => `${d.getDate()}. ${d.getMonth() + 1}.`;
const fromIso = (iso) => {
  const [y, m, d] = iso.slice(0, 10).split("-").map(Number);
  return new Date(y, m - 1, d);
};

/** „Hezké“ maximum osy a krok (1, 2, 5 × 10ⁿ), aby osa měla nejvýš 4 čísla. */
function niceScale(max) {
  if (max <= 0) return { top: 10, step: 5 };
  for (let pow = 1; ; pow *= 10) {
    for (const m of [1, 2, 5]) {
      const step = m * pow;
      if (Math.ceil(max / step) <= 4) return { top: Math.ceil(max / step) * step, step };
    }
  }
}

// --- Bublina s hodnotou (jedna pro celou stránku) ---

function tooltipEl() {
  let el = document.getElementById("chart-tip");
  if (!el) {
    el = document.createElement("div");
    el.id = "chart-tip";
    el.className = "fixed z-50 card px-3 py-2 text-sm shadow pointer-events-none";
    el.hidden = true;
    el.setAttribute("role", "status");
    document.body.append(el);
  }
  return el;
}

/** Hodnota tučně, popis pod ní – vše přes textContent (žádné HTML z dat). */
function showTip(value, detail, x, y) {
  const el = tooltipEl();
  el.replaceChildren();
  const strong = document.createElement("div");
  strong.className = "font-semibold";
  strong.textContent = value;
  const small = document.createElement("div");
  small.className = "text-xs text-muted";
  small.textContent = detail;
  el.append(strong, small);
  el.hidden = false;
  const box = el.getBoundingClientRect();
  const left = Math.min(Math.max(8, x - box.width / 2), window.innerWidth - box.width - 8);
  const top = y - box.height - 10 < 8 ? y + 14 : y - box.height - 10;
  el.style.left = `${left}px`;
  el.style.top = `${top}px`;
}

function hideTip() {
  tooltipEl().hidden = true;
}

/** Ovládání: myš najde nejbližší hodnotu podle X, Tab + šipky procházejí hodnoty. */
function interactive(svg, count, nearest, show, hide) {
  let current = null;
  const select = (i) => {
    current = Math.max(0, Math.min(count - 1, i));
    show(current);
  };
  svg.addEventListener("pointermove", (e) => {
    const rect = svg.getBoundingClientRect();
    select(nearest(e.clientX - rect.left));
  });
  svg.addEventListener("pointerleave", () => {
    current = null;
    hide();
  });
  svg.addEventListener("focus", () => select(count - 1));
  svg.addEventListener("blur", hide);
  svg.addEventListener("keydown", (e) => {
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      e.preventDefault();
      select((current ?? count - 1) + (e.key === "ArrowRight" ? 1 : -1));
    }
  });
}

/** Vykreslí graf teď a znovu, když se změní šířka (otočení mobilu, změna okna). */
function responsive(el, draw) {
  let width = 0;
  const run = () => {
    if (el.clientWidth && el.clientWidth !== width) {
      width = el.clientWidth;
      draw(width);
    }
  };
  run();
  new ResizeObserver(run).observe(el);
}

function tableView(head, rows, empty) {
  return `
    <details class="mt-2 text-sm">
      <summary class="text-muted cursor-pointer">Zobrazit jako tabulku</summary>
      ${rows.length ? `
        <table class="mt-2 w-full text-left tabular-nums">
          <thead class="text-muted"><tr>${head.map((h, i) => `<th class="py-1 ${i ? "text-right" : ""} font-normal">${h}</th>`).join("")}</tr></thead>
          <tbody class="divide-y divide-line">
            ${rows.map((r) => `<tr>${r.map((c, i) => `<td class="py-1 ${i ? "text-right" : ""}">${c}</td>`).join("")}</tr>`).join("")}
          </tbody>
        </table>` : `<p class="mt-2 text-muted">${empty}</p>`}
    </details>`;
}

// --- Sloupcový graf: XP po dnech ---

/** Sloupec se zaobleným horním koncem (4 px) a rovnou spodní hranou u osy. */
function columnPath(x, y, w, base) {
  const r = Math.min(4, w / 2, base - y);
  return `M${x},${base}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${base}Z`;
}

/**
 * @param {HTMLElement} el  kam graf vykreslit
 * @param {{day: string, xp: number, quizzes: number, cards: number}[]} days  od nejstaršího
 */
export function xpChart(el, days) {
  const H = 180, top = 12, bottom = 24, left = 32, right = 4;
  const { top: maxY, step } = niceScale(Math.max(...days.map((d) => d.xp)));
  const graph = document.createElement("div");
  el.replaceChildren(graph);
  el.insertAdjacentHTML(
    "beforeend",
    tableView(
      ["Den", "XP", "Testy", "Kartičky"],
      days.filter((d) => d.xp || d.quizzes || d.cards).reverse()
        .map((d) => [fromIso(d.day).toLocaleDateString("cs-CZ"), d.xp, d.quizzes, d.cards]),
      "Žádná aktivita.",
    ),
  );

  responsive(graph, (W) => {
    const plotW = W - left - right, plotH = H - top - bottom, base = top + plotH;
    const slot = plotW / days.length;
    const barW = Math.max(2, Math.min(24, slot - 2)); // 2px mezera mezi sloupci, nejvýš 24px
    const y = (v) => base - (v / maxY) * plotH;

    let grid = "";
    for (let v = 0; v <= maxY; v += step) {
      grid += `<line x1="${left}" x2="${W - right}" y1="${y(v)}" y2="${y(v)}" class="stroke-line" stroke-width="1"/>
        <text x="${left - 6}" y="${y(v) + 4}" text-anchor="end" class="${AXIS}">${v}</text>`;
    }
    let bars = "", labels = "";
    days.forEach((d, i) => {
      const x = left + i * slot + (slot - barW) / 2;
      if (d.xp > 0) bars += `<path d="${columnPath(x, y(d.xp), barW, base)}" class="fill-accent" data-i="${i}"/>`;
      // popisek dne: dnes a každý 7. den zpátky
      if ((days.length - 1 - i) % 7 === 0) {
        labels += `<text x="${x + barW / 2}" y="${H - 6}" text-anchor="middle" class="${AXIS}">${i === days.length - 1 ? "dnes" : shortDate(fromIso(d.day))}</text>`;
      }
    });
    const total = days.reduce((n, d) => n + d.xp, 0);
    graph.innerHTML = `
      <svg width="${W}" height="${H}" class="block outline-none focus-visible:ring-2 focus-visible:ring-accent rounded" tabindex="0"
        role="img" aria-label="Body XP za posledních ${days.length} dní, celkem ${total}. Šipkami procházíš dny.">
        ${grid}${bars}${labels}
        <line class="stroke-muted" stroke-width="1" y1="${top}" y2="${base}" visibility="hidden" data-cross/>
      </svg>`;

    const svg = graph.querySelector("svg");
    const cross = svg.querySelector("[data-cross]");
    interactive(
      svg,
      days.length,
      (px) => Math.floor((px - left) / slot),
      (i) => {
        const d = days[i];
        const cx = left + i * slot + slot / 2;
        cross.setAttribute("x1", cx);
        cross.setAttribute("x2", cx);
        cross.setAttribute("visibility", "visible");
        svg.querySelectorAll("path[data-i]").forEach((p) => p.classList.toggle("opacity-70", p.dataset.i === String(i)));
        const rect = svg.getBoundingClientRect();
        const parts = [`${d.quizzes} ${d.quizzes === 1 ? "test" : d.quizzes >= 2 && d.quizzes <= 4 ? "testy" : "testů"}`,
          `${d.cards} ${d.cards === 1 ? "kartička" : d.cards >= 2 && d.cards <= 4 ? "kartičky" : "kartiček"}`];
        showTip(`${d.xp} XP`, `${fromIso(d.day).toLocaleDateString("cs-CZ")} · ${parts.join(" · ")}`, rect.left + cx, rect.top + y(d.xp));
      },
      () => {
        cross.setAttribute("visibility", "hidden");
        svg.querySelectorAll("path[data-i]").forEach((p) => p.classList.remove("opacity-70"));
        hideTip();
      },
    );
  });
}

// --- Čárový graf: zvládnutí tématu v čase ---

/**
 * @param {HTMLElement} el
 * @param {{at: string, mastery: number}[]} history  body po jednotlivých testech, od nejstaršího
 */
export function masteryChart(el, history) {
  if (!history.length) {
    el.innerHTML = `<p class="text-sm text-muted">Graf se začne kreslit po prvním odevzdaném testu.</p>`;
    return;
  }
  const H = 160, top = 12, bottom = 22, left = 40, right = 44;
  const n = history.length;
  const graph = document.createElement("div");
  el.replaceChildren(graph);
  el.insertAdjacentHTML(
    "beforeend",
    tableView(
      ["Po testu", "Datum", "Zvládnutí"],
      history.map((h, i) => [`${i + 1}.`, new Date(h.at).toLocaleDateString("cs-CZ"), `${h.mastery} %`]).reverse(),
      "",
    ),
  );

  responsive(graph, (W) => {
    const plotW = W - left - right, plotH = H - top - bottom, base = top + plotH;
    const x = (i) => (n === 1 ? left + plotW / 2 : left + (i / (n - 1)) * plotW);
    const y = (v) => base - (v / 100) * plotH;

    // vodorovné čáry: 0 %, hranice „slabé“ (50 %) a „zvládnuté“ (80 %), 100 %
    const grid = [0, 50, 80, 100].map((v) => `
      <line x1="${left}" x2="${W - right}" y1="${y(v)}" y2="${y(v)}" class="stroke-line" stroke-width="1"/>
      <text x="${left - 6}" y="${y(v) + 4}" text-anchor="end" class="${AXIS}">${v} %</text>`).join("");
    const pts = history.map((h, i) => `${x(i)},${y(h.mastery)}`);
    const line = `M${pts.join("L")}`;
    const area = n > 1 ? `<path d="${line}L${x(n - 1)},${base}L${x(0)},${base}Z" class="fill-accent/10"/>` : "";
    const last = history[n - 1];
    const dates = n > 1
      ? `<text x="${x(0)}" y="${H - 4}" class="${AXIS}">${shortDate(new Date(history[0].at))}</text>
         <text x="${x(n - 1)}" y="${H - 4}" text-anchor="end" class="${AXIS}">${shortDate(new Date(last.at))}</text>`
      : "";

    graph.innerHTML = `
      <svg width="${W}" height="${H}" class="block outline-none focus-visible:ring-2 focus-visible:ring-accent rounded" tabindex="0"
        role="img" aria-label="Zvládnutí tématu po ${n} testech, naposledy ${last.mastery} %. Šipkami procházíš testy.">
        ${grid}${area}
        <path d="${line}" fill="none" class="stroke-accent" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>
        <circle cx="${x(n - 1)}" cy="${y(last.mastery)}" r="4" class="fill-accent stroke-surface" stroke-width="2"/>
        <text x="${x(n - 1) + 8}" y="${y(last.mastery) + 4}" class="fill-ink text-xs font-medium">${last.mastery} %</text>
        ${dates}
        <line class="stroke-muted" stroke-width="1" y1="${top}" y2="${base}" visibility="hidden" data-cross/>
        <circle r="4" class="fill-accent stroke-surface" stroke-width="2" visibility="hidden" data-dot/>
      </svg>`;

    const svg = graph.querySelector("svg");
    const cross = svg.querySelector("[data-cross]");
    const dot = svg.querySelector("[data-dot]");
    interactive(
      svg,
      n,
      (px) => (n === 1 ? 0 : Math.round(((px - left) / plotW) * (n - 1))),
      (i) => {
        const h = history[i];
        for (const [attr, val] of [["x1", x(i)], ["x2", x(i)]]) cross.setAttribute(attr, val);
        dot.setAttribute("cx", x(i));
        dot.setAttribute("cy", y(h.mastery));
        cross.setAttribute("visibility", "visible");
        dot.setAttribute("visibility", "visible");
        const rect = svg.getBoundingClientRect();
        showTip(`${h.mastery} %`, `po ${i + 1}. testu · ${new Date(h.at).toLocaleDateString("cs-CZ")}`, rect.left + x(i), rect.top + y(h.mastery));
      },
      () => {
        cross.setAttribute("visibility", "hidden");
        dot.setAttribute("visibility", "hidden");
        hideTip();
      },
    );
  });
}
