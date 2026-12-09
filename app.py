import os, re, io, json, time, hashlib, logging
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageOps, ImageEnhance
from flask import Flask, jsonify, render_template, request

app = Flask(__name__)
logging.basicConfig(level=logging.INFO)
CHANNEL = os.getenv('TELEGRAM_CHANNEL', 'eme_links').strip().lstrip('@').replace('https://t.me/s/', '').replace('https://t.me/', '').strip('/')
DATA_FILE = os.getenv('DATA_FILE', 'catalog.json')
MEDIA_DIR = os.getenv('MEDIA_DIR', 'static/products')
BASE = 'https://t.me/s/' + CHANNEL
HEADERS = {'User-Agent': 'Mozilla/5.0 (compatible; EMEFinder/1.0; +https://t.me/s/' + CHANNEL + ')'}
os.makedirs(MEDIA_DIR, exist_ok=True)


def get_price(text):
    # Match prices explicitly written with currency symbols/codes; avoid guessing.
    patterns = [r'(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:€|eur\b)', r'(?:€|eur\s*)(\d{1,4}(?:[.,]\d{1,2})?)']
    for pat in patterns:
        m = re.search(pat, text or '', re.I)
        if m:
            try:
                return float(m.group(1).replace(',', '.'))
            except ValueError:
                pass
    return None


def image_url_from(node):
    el = node.select_one('.tgme_widget_message_photo_wrap')
    if not el:
        el = node.select_one('.tgme_widget_message_video_thumb')
    if not el:
        return None
    style = el.get('style', '')
    m = re.search(r"url\(['\"]?(.*?)['\"]?\)", style)
    if m:
        return m.group(1).replace('&amp;', '&')
    return el.get('href')


def ocr_image(path):
    try:
        import pytesseract
        im = Image.open(path).convert('RGB')
        im = ImageOps.grayscale(im)
        im = ImageOps.autocontrast(im)
        im = ImageEnhance.Contrast(im).enhance(1.7)
        # OCR is optional at runtime; if Tesseract binary is missing, return empty.
        return pytesseract.image_to_string(im, config='--psm 11')
    except Exception as e:
        logging.warning('OCR unavailable or failed: %s', e)
        return ''


def fetch_page(url):
    r = requests.get(url, headers=HEADERS, timeout=25)
    if r.status_code != 200:
        raise RuntimeError(f'Telegram respondió HTTP {r.status_code}.')
    if 'tgme_widget_message' not in r.text:
        raise RuntimeError('Telegram no ha entregado publicaciones públicas. Puede que el canal no tenga vista web disponible o que Telegram esté bloqueando la consulta.')
    return BeautifulSoup(r.text, 'html.parser')


def extract_posts(max_posts=200):
    url = BASE
    seen_ids, products = set(), []
    pages = 0
    while url and len(products) < max_posts and pages < 30:
        soup = fetch_page(url)
        nodes = soup.select('.tgme_widget_message')
        if not nodes:
            break
        min_id = None
        for node in nodes:
            data_post = node.get('data-post', '')
            post_id = data_post.rsplit('/', 1)[-1] if data_post else ''
            if post_id.isdigit():
                min_id = int(post_id) if min_id is None else min(min_id, int(post_id))
            if not post_id or post_id in seen_ids:
                continue
            seen_ids.add(post_id)
            text_el = node.select_one('.tgme_widget_message_text')
            caption = text_el.get_text(' ', strip=True) if text_el else ''
            links = []
            if text_el:
                for a in text_el.select('a[href]'):
                    href = a.get('href', '')
                    if href.startswith('http') and 't.me/' not in href:
                        links.append(href)
            # Keep source post link as a separate, reliable reference.
            post_link = 'https://t.me/' + data_post if data_post else ''
            photo_url = image_url_from(node)
            photo_path, photo_hash, ocr = '', '', ''
            if photo_url:
                try:
                    img_resp = requests.get(photo_url, headers=HEADERS, timeout=25)
                    img_resp.raise_for_status()
                    raw = img_resp.content
                    photo_hash = hashlib.sha256(raw).hexdigest()
                    ext = '.jpg'
                    try:
                        im = Image.open(io.BytesIO(raw))
                        ext = '.png' if im.format == 'PNG' else '.jpg'
                    except Exception:
                        pass
                    filename = photo_hash + ext
                    fullpath = os.path.join(MEDIA_DIR, filename)
                    if not os.path.exists(fullpath):
                        with open(fullpath, 'wb') as f: f.write(raw)
                    photo_path = '/' + fullpath.replace('\\', '/')
                    ocr = ocr_image(fullpath)
                except Exception as e:
                    logging.warning('Could not download photo for %s: %s', post_id, e)
            combined = caption + '\n' + ocr
            price = get_price(combined)
            # Do not hallucinate product names: use the caption if present, otherwise label it as unidentified.
            name = caption[:100].strip() if caption else ''
            if not name:
                name = 'Producto sin nombre (publicación ' + post_id + ')'
            # Deduplicate identical images and near-identical caption/price entries.
            dedupe_key = photo_hash or hashlib.sha256((re.sub(r'\W+', '', name.lower()) + str(price)).encode()).hexdigest()
            products.append({'id': post_id, 'name': name, 'description': caption, 'price': price,
                             'image': photo_path, 'image_url': photo_url or '', 'ocr_text': ocr.strip(),
                             'buy_links': list(dict.fromkeys(links)), 'post_url': post_link,
                             'dedupe_key': dedupe_key})
            if len(products) >= max_posts: break
        if min_id is None or min_id <= 1:
            break
        url = BASE + '?before=' + str(min_id)
        pages += 1
        time.sleep(0.35)
    # Deduplicate across repeated posts/media. Keep the first occurrence with richest metadata.
    unique, keys = [], set()
    for p in products:
        k = p['dedupe_key']
        if k in keys: continue
        keys.add(k); unique.append(p)
    return unique


def load_catalog():
    try:
        with open(DATA_FILE, encoding='utf-8') as f: return json.load(f)
    except Exception: return {'products': [], 'last_updated': None, 'error': None}


def save_catalog(data):
    with open(DATA_FILE, 'w', encoding='utf-8') as f: json.dump(data, f, ensure_ascii=False, indent=2)


@app.get('/')
def index():
    return render_template('index.html', channel=CHANNEL)


@app.get('/api/catalog')
def catalog():
    return jsonify(load_catalog())


@app.post('/api/refresh')
def refresh():
    try:
        max_posts = int(request.json.get('max_posts', 200)) if request.is_json else 200
        max_posts = max(20, min(max_posts, 1000))
        products = extract_posts(max_posts)
        if not products:
            raise RuntimeError('No se encontraron publicaciones con productos en la vista pública.')
        data = {'products': products, 'last_updated': time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime()), 'error': None}
        save_catalog(data)
        return jsonify(data)
    except Exception as e:
        data = load_catalog()
        data['error'] = str(e)
        return jsonify(data), 502


@app.get('/health')
def health(): return jsonify({'ok': True, 'channel': CHANNEL})

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.getenv('PORT', '8080')), debug=False)
