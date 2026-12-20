#!/usr/bin/env python3
"""
GitHub profil README görsellerini icmsamet.com kaynaklarından üretir.

Kaynak, sitenin reposu (icmsametWebSite). Hero metni, rakamlar, yorumlar,
işler, fontlar, maskot ve imza oradan okunur; README'deki görseller siteyle
aynı kalır. Sitede içerik değişince bu betiği yeniden çalıştır.

    python3 -m pip install fonttools brotli    # bir kez
    brew install webp                          # cwebp: düşünen maskot ve iş görselleri
    python3 tools/build-assets.py --site ../icmsametWebSite

Çıktı assets/ altına yazılır. SVG'ler kendi içinde tamdır: font ve görseller
gömülüdür, çünkü README'de <img> ile açılan SVG dışarıdan dosya yükleyemez.
Fontlar yalnızca kullanılan harflerle alt kümelenir, dosyalar küçük kalır.
Animasyonlar CSS ile yazılır ve prefers-reduced-motion açıksa hiç çalışmaz;
o durumda her şey son hâlinde, durağan görünür.
"""
import argparse
import base64
import html
import io
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from collections import defaultdict
from datetime import date
from pathlib import Path

try:
    from fontTools import subset
    from fontTools.ttLib import TTFont
    from fontTools.varLib import instancer
except ImportError:
    sys.exit("fontTools gerekli: python3 -m pip install fonttools brotli")

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets"

# Site tokenları: icmsametWebSite/public/assets/site.css :root ile aynı.
C = {
    "bg": "#FDF7F1", "bg2": "#F9EEE4", "card": "#FFFFFF",
    "ink": "#3E2D20", "ink2": "#6B5A4C",
    "bal": "#C69455", "bal2": "#D8AC72", "balDeep": "#A87A38",
    "balInk": "#875D1C", "balSoft": "#EBD3AE", "balTint": "#FBF2E4",
    "kum": "#C4A68B", "espSoft": "#E2D6C8", "line": "#EDE3D8", "onBal": "#1E1A17",
}
EASE = "cubic-bezier(.22,1,.36,1)"
EASE_S = "cubic-bezier(.4,0,.2,1)"
FONT_FILES = {"N": "nunito-var.woff2", "B": "baloo2-var.woff2"}  # N gövde, B başlık

SITE = None  # main() doldurur


# ---------------------------------------------------------------- site
class Site:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.assets = self.root / "public" / "assets"
        page = (self.root / "public" / "index.html").read_text("utf-8")
        m = re.search(r'id="icerik-gomulu">(.*?)</script>', page, re.S)
        if not m:
            sys.exit("index.html içinde gömülü içerik (#icerik-gomulu) bulunamadı")
        self.c = json.loads(m.group(1))

    def image(self, ref):
        """Site içi yol (/assets/...) ya da tam URL; ham baytları döner."""
        if ref.startswith("http"):
            with urllib.request.urlopen(ref, timeout=30) as r:
                return r.read()
        return (self.root / "public" / ref.lstrip("/")).read_bytes()


# ---------------------------------------------------------------- font
_inst = {}


def font(fam, wght):
    key = (fam, wght)
    if key not in _inst:
        f = TTFont(SITE.assets / FONT_FILES[fam])
        ax = next(a for a in f["fvar"].axes if a.axisTag == "wght")
        w = max(ax.minValue, min(ax.maxValue, wght))
        inst = instancer.instantiateVariableFont(f, {"wght": w})
        # Kaydederken head.modified güncellenmesin: içerik aynıysa çıktı da aynı kalsın,
        # yoksa her çalıştırma bütün SVG'leri "değişti" gösterir.
        inst.recalcTimestamp = False
        _inst[key] = inst
    return _inst[key]


def has_glyphs(s, fam, wght):
    cmap = font(fam, wght).getBestCmap()
    missing = sorted({ch for ch in s if ord(ch) not in cmap and not ch.isspace()})
    if missing:
        sys.exit(f"{fam}{wght} fontunda olmayan karakter: {missing!r} — metinde: {s!r}")


def measure(s, fam, wght, size, ls=0.0):
    f = font(fam, wght)
    cmap, hmtx, upm = f.getBestCmap(), f["hmtx"], f["head"].unitsPerEm
    return sum(hmtx[cmap[ord(ch)]][0] for ch in s) * size / upm + ls * len(s)


def wrap(s, fam, wght, size, maxw):
    lines, cur = [], ""
    for word in s.split():
        t = f"{cur} {word}".strip()
        if cur and measure(t, fam, wght, size) > maxw:
            lines.append(cur)
            cur = word
        else:
            cur = t
    if cur:
        lines.append(cur)
    return lines


def font_face(fam, wght, chars):
    buf = io.BytesIO()
    font(fam, wght).save(buf)
    buf.seek(0)
    f = TTFont(buf, recalcTimestamp=False)
    opt = subset.Options()
    opt.flavor = "woff2"
    sub = subset.Subsetter(opt)
    sub.populate(text="".join(sorted(chars)))
    sub.subset(f)
    out = io.BytesIO()
    f.flavor = "woff2"
    f.save(out)
    b64 = base64.b64encode(out.getvalue()).decode()
    return f'@font-face{{font-family:"{fam}{wght}";src:url(data:font/woff2;base64,{b64}) format("woff2")}}'


# ---------------------------------------------------------------- svg
def esc(s):
    return html.escape(s, quote=True)


def data_uri(b, mime="image/webp"):
    return f"data:{mime};base64,{base64.b64encode(b).decode()}"


def webp_size(b):
    kind = b[12:16]
    if kind == b"VP8X":
        return 1 + int.from_bytes(b[24:27], "little"), 1 + int.from_bytes(b[27:30], "little")
    if kind == b"VP8 ":
        return int.from_bytes(b[26:28], "little") & 0x3FFF, int.from_bytes(b[28:30], "little") & 0x3FFF
    if kind == b"VP8L":
        bits = int.from_bytes(b[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    sys.exit("WebP boyutu okunamadı")


def png_to_webp(path, height):
    if not shutil.which("cwebp"):
        sys.exit("cwebp gerekli: brew install webp")
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "o.webp"
        subprocess.run(["cwebp", "-quiet", "-q", "82", "-alpha_q", "90", "-resize", "0",
                        str(height), str(path), "-o", str(out)], check=True)
        return out.read_bytes()


def cover_webp(b, w, h):
    """CSS object-fit:cover gibi ortadan kırpar, w×h'ye indirir; küçük kaynak büyütülmez."""
    if not shutil.which("cwebp"):
        sys.exit("cwebp gerekli: brew install webp")
    sw, sh = webp_size(b)
    cw, ch = min(sw, round(sh * w / h)), min(sh, round(sw * h / w))
    size = ["-resize", str(w), str(h)] if cw > w else []
    with tempfile.TemporaryDirectory() as d:
        src, out = Path(d) / "i.webp", Path(d) / "o.webp"
        src.write_bytes(b)
        subprocess.run(["cwebp", "-quiet", "-q", "80", "-crop", str((sw - cw) // 2), str((sh - ch) // 2),
                        str(cw), str(ch), *size, str(src), "-o", str(out)], check=True)
        return out.read_bytes()


class Svg:
    def __init__(self, w, h, title):
        self.w, self.h, self.title = w, h, title
        self.defs, self.css, self.body = [], [], []
        self.chars = defaultdict(set)

    def text(self, x, y, txt, fam, wght, size, fill, anchor="start", ls=0, extra=""):
        has_glyphs(txt, fam, wght)
        self.chars[(fam, wght)].update(txt)
        a = f' text-anchor="{anchor}"' if anchor != "start" else ""
        l = f' letter-spacing="{ls}"' if ls else ""
        return (f'<text x="{x:.1f}" y="{y:.1f}" font-family="{fam}{wght},sans-serif" '
                f'font-size="{size:.2f}" fill="{fill}"{a}{l}{extra}>{esc(txt)}</text>')

    def render(self):
        faces = "".join(font_face(f, w, ch) for (f, w), ch in sorted(self.chars.items()))
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" height="{self.h}" '
                f'viewBox="0 0 {self.w} {self.h}" role="img" aria-label="{esc(self.title)}">'
                f'<title>{esc(self.title)}</title>'
                f'<style><![CDATA[{faces}{"".join(self.css)}]]></style>'
                f'<defs>{"".join(self.defs)}</defs>{"".join(self.body)}</svg>\n')


def motion(rules):
    """Animasyonlar yalnızca hareket tercihi kısıtlı değilse çalışır."""
    return "@media (prefers-reduced-motion:no-preference){" + rules + "}"


SHADOW = ('<filter id="sh" x="-20%" y="-30%" width="140%" height="190%">'
          '<feDropShadow dx="0" dy="1" stdDeviation="1" flood-color="#2a1a0c" flood-opacity=".06"/>'
          '<feDropShadow dx="0" dy="6" stdDeviation="7" flood-color="#2a1a0c" flood-opacity=".09"/>'
          '</filter>')

HONEY = ('<radialGradient id="honey" cx="32%" cy="22%" r="120%">'
         f'<stop offset="0" stop-color="{C["bal2"]}"/><stop offset=".56" stop-color="{C["bal"]}"/>'
         f'<stop offset="1" stop-color="{C["balDeep"]}"/></radialGradient>')


def fill_vars(s, v):
    return re.sub(r"\{\{(\w+)\}\}", lambda m: v[m.group(1)], s)


def stats_vars():
    """content.js'teki sayacHesapla ile aynı hesap."""
    rs = SITE.c["yorumlar"]["ogeler"]
    per = []
    for r in rs:
        d = [float(r[k]) for k in ("iletisim", "hizmet", "zamanlama") if k in r]
        per.append(sum(d) / len(d) if d else 5)
    return {
        "yil": str(date.today().year - 2018),
        "is": str(sum(w.get("tur") != "davet" for w in SITE.c["isler"]["ogeler"])),
        "yorum": str(len(rs)),
        "musteri": str(len({r["ad"] for r in rs})),
        "puan": f"{sum(per) / len(per):.2f}",
    }


# ---------------------------------------------------------------- hero
def hero(lang):
    c, v = SITE.c, stats_vars()
    W, X0, MAXW = 1200, 64, 640
    head = c["hero"]["baslik"][lang]
    s = Svg(W, 0, f"Samet İçim — {head}")  # yükseklik aşağıda, içerik ölçülünce
    b = s.body

    # Başlık: site *yıldız* ile vurguluyor; yoksa virgülden bölüp ikinci satır bal.
    if "*" in head:
        pre, em, post = re.match(r"(.*?)\*(.+?)\*(.*)", head).groups()
        lines = [pre.strip(), (em + post).strip()]
    elif ", " in head:
        i = head.index(", ") + 1
        lines = [head[:i], head[i + 1:]]
    else:
        lines = [head, ""]
    hs = min(58, MAXW / max(measure(t, "B", 800, 1) for t in lines if t))

    # ---- ölçüler: kartın yüksekliği metne göre çıkar, sitede metin uzayınca taşmaz
    y = 148
    y1 = y + 24 + hs * .86
    y2 = y1 + hs * 1.06
    lede = wrap(c["hero"]["aciklama"][lang], "N", 400, 17, MAXW)
    yl = y2 + 56
    top = yl + (len(lede) - 1) * 27 + 34

    gap, n = 14, len(c["rakamlar"])
    cw = (690 - (n - 1) * gap) / n
    stats = [(fill_vars(r["deger"][lang], v), wrap(fill_vars(r["etiket"][lang], v), "N", 700, 12.5, cw - 16))
             for r in c["rakamlar"]]
    vs = min(24, (cw - 22) / max(measure(val, "B", 800, 1) for val, _ in stats))
    ch = 58 + max(len(lab) for _, lab in stats) * 17
    H = s.h = max(540, round(top + ch + 44))

    s.defs += [f'<clipPath id="card"><rect width="{W}" height="{H}" rx="28"/></clipPath>', SHADOW]

    # ---- sağ: el sallayan maskot, bal dairenin içinden taşıyor. Oranlar site.css
    # .hero-maskot ile aynı: merkez görselin %60'ında, yarıçap genişliğin %47'si.
    # Dairenin merkez çizgisinin üstü serbest (baş ve el taşar), altı daireyle kesilir.
    wav = SITE.image("/assets/maskot/poz-el-sallayan.webp")
    mw, mh = webp_size(wav)
    k = mh / mw
    MW = min(400, (H - 48) / (k * .6 + .47))
    MH, R = MW * k, MW * .47
    CX = W - 44 - MW / 2
    my = H - 24 - (MH * .6 + R)
    CY = my + MH * .6
    s.defs.append(f'<clipPath id="fig"><rect x="0" y="{-H}" width="{W * 2}" height="{H + CY:.1f}"/>'
                  f'<circle cx="{CX:.1f}" cy="{CY:.1f}" r="{R:.1f}"/></clipPath>')
    b.append(f'<g clip-path="url(#card)"><rect width="{W}" height="{H}" fill="{C["bg"]}"/>')
    b.append(f'<g class="mr"><g class="fl"><g transform="rotate(-5 {CX:.1f} {my + MH / 2:.1f})">'
             f'<circle cx="{CX:.1f}" cy="{CY:.1f}" r="{R:.1f}" fill="{C["balSoft"]}"/>'
             f'<g clip-path="url(#fig)"><g class="wv"><image href="{data_uri(wav)}" '
             f'x="{CX - MW / 2:.1f}" y="{my:.1f}" width="{MW:.1f}" height="{MH:.1f}"/></g></g></g></g></g>')

    # ---- sol: imza, üst başlık, başlık, açıklama, rakamlar
    d = re.search(r'\sd="([^"]+)"', (SITE.assets / "imza.svg").read_text("utf-8")).group(1)
    SW = 168
    SH = SW * 381 / 1044
    s.defs.append(f'<clipPath id="sigc"><rect class="sigw" x="{X0 - 12}" y="26" '
                  f'width="{SW + 24}" height="{SH + 24}"/></clipPath>')
    b.append(f'<g clip-path="url(#sigc)"><svg x="{X0 - 6}" y="36" width="{SW}" height="{SH:.1f}" '
             f'viewBox="0 0 1044 381"><path fill="{C["ink"]}" fill-rule="evenodd" d="{d}"/></svg></g>')

    b.append(f'<g class="r" style="--d:80ms"><rect x="{X0}" y="{y - 5}" width="22" height="2" rx="1" '
             f'fill="{C["kum"]}"/>' + s.text(X0 + 34, y, c["hero"]["ustBaslik"][lang], "N", 800, 12.5,
                                             C["balInk"], ls=2.2) + "</g>")

    w2 = measure(lines[1], "B", 800, hs)
    b.append(f'<g class="r" style="--d:160ms">' + s.text(X0 - 2, y1, lines[0], "B", 800, hs, C["ink"])
             + s.text(X0 - 2, y2, lines[1], "B", 800, hs, C["balInk"])
             + f'<path class="ul" pathLength="1" d="M{X0} {y2 + 13:.1f}Q{X0 + w2 / 2:.1f} {y2 + 19:.1f} '
               f'{X0 + w2 - 4:.1f} {y2 + 10:.1f}" fill="none" stroke="{C["bal"]}" stroke-width="5" '
               f'stroke-linecap="round"/></g>')

    b.append('<g class="r" style="--d:240ms">'
             + "".join(s.text(X0, yl + i * 27, t, "N", 400, 17, C["ink2"]) for i, t in enumerate(lede))
             + "</g>")

    for i, (val, lab) in enumerate(stats):
        x = X0 + i * (cw + gap)
        # Etiketi tek satır olan kutu diğerleriyle aynı yükseklikte; içerik dikeyde ortalanır.
        oy = top + (ch - 58 - len(lab) * 17) / 2
        b.append(f'<g class="r" style="--d:{340 + i * 80}ms"><rect x="{x:.1f}" y="{top:.1f}" '
                 f'width="{cw:.1f}" height="{ch}" rx="18" fill="{C["card"]}" stroke="{C["line"]}" '
                 f'filter="url(#sh)"/>'
                 + s.text(x + cw / 2, oy + 35, val, "B", 800, vs, C["balInk"], anchor="middle")
                 + "".join(s.text(x + cw / 2, oy + 57 + j * 17, t, "N", 700, 12.5, C["ink2"], anchor="middle")
                           for j, t in enumerate(lab))
                 + "</g>")

    b.append("</g>")
    b.append(f'<rect x=".5" y=".5" width="{W - 1}" height="{H - 1}" rx="28" fill="none" stroke="{C["line"]}"/>')

    s.css.append(
        # Dönüş dairenin merkezinden: gövde daire kesiminin dışına hiç çıkmaz.
        f".wv{{transform-box:view-box;transform-origin:{CX:.1f}px {CY:.1f}px}}"
        + motion(
            f".r{{animation:rv .7s {EASE} both;animation-delay:var(--d,0ms)}}"
            f".mr{{animation:rise 1s {EASE} .25s both}}"
            ".fl{animation:fl 3.6s ease-in-out infinite alternate}"
            ".wv{animation:wv 6s ease-in-out 1.6s infinite}"
            f".sigw{{animation:yaz 1.6s {EASE_S} .15s both}}"
            f".ul{{stroke-dasharray:1 1;animation:ciz .9s {EASE_S} .8s both}}")
        + "@keyframes rv{from{opacity:0;transform:translateY(14px)}}"
          "@keyframes rise{from{opacity:0;transform:translateY(60px)}}"
          "@keyframes fl{to{transform:translateY(-8px)}}"
          "@keyframes wv{0%,58%,100%{transform:rotate(0)}64%{transform:rotate(-2.4deg)}"
          "70%{transform:rotate(2.2deg)}76%{transform:rotate(-1.8deg)}82%{transform:rotate(1.2deg)}"
          "88%{transform:rotate(0)}}"
          f"@keyframes yaz{{from{{transform:translateX(-{SW + 24}px)}}}}"
          "@keyframes ciz{from{stroke-dashoffset:1}to{stroke-dashoffset:0}}")
    return s.render()


# ---------------------------------------------------------------- akan şeritler
def lane(s, uid, cards, y, step, gap, reverse=False):
    """Dikişsiz akan kart satırı. Kartlar (0,0) köşesine göre çizilmiş gelir; ikinci
    kopya <use> ile basılır, gömülü görseller dosyada bir kez durur."""
    span = len(cards) * step
    inner = "".join(f'<g transform="translate({gap + i * step} {y})">{c}</g>' for i, c in enumerate(cards))
    s.css.append(motion(f".{uid}{{animation:kay-{uid} {span / 38:.0f}s linear infinite"
                        f"{' reverse' if reverse else ''}}}")
                 + f"@keyframes kay-{uid}{{to{{transform:translateX(-{span}px)}}}}")
    return f'<g class="{uid}"><g id="{uid}">{inner}</g><use href="#{uid}" x="{span}"/></g>'


def strip_frame(s, body, y0, y1):
    """Krem kart, kenarlarda yumuşak kesim (sitedeki .serit) ve ince çerçeve."""
    W, H = s.w, s.h
    s.defs += [f'<clipPath id="card"><rect width="{W}" height="{H}" rx="28"/></clipPath>',
               f'<linearGradient id="fl"><stop offset="0" stop-color="{C["bg"]}"/>'
               f'<stop offset="1" stop-color="{C["bg"]}" stop-opacity="0"/></linearGradient>',
               f'<linearGradient id="fr"><stop offset="0" stop-color="{C["bg"]}" stop-opacity="0"/>'
               f'<stop offset="1" stop-color="{C["bg"]}"/></linearGradient>']
    s.body.append(
        f'<g clip-path="url(#card)"><rect width="{W}" height="{H}" fill="{C["bg"]}"/>{body}'
        f'<rect x="0" y="{y0 - 8}" width="72" height="{y1 - y0 + 20}" fill="url(#fl)"/>'
        f'<rect x="{W - 72}" y="{y0 - 8}" width="72" height="{y1 - y0 + 20}" fill="url(#fr)"/></g>'
        f'<rect x=".5" y=".5" width="{W - 1}" height="{H - 1}" rx="28" fill="none" stroke="{C["line"]}"/>')


def card_bg(w, h, r):
    """Gölge filtre değil, düz şekil: sürekli akan şeritte filtre her karede yeniden hesaplanır."""
    return (f'<rect x="2" y="4" width="{w - 4}" height="{h}" rx="{r}" fill="#2a1a0c" opacity=".06"/>'
            f'<rect width="{w}" height="{h}" rx="{r}" fill="{C["card"]}" stroke="{C["line"]}"/>')


# ---------------------------------------------------------------- işler
def mixed(works):
    """Kategorileri orantılı serpiştirir. Site her açılışta karıştırıyor; burada sıra
    sabit kalmalı ki içerik değişmeden dosya değişmesin."""
    by = defaultdict(list)
    for w in works:
        by[w.get("kategori", "")].append(w)
    return [w for _, w in sorted(((i + .5) / len(g), w) for g in by.values() for i, w in enumerate(g))]


def fit_sentences(s, n, *font_args):
    """n satıra sığan tam cümleler; ilk cümle bile sığmıyorsa kelimeden kesilir."""
    out = ""
    for t in re.split(r'(?<=[.!?”])\s+(?=[0-9A-ZÇĞİÖŞÜ“])', " ".join(s.split())):
        if out and len(wrap(f"{out} {t}", *font_args)) > n:
            break
        out = f"{out} {t}".strip()
    lines = wrap(out, *font_args)
    if len(lines) > n:
        lines = lines[:n]
        lines[-1] = lines[-1].rstrip(".,;") + "…"
    return lines


def works(lang):
    ws = mixed([w for w in SITE.c["isler"]["ogeler"]
                if w.get("tur") != "davet" and w.get("gorsel") and not w.get("anaSayfaGizle")])
    names = ", ".join(w["baslik"][lang] for w in ws)
    W, CW, IH, G, R, P, TOP = 1200, 320, 180, 20, 20, 22, 28
    desc = [fit_sentences(w["aciklama"][lang], 3, "N", 400, 14.5, CW - 2 * P) for w in ws]
    CH = IH + 40 + max(map(len, desc)) * 21 + 42
    s = Svg(W, TOP + 2 * CH + G + TOP, f'{SITE.c["isler"]["baslik"][lang]}: {names}')
    s.defs.append(f'<clipPath id="ci"><path d="M0 {IH}V{R}A{R} {R} 0 0 1 {R} 0H{CW - R}'
                  f'A{R} {R} 0 0 1 {CW} {R}V{IH}Z"/></clipPath>')
    icons = set()

    def icon(w):
        """Yayınlandığı mağazanın ikonu (sitedeki bağlantı düğmesi)."""
        host = re.match(r"https?://(?:www\.)?([^/]+)", (w.get("baglantilar") or [""])[0])
        if not host:
            return ""
        key = host.group(1).replace(".", "-")
        f = SITE.assets / "ikon" / f"{key}.webp"
        if not f.exists():
            return ""
        if key not in icons:
            icons.add(key)
            s.defs.append(f'<image id="i-{key}" href="{data_uri(f.read_bytes())}" width="22" height="22"/>')
        return f'<use href="#i-{key}" x="{CW - P - 22}" y="{CH - 37}"/>'

    def card(w, lines):
        name, meta = w["baslik"][lang], (w.get("meta") or w.get("musteri") or "").strip()
        size = min(18.5, (CW - 2 * P) / measure(name, "B", 700, 1))
        img = cover_webp(SITE.image(w["gorsel"]), 512, 288)
        return (card_bg(CW, CH, R)
                + f'<image href="{data_uri(img)}" width="{CW}" height="{IH}" '
                  f'preserveAspectRatio="xMidYMid slice" clip-path="url(#ci)"/>'
                + s.text(P, IH + 32, name, "B", 700, size, C["ink"])
                + "".join(s.text(P, IH + 57 + j * 21, t, "N", 400, 14.5, C["ink2"]) for j, t in enumerate(lines))
                + (s.text(P, CH - 21, meta, "N", 700, 13, C["ink"]) if meta else "") + icon(w))

    cards = [card(w, d) for w, d in zip(ws, desc)]
    half = math.ceil(len(cards) / 2)
    strip_frame(s, lane(s, "r1", cards[:half], TOP, CW + G, G)
                + lane(s, "r2", cards[half:], TOP + CH + G, CW + G, G, reverse=True), TOP, TOP + 2 * CH + G)
    return s.render()


# ---------------------------------------------------------------- yorumlar
def reviews(lang):
    y = SITE.c["yorumlar"]
    W, CW, G, P, TOP = 1200, 340, 16, 20, 100
    LH = 21.5

    # Puan ve sipariş Bionluk profilindeki hâliyle (panelden). Yorum listesinden ortalama
    # hesaplanmaz: liste platformdan geride kalabiliyor, iki farklı puan çelişirdi.
    src, rate, orders = y["kaynak"], y["profilPuan"], y["profilSiparis"]
    parts = {
        "tr": [(src, 1), ("’ta ", 0), (f"{rate} ", 1), ("puan · ", 0), (f"{orders} ", 1), ("sipariş", 0)],
        "en": [(f"{rate} ", 1), ("rating · ", 0), (f"{orders} ", 1), ("orders on ", 0), (src, 1)],
    }[lang]

    # Aynı metin iki kez yazılmışsa bir kez göster
    seen, items = set(), []
    for r in (r for r in y["ogeler"] if r.get("yorum")):
        ym = r["yorum"] if isinstance(r["yorum"], dict) else {"tr": r["yorum"], "en": r["yorum"]}
        txt = " ".join(ym[lang].split())
        if txt.lower() not in seen:
            seen.add(txt.lower())
            items.append((wrap(txt, "N", 600, 14.5, CW - 2 * P), r["ad"], lang == "en" and ym["en"] != ym["tr"]))

    half = math.ceil(len(items) / 2)
    rows = [items[:half], items[half:]]
    # Yorum kesilmez: her satır kendi en uzun yorumuna göre yükselir.
    heights = [round(34 + max(len(ln) * LH + (20 if tr else 0) for ln, _, tr in row) + 46) for row in rows]
    s = Svg(W, TOP + sum(heights) + G + 28, f'{"".join(t for t, _ in parts)} — {y["baslik"][lang]}')

    x, badge = 92, ""
    for t, bold in parts:
        badge += s.text(x, 56, t.strip(), "N", 800 if bold else 600, 16, C["ink"] if bold else C["ink2"])
        x += measure(t, "N", 800 if bold else 600, 16)
    ico = (SITE.assets / "ikon" / "bionluk-com.webp").read_bytes()
    badge = (f'<g transform="translate(40 26)">{card_bg(round(x + 22 - 40), 48, 24)}</g>'
             f'<image href="{data_uri(ico)}" x="58" y="38" width="24" height="24"/>' + badge)

    def card(lines, ad, translated, h):
        end = 34 + len(lines) * LH
        note = ""
        if translated:  # alıntılar Türkçe yazıldı; İngilizcesi çeviri, sitede de böyle belirtiliyor
            note = s.text(P, end - 1, "Translated from Turkish", "N", 600, 11.5, C["ink2"],
                          extra=' font-style="italic" opacity=".75"')
            end += 20
        ly = end - 8
        name = "@" + (ad[:3] if len(ad) > 3 else ad[:1]) + "***"  # sitedeki adMaskele
        return (card_bg(CW, h, 18)
                + "".join(s.text(P, 34 + j * LH, t, "N", 600, 14.5, C["ink"]) for j, t in enumerate(lines)) + note
                + f'<path d="M{P} {ly:.1f}H{CW - P}" stroke="{C["line"]}"/>'
                  f'<circle cx="{P + 13}" cy="{ly + 24:.1f}" r="13" fill="#F3EDE5"/>'
                + s.text(P + 13, ly + 28.5, ad[:1].upper(), "B", 800, 13, C["ink"], anchor="middle")
                + s.text(P + 35, ly + 28.5, name, "N", 800, 13, C["ink2"])
                + s.text(CW - P, ly + 28.5, src, "N", 700, 12, C["ink2"], anchor="end"))

    tops = [TOP, TOP + heights[0] + G]
    body = "".join(lane(s, f"r{i + 1}", [card(*it, h) for it in row], t, CW + G, G, reverse=bool(i))
                   for i, (row, h, t) in enumerate(zip(rows, heights, tops)))
    strip_frame(s, badge + body, TOP, tops[1] + heights[1])
    return s.render()


# ---------------------------------------------------------------- düşünen maskot
def thinking():
    W, H = 320, 360
    s = Svg(W, H, "Samet'in maskotu düşünüyor, sonra aklına fikir geliyor")
    s.defs.append(HONEY)
    b = s.body
    cx = 128
    b.append(f'<circle cx="{cx}" cy="232" r="112" fill="url(#honey)" opacity=".9"/>')

    FH = 318
    # 3. kare daha geniş ve yüzü sağa dönük; kafa aynı yerde kalsın diye sola alınır.
    for i, dx in ((1, 0), (2, 0), (3, -14)):
        img = png_to_webp(SITE.root / "maskot" / f"maskot-dusunen-{i}.png", FH * 2)
        w, h = webp_size(img)
        fw = FH * w / h
        b.append(f'<image class="f f{i}" href="{data_uri(img)}" x="{cx - fw / 2 + dx:.1f}" '
                 f'y="{H - FH - 4}" width="{fw:.1f}" height="{FH}"/>')

    # Düşünce balonu: önce dış çizgi, sonra beyaz dolgu üstüne; iç kesişimler görünmez.
    puffs = [(236, 46, 20), (258, 32, 24), (284, 44, 21), (268, 60, 18), (244, 62, 16)]
    b.append('<g class="bal-on">'
             + f'<circle cx="199" cy="97" r="4.5" fill="#fff" stroke="{C["espSoft"]}" stroke-width="2"/>'
             + f'<circle cx="214" cy="77" r="7" fill="#fff" stroke="{C["espSoft"]}" stroke-width="2"/>'
             + "".join(f'<circle cx="{x}" cy="{y}" r="{r}" fill="#fff" stroke="{C["espSoft"]}" '
                       f'stroke-width="4"/>' for x, y, r in puffs)
             + "".join(f'<circle cx="{x}" cy="{y}" r="{r}" fill="#fff"/>' for x, y, r in puffs)
             + "</g>")
    b.append('<g class="dots">' + "".join(
        f'<circle class="d d{k}" cx="{246 + k * 15}" cy="47" r="4.5" fill="{C["balInk"]}"/>'
        for k in range(3)) + "</g>")
    # Ampul: fikir geldi
    bx, by = 261, 42
    rays = "".join(
        f'<path d="M{bx + 16 * math.cos(a):.1f} {by + 16 * math.sin(a):.1f}'
        f'L{bx + 21 * math.cos(a):.1f} {by + 21 * math.sin(a):.1f}"/>'
        for a in (math.radians(d) for d in (-150, -115, -90, -65, -30)))
    b.append(f'<g class="bulb"><circle cx="{bx}" cy="{by}" r="15" fill="#FBE3B0" opacity=".7"/>'
             f'<circle cx="{bx}" cy="{by}" r="9.5" fill="#F2B544"/>'
             f'<circle cx="{bx - 3}" cy="{by - 3}" r="2.6" fill="#fff" opacity=".8"/>'
             f'<rect x="{bx - 5}" y="{by + 8}" width="10" height="7" rx="2" fill="{C["ink"]}"/>'
             f'<g stroke="{C["balInk"]}" stroke-width="2.4" stroke-linecap="round">{rays}</g></g>')

    s.css.append(
        f".bulb{{transform-box:view-box;transform-origin:{bx}px {by}px;opacity:0}}"
        ".f2,.f3{opacity:0}"
        + motion(
            ".f1{animation:k1 9s infinite}.f2{animation:k2 9s infinite}.f3{animation:k3 9s infinite}"
            ".dots{animation:nok 9s infinite}"
            ".d{transform-box:view-box;animation:zip 1.1s ease-in-out infinite}"
            ".d1{animation-delay:.15s}.d2{animation-delay:.3s}"
            f".bulb{{animation:amp 9s {EASE} infinite}}")
        + "@keyframes k1{0%,31%{opacity:1}33%,98%{opacity:0}100%{opacity:1}}"
          "@keyframes k2{0%,31%{opacity:0}33%,64%{opacity:1}66%,100%{opacity:0}}"
          "@keyframes k3{0%,64%{opacity:0}66%,98%{opacity:1}100%{opacity:0}}"
          "@keyframes nok{0%,64%{opacity:1}67%,97%{opacity:0}100%{opacity:1}}"
          "@keyframes zip{0%,60%,100%{transform:translateY(0)}30%{transform:translateY(-5px)}}"
          "@keyframes amp{0%,65%{opacity:0;transform:scale(.4)}70%{opacity:1;transform:scale(1.12)}"
          "74%,95%{opacity:1;transform:scale(1)}98%,100%{opacity:0;transform:scale(.9)}}")
    return s.render()


# ---------------------------------------------------------------- düğmeler
def slug(s):
    s = s.lower().translate(str.maketrans("çğıöşüâî", "cgiosuai"))
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def button(label, primary, arrow=False):
    size, pad, h = 15, 24, 46
    has_glyphs(label, "N", 800)
    tw = measure(label, "N", 800, size)
    w = pad + tw + (26 if arrow else 0) + pad
    s = Svg(round(w + 2), h + 2, label)
    fg = C["onBal"] if primary else C["ink"]
    s.body.append(f'<rect x="1" y="1" width="{w:.1f}" height="{h}" rx="{h / 2}" '
                  f'fill="{C["bal"] if primary else C["card"]}" '
                  f'stroke="{C["balDeep"] if primary else C["espSoft"]}" stroke-width="1.2"/>')
    s.body.append(s.text(1 + pad, 1 + h / 2 + 5.3, label, "N", 800, size, fg))
    if arrow:
        ax = 1 + pad + tw + 12
        ay = 1 + h / 2
        s.body.append(f'<path d="M{ax:.1f} {ay}h13m-5-5 5 5-5 5" fill="none" stroke="{fg}" '
                      f'stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>')
    return s.render()


# ---------------------------------------------------------------- main
def write(rel, data):
    p = OUT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        p.write_text(data, "utf-8")
    else:
        p.write_bytes(data)
    print(f"  {p.relative_to(ROOT)}  {p.stat().st_size / 1024:.0f} KB")


def main():
    global SITE
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--site", default=str(ROOT.parent / "icmsametWebSite"),
                    help="icmsametWebSite reposunun yolu")
    SITE = Site(ap.parse_args().site)

    print("assets/")
    for lang in ("en", "tr"):
        write(f"hero-{lang}.svg", hero(lang))
        write(f"work-{lang}.svg", works(lang))
        write(f"reviews-{lang}.svg", reviews(lang))
    write("mascot-thinking.svg", thinking())

    for src, dst in (("hakkimda", "about"), ("maskot-tam", "full")):
        write(f"mascot/{dst}.webp", SITE.image(f"/assets/maskot/{src}.webp"))

    for lang in ("en", "tr"):
        write(f"button/start-{lang}.svg", button(SITE.c["iletisim"]["baslik"][lang], True, arrow=True))
    for name in ("icmsamet.com", "LinkedIn", "Instagram", "YouTube", "TikTok"):
        write(f"button/{slug(name)}.svg", button(name, False))

    v = stats_vars()
    y = SITE.c["yorumlar"]
    print(f"\nrakamlar: {v['yil']} yıl · {v['is']} iş · {v['yorum']} yorum · "
          f"{y['kaynak']} {y['profilPuan']} puan, {y['profilSiparis']} sipariş")


if __name__ == "__main__":
    main()
