"""Shared DOM extraction for Camoufox and WebSkrap Allegro crawlers."""
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

CONSENT_SELECTORS = (
    '[data-role="accept-consent"]',
    'button[data-role="accept-consent"]',
    'button:has-text("OK, zgadzam się")',
    'button:has-text("Przejdź do serwisu")',
)

EXTRACT_JS = r"""
() => {
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const money = (s) => {
    if (!s) return null;
    const m = clean(s).match(/(\d[\d  .]*,\d{2}|\d[\d  .]*)\s*(?:zł|PLN)/);
    if (!m) return null;
    const v = parseFloat(m[1].replace(/[  .]/g, '').replace(',', '.'));
    return Number.isFinite(v) ? v : null;
  };
  const aria = (card, re) =>
    Array.from(card.querySelectorAll('[aria-label]'))
      .map((e) => e.getAttribute('aria-label'))
      .find((l) => re.test(l)) || null;

  const KNOWN_BRANDS = [
    'Apple', 'Lenovo', 'HP', 'Dell', 'ASUS', 'Acer', 'MSI', 'Samsung', 'Huawei',
    'Xiaomi', 'Microsoft', 'LG', 'Gigabyte', 'Razer', 'Toshiba', 'Fujitsu',
    'Medion', 'Chuwi', 'Getac', 'Panasonic', 'Sony', 'Honor', 'Realme', 'Oppo',
    'Vivo', 'Motorola', 'Nokia', 'Garmin', 'Bose', 'JBL', 'Sony', 'Philips',
    'Bosch', 'Makita', 'DeWalt', 'Dyson', 'Karcher', 'Logitech', 'SteelSeries'
  ];

  const parseBrandAndModel = (title, specs) => {
    let brand = specs['Marka'] || specs['Producent'] || null;
    let model = specs['Model'] || specs['Kod producenta'] || specs['Seria'] || null;

    if (title) {
      // Remove leading generic category words in Polish
      const stripped = title
        .replace(/^(Laptop\s+biznesowy|Laptop\s+gamingowy|Laptop\s+2w1|Laptop\s+dotykowy|Laptop|Ultrabook|Notebook|Smartfon|Telefon|Tablet|Monitor|Komputer)\s+/i, '')
        .trim();

      if (!brand) {
        for (const kb of KNOWN_BRANDS) {
          const re = new RegExp('\\b' + kb + '\\b', 'i');
          if (re.test(stripped) || re.test(title)) {
            brand = kb;
            break;
          }
        }
      }
      if (!brand) {
        const firstToken = stripped.split(/\s+/)[0];
        if (firstToken && /^[A-Za-zÀ-ž0-9-]{2,20}$/.test(firstToken) && !/^\d/.test(firstToken)) {
          brand = firstToken;
        }
      }

      if (!model && brand) {
        const idx = stripped.toLowerCase().indexOf(brand.toLowerCase());
        if (idx !== -1) {
          const afterBrand = stripped.slice(idx + brand.length).trim();
          // Capture model tokens up to screen size (e.g. 15,6" / 14") or CPU/RAM specs
          const mMatch = afterBrand.match(/^([A-Za-z0-9][A-Za-z0-9\s.-]{1,28}?)(?=\s+(?:\d{1,2}[,.]\d|\d{1,2}\s*["']|Intel|AMD|Ryzen|Core|Celeron|Pentium|Apple\s+M|\d+\s*GB|FHD|IPS|SSD|Windows|dotykowy))/i);
          if (mMatch && clean(mMatch[1])) {
            model = clean(mMatch[1]);
          } else {
            const words = afterBrand.split(/\s+/).slice(0, 3).join(' ');
            if (words) model = words;
          }
        }
      }
    }
    return { brand, model };
  };

  const cards = Array.from(document.querySelectorAll('article'))
    .filter((a) => a.querySelector('a[href*="/produkt/"], a[href*="/oferta/"]'));

  return cards.map((card, i) => {
    const link = card.querySelector('a[href*="/produkt/"], a[href*="/oferta/"]');
    const raw = link ? link.href : null;
    let url = null, productId = null, offerId = null;
    if (raw) {
      const u = new URL(raw);
      offerId = u.searchParams.get('offerId');
      url = u.origin + u.pathname;
      const idm = u.pathname.match(/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/);
      productId = idm ? idm[1] : null;
    }

    const h = card.querySelector('h2, h3');
    const imgs = Array.from(card.querySelectorAll('img'));
    const productImg = imgs.find((im) => im.src && /allegroimg\.com\/s\d+\//.test(im.src)) || imgs[0] || null;
    const imageUrl = productImg ? productImg.src : null;
    const title = clean(h ? h.innerText : '') || (productImg ? clean(productImg.alt) : null) || null;

    // Extract all <dl><dt>...<dd>... parameter pairs on the card
    const specs = {};
    for (const dl of card.querySelectorAll('dl')) {
      const dts = Array.from(dl.querySelectorAll('dt')).map((e) => clean(e.innerText));
      const dds = Array.from(dl.querySelectorAll('dd')).map((e) => clean(e.innerText));
      for (let j = 0; j < Math.min(dts.length, dds.length); j++) {
        if (dts[j] && dds[j]) {
          specs[dts[j]] = dds[j];
        }
      }
    }

    const { brand, model } = parseBrandAndModel(title, specs);
    const condition = specs['Stan'] || null;

    // Seller logotype if present
    const sellerImg = imgs.find((im) => im.src && im.src.includes('seller-extras') && im.alt);
    const seller = sellerImg ? clean(sellerImg.alt) : null;

    const priceLabel = aria(card, /aktualna cena/);
    const withDelivery = Array.from(card.querySelectorAll('p, span, div'))
      .map((e) => clean(e.textContent))
      .find((t) => /^\d[\d\s.,]*\s*zł\s+z dostawą$/.test(t)) || null;

    const ratingLabel = aria(card, /na 5/);
    const rm = ratingLabel ? ratingLabel.match(/([\d,]+)\s*na 5,\s*(\d+)\s*ocen/) : null;

    const boughtLabel = aria(card, /kupiło ostatnio/);
    const bm = boughtLabel ? boughtLabel.match(/(\d+)/) : null;

    const deliveryLabel = aria(card, /^dostawa/);

    return {
      position: i + 1,
      product_id: productId,
      offer_id: offerId,
      title,
      brand,
      model,
      condition,
      seller,
      url,
      image_url: imageUrl,
      price: money(priceLabel),
      price_with_delivery: money(withDelivery),
      currency: priceLabel ? 'PLN' : null,
      rating: rm ? parseFloat(rm[1].replace(',', '.')) : null,
      review_count: rm ? parseInt(rm[2], 10) : null,
      bought_recently: bm ? parseInt(bm[1], 10) : null,
      super_seller: !!aria(card, /Super Sprzedawca/),
      smart: !!aria(card, /Allegro Smart/),
      delivery: deliveryLabel ? clean(deliveryLabel.replace(/\s*zobacz szczegóły\s*$/, '')) : null,
      sponsored: !!aria(card, /Promowane|Reklama/),
      specs,
    };
  });
}
"""


def select_top_comments(comments: list[dict[str, Any]], max_n: int) -> list[dict[str, Any]]:
    """Rank reviews by helpful/vote count (missing -> 0), stable, cap at max_n,
    and stamp 1-based position. Pure, unit-testable (no browser)."""
    def helpful_key(c: dict[str, Any]) -> float:
        hc = c.get("helpful_count")
        return float(hc) if isinstance(hc, (int, float)) else 0.0

    ranked = sorted(comments, key=helpful_key, reverse=True)
    out: list[dict[str, Any]] = []
    for i, c in enumerate(ranked[: max(0, max_n)]):
        item = dict(c)
        item["position"] = i + 1
        out.append(item)
    return out


def comment_targets(offers: list[dict[str, Any]], max_products: int) -> list[dict[str, Any]]:
    """Pick which offers get their comments scraped: those with a product url,
    capped at max_products. Bounds the comment phase so it cannot run away and
    jeopardise the already-collected listing data (best-effort guarantee)."""
    if max_products <= 0:
        return []
    out: list[dict[str, Any]] = []
    for o in offers:
        if o.get("url"):
            out.append(o)
            if len(out) >= max_products:
                break
    return out


# DOM extraction for product reviews (opinie). Heuristic/resilient: anchors on
# star-rating labels ("x na 5") and climbs to the smallest block that also holds
# review text. Selectors confirmed/refined during the implementation spike.
COMMENTS_JS = r"""
() => {
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const intOf = (s) => { const m = (s || '').match(/\d+/); return m ? parseInt(m[0], 10) : null; };

  const ratingEls = Array.from(document.querySelectorAll('[aria-label*="na 5"]'));
  const seen = new Set();
  const reviews = [];
  for (const rEl of ratingEls) {
    let node = rEl;
    for (let hops = 0; hops < 6 && node && node !== document.body; hops++) {
      node = node.parentElement;
      if (!node) break;
      const txt = clean(node.innerText);
      if (txt.length > 40 && txt.length < 2000) break;
    }
    if (!node || seen.has(node)) continue;
    seen.add(node);

    const label = rEl.getAttribute('aria-label') || '';
    const rm = label.match(/([\d,]+)\s*na 5/);
    const rating = rm ? parseFloat(rm[1].replace(',', '.')) : null;

    const full = clean(node.innerText);

    // Skip aggregate rating / CTA widgets that also carry a "x na 5" label but
    // are not individual reviews.
    if (/ocen produktu|oceny produktu|Napisz opini|wszystkie opinie|średnia ocena/i.test(full)
        && !/Treść recenzji|potwierdzona zakupem/i.test(full)) {
      continue;
    }

    const confirmed = /potwierdzona zakupem/i.test(full);

    // Strip Allegro UI labels/badges so content holds just the review body.
    let content = full;
    content = content.replace(/^.*?Treść recenzji\s*/is, '');
    content = content.replace(/\s*(Zalety|Plusy|Wady|Minusy)\b.*$/is, '');
    content = content.replace(/NAJBARDZIEJ POMOCNA/gi, '');
    content = content.replace(/Opinia potwierdzona zakupem/gi, '');
    content = clean(content) || full || null;

    // Helpful votes: Allegro renders "Czy ta opinia była pomocna?" with Tak/Nie
    // buttons carrying counts. Try the combined label first, then a "Tak (n)".
    let helpful = null;
    const texts = Array.from(node.querySelectorAll('button, span, a')).map((e) => clean(e.innerText));
    const combined = texts.find((t) => /(przydatn|pomocn)/i.test(t) && /\d/.test(t));
    if (combined) {
      helpful = intOf(combined);
    } else {
      const tak = texts.find((t) => /^Tak\b/i.test(t) && /\d/.test(t));
      if (tak) helpful = intOf(tak);
    }

    const dm = full.match(/\b(\d{1,2}\s+\p{L}+\s+\d{4}|\d{2}\.\d{2}\.\d{4})\b/u);

    const prosEl = Array.from(node.querySelectorAll('*'))
      .find((e) => /^(Zalety|Plusy)/i.test(clean(e.innerText)));
    const consEl = Array.from(node.querySelectorAll('*'))
      .find((e) => /^(Wady|Minusy)/i.test(clean(e.innerText)));

    const strong = node.querySelector('strong, h3, h4, [class*="author"], [class*="user"]');
    const author = strong ? clean(strong.innerText) : null;

    reviews.push({
      author: author || null,
      rating,
      content,
      review_date: dm ? dm[1] : null,
      confirmed_purchase: confirmed,
      helpful_count: helpful,
      pros: prosEl ? clean(prosEl.innerText) : null,
      cons: consEl ? clean(consEl.innerText) : null,
    });
  }
  return reviews;
}
"""

MORE_REVIEWS_SELECTORS = (
    'button:has-text("Pokaż więcej")',
    'button:has-text("Pokaż kolejne")',
    'button:has-text("więcej opinii")',
    'a:has-text("wszystkie opinie")',
)



def build_page_url(base_url: str, page_no: int) -> str:
    if page_no <= 1:
        return base_url
    parsed = urlparse(base_url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    qs["p"] = [str(page_no)]
    new_query = urlencode(qs, doseq=True)
    return urlunparse(parsed._replace(query=new_query))


