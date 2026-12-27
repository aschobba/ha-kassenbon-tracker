const GALLERY_SHOTS = [
  {
    src: "images/01-overview-dashboard.png",
    caption:
      "Übersicht mit 6 KPI-Karten (Ø Woche / Monat / Jahr), nach Kategorien gestapeltem Kostenverlauf inkl. Durchschnittslinie, Kategorie-Donut und Händler-Ranking.",
  },
  {
    src: "images/02-receipt-detail-modal.png",
    caption:
      "Einkaufsdetails: Einzelpositionen prüfen, Produktgruppen & Kategorien anpassen und per Haken „Als Regel merken“ dauerhaft für zukünftige Bons speichern.",
  },
  {
    src: "images/03-products-overview.png",
    caption:
      "Artikel & Produktgruppen: Automatische Gruppierung über Supermärkte hinweg mit Kaufhäufigkeit, Ø-Preis, Preisspanne und Preistrend.",
  },
  {
    src: "images/04-product-price-history.png",
    caption:
      "Preisverlauf pro Produktgruppe: Verfolge Preisentwicklungen (Inflationstracker) über REWE, LIDL, Kaufland, EDEKA & ALDI hinweg.",
  },
  {
    src: "images/05-sync-ha-sensors.png",
    caption:
      "Sync & Home Assistant Sensoren: Drag & Drop PDF-Upload, IMAP-/Ordner-/Archiv-Status, Sync-Verlauf und Live-Status aller 8 sensor.kassenbon_*-Entitäten.",
  },
];

const YAML_SNIPPETS = {
  dashboard: `type: vertical-stack
cards:
  - type: entities
    title: Einkaufs- & Lebensmittelkosten
    entities:
      - entity: sensor.kassenbon_ausgaben_woche
        name: Diese Woche
      - entity: sensor.kassenbon_ausgaben_monat
        name: Dieser Monat
      - entity: sensor.kassenbon_durchschnitt_woche
        name: Ø pro Woche
      - entity: sensor.kassenbon_durchschnitt_monat
        name: Ø pro Monat
      - entity: sensor.kassenbon_durchschnitt_jahr
        name: Ø pro Jahr
      - entity: sensor.kassenbon_letzter_einkauf
        name: Letzter Einkauf

  - type: markdown
    title: Kategorien (Aktueller Monat)
    content: >
      {% set cats = state_attr('sensor.kassenbon_ausgaben_monat', 'kategorien') or {} %}
      {% if cats | length == 0 %}
        Noch keine Ausgaben in diesem Monat.
      {% else %}
      | Kategorie | Ausgaben |
      | :--- | ---: |
      {% for name, amount in cats.items() -%}
      | {{ name }} | **{{ '%.2f' | format(amount) | replace('.', ',') }} €** |
      {% endfor %}
      {% endif %}`,

  budget: `alias: "Kassenbon: Monatsbudget-Warnung"
description: "Benachrichtigt dich, sobald die Monatsausgaben 500 € überschreiten."
trigger:
  - platform: numeric_state
    entity_id: sensor.kassenbon_ausgaben_monat
    above: 500
action:
  - service: notify.notify
    data:
      title: "Monatsbudget erreicht"
      message: >
        Deine Einkaufsausgaben in diesem Monat liegen aktuell bei
        {{ states('sensor.kassenbon_ausgaben_monat') }} €
        (Ø Monat: {{ states('sensor.kassenbon_durchschnitt_monat') }} €).
mode: single`,

  weekly: `alias: "Kassenbon: Wöchentlicher Rückblick"
trigger:
  - platform: time
    at: "20:00:00"
condition:
  - condition: time
    weekday:
      - sun
action:
  - service: notify.notify
    data:
      title: "Einkaufskosten diese Woche"
      message: >
        Diese Woche: {{ states('sensor.kassenbon_ausgaben_woche') }} €
        (Ø Woche: {{ states('sensor.kassenbon_durchschnitt_woche') }} €).
        Aktueller Monat: {{ states('sensor.kassenbon_ausgaben_monat') }} €.
mode: single`,
};

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add("hidden"), 2800);
}

async function copyText(text, successMsg) {
  try {
    await navigator.clipboard.writeText(text);
    showToast(successMsg);
  } catch {
    showToast("Bitte manuell kopieren.");
  }
}

document.addEventListener("DOMContentLoaded", () => {
  // Theme toggle
  const savedTheme = localStorage.getItem("kt_docs_theme") || "dark";
  document.documentElement.setAttribute("data-theme", savedTheme);
  document.getElementById("themeToggle").addEventListener("click", () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("kt_docs_theme", next);
  });

  // Repo URL copy
  document.querySelectorAll("[data-copy-target]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = document.getElementById(btn.dataset.copyTarget);
      if (target) copyText(target.textContent.trim(), "Repository-URL kopiert!");
    });
  });

  // Screenshot gallery
  const mainImg = document.getElementById("galleryMainImg");
  const capText = document.getElementById("galleryCaptionText");
  let activeShot = 0;

  function selectShot(idx) {
    activeShot = idx;
    const item = GALLERY_SHOTS[idx];
    if (!item) return;
    mainImg.src = item.src;
    mainImg.dataset.caption = item.caption;
    capText.textContent = item.caption;
    document.querySelectorAll(".g-tab").forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.shot) === idx);
    });
  }

  document.querySelectorAll(".g-tab").forEach((btn) => {
    btn.addEventListener("click", () => selectShot(Number(btn.dataset.shot)));
  });

  // Lightbox
  const lightbox = document.getElementById("lightbox");
  const lbImg = document.getElementById("lightboxImg");
  const lbCap = document.getElementById("lightboxCaption");

  function openLightbox(src, caption) {
    lbImg.src = src;
    lbCap.textContent = caption || "";
    lightbox.classList.remove("hidden");
  }

  document.querySelectorAll(".zoomable").forEach((img) => {
    img.addEventListener("click", () => openLightbox(img.src, img.dataset.caption || img.alt));
  });
  document.getElementById("btnZoomShot").addEventListener("click", () => {
    openLightbox(GALLERY_SHOTS[activeShot].src, GALLERY_SHOTS[activeShot].caption);
  });
  document.getElementById("lightboxClose").addEventListener("click", () => lightbox.classList.add("hidden"));
  lightbox.addEventListener("click", (e) => {
    if (e.target === lightbox) lightbox.classList.add("hidden");
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") lightbox.classList.add("hidden");
  });

  // YAML tabs
  const yamlBlock = document.getElementById("yamlCodeBlock");
  let currentYaml = "dashboard";
  function renderYaml(key) {
    currentYaml = key;
    yamlBlock.textContent = YAML_SNIPPETS[key] || "";
    document.querySelectorAll(".c-tab").forEach((b) => {
      b.classList.toggle("active", b.dataset.yaml === key);
    });
  }
  renderYaml("dashboard");
  document.querySelectorAll(".c-tab").forEach((btn) => {
    btn.addEventListener("click", () => renderYaml(btn.dataset.yaml));
  });
  document.getElementById("btnCopyYaml").addEventListener("click", () => {
    copyText(YAML_SNIPPETS[currentYaml], "YAML in die Zwischenablage kopiert!");
  });
});
