// vyber souboru s podklady (soubory, fotak, galerie, pretazeni mysi) – pouziva nove tema i pridani
// podkladu k existujicimu tematu. Fotky se pred odeslanim zmensi, aby nahravani bylo rychle.
import { esc } from "./dom.js";

export const MAX_FILES = 3; // tarif Zaklad – stejne jako MAX_FILES / MAX_UPLOAD_MB na backendu
export const MAX_MB = 5;
export const PHOTOS_PER_CALL = 8; // stejne jako na backendu – fotky cte AI po davkach
const DOCS = [".pdf", ".docx", ".pptx", ".txt", ".md"];
const PHOTOS = [".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"];
const PHOTO_MAX_SIDE = 2000; // fotky z mobilu zmensime, AI text precte i tak a nahravani je rychlejsi

const ext = (name) => (name.includes(".") ? name.slice(name.lastIndexOf(".")).toLowerCase() : "");
const size = (bytes) => (bytes < 1024 * 1024 ? `${Math.ceil(bytes / 1024)} kB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`);
const fileKey = (f) => `${f.name}|${f.size}|${f.lastModified}`;
export const isPhoto = (f) => PHOTOS.includes(ext(f.name)) || f.type.startsWith("image/");

/** Text pod vyberem souboru podle toho, jestli ma uzivatel limity. */
export const limitsText = (unlimited) =>
  unlimited ? "Premium: bez omezení počtu a velikosti" : `max. ${MAX_FILES} soubory po ${MAX_MB} MB (Premium bez omezení)`;

/** Jak dlouho cekat na odpoved: kazda davka fotek je jedno volani AI navic. PDF muze byt
 *  naskenovane (to pozna az backend) – pak ho AI cte jako fotky, proto se pocita taky. */
export const uploadTimeout = (files, aiTimeout) =>
  aiTimeout * (1 + Math.ceil(files.filter((f) => isPhoto(f) || ext(f.name) === ".pdf").length / PHOTOS_PER_CALL));

/** Zmensi fotku na max. PHOTO_MAX_SIDE px a ulozi ji jako JPEG. Kdyz to prohlizec neumi
 *  (napr. HEIC v Chromu), vrati puvodni soubor – backend HEIC prijme taky. */
async function shrinkPhoto(file, name) {
  try {
    const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
    const scale = Math.min(1, PHOTO_MAX_SIDE / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(bitmap.width * scale);
    canvas.height = Math.round(bitmap.height * scale);
    canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    bitmap.close();
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
    if (blob) return new File([blob], `${name}.jpg`, { type: "image/jpeg" });
  } catch {}
  return PHOTOS.includes(ext(file.name)) ? file : null;
}

/**
 * Napoji vyber souboru na prvky stranky.
 * `inputs` = <input type=file> (soubory, fotak, galerie), `drop` = plocha pro pretazeni,
 * `list` = <ul> se seznamem vybranych souboru, `onError(text)` = zobrazeni chyby,
 * `onChange(files)` = zavola se po kazde zmene, `isUnlimited()` = uzivatel bez limitu.
 * Vrati objekt s polem `files` (vybrane soubory) a funkci `clear()`.
 */
export function filePicker({ inputs, drop, list, onError, onChange = () => {}, isUnlimited = () => false }) {
  const picker = { files: [], clear };
  const added = new Set(); // puvodni soubory, ktere uz v seznamu jsou (fotky po zmenseni maji jine jmeno)
  let photoCount = 0;

  async function addFiles(newFiles) {
    onError("");
    const unlimited = isUnlimited();
    for (const original of [...newFiles]) {
      const key = fileKey(original);
      if (added.has(key)) continue;
      if (!unlimited && picker.files.length >= MAX_FILES) {
        onError(`Najednou jde nahrát nejvýš ${MAX_FILES} soubory (tarif Základ, Premium nemá omezení).`);
        break;
      }
      let f = original;
      if (isPhoto(original)) {
        f = await shrinkPhoto(original, `fotka-${photoCount + 1}`);
        if (!f) {
          onError(`„${original.name}“: tenhle typ obrázku neumím přečíst. Použij JPG nebo PNG.`);
          continue;
        }
        photoCount += 1;
      } else if (!DOCS.includes(ext(f.name))) {
        onError(`„${f.name}“: podporované jsou jen soubory PDF, DOCX, PPTX, TXT, MD a fotky.`);
        continue;
      }
      if (!unlimited && f.size > MAX_MB * 1024 * 1024) {
        onError(`„${original.name}“ je větší než ${MAX_MB} MB.`);
        continue;
      }
      added.add(key);
      f.key = key;
      picker.files.push(f);
    }
    render();
  }

  function render() {
    list.innerHTML = picker.files
      .map((f, i) => `
        <li class="flex items-center gap-2 rounded-md border border-line px-3 py-1.5">
          <span class="flex-1 truncate">${esc(f.name)}</span>
          <span class="text-xs text-muted">${size(f.size)}</span>
          <button type="button" class="text-muted hover:text-weak" data-remove="${i}" aria-label="Odebrat ${esc(f.name)}">✕</button>
        </li>`)
      .join("");
    onChange(picker.files);
  }

  function clear() {
    picker.files.length = 0;
    added.clear();
    render();
  }

  for (const el of inputs) {
    el.addEventListener("change", async () => {
      await addFiles(el.files);
      el.value = ""; // aby slo vybrat stejny soubor znovu
    });
  }
  list.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-remove]");
    if (!btn) return;
    const [removed] = picker.files.splice(Number(btn.dataset.remove), 1);
    added.delete(removed.key);
    render();
  });

  // pretazeni souboru mysi
  for (const type of ["dragenter", "dragover"]) {
    drop.addEventListener(type, (e) => {
      e.preventDefault();
      drop.classList.add("border-accent");
    });
  }
  for (const type of ["dragleave", "drop"]) {
    drop.addEventListener(type, () => drop.classList.remove("border-accent"));
  }
  drop.addEventListener("drop", (e) => {
    e.preventDefault();
    addFiles(e.dataTransfer.files);
  });

  return picker;
}
