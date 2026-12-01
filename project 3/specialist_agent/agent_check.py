"""Replay the judged shopping runs against the local model, without a browser.

    python -m specialist_agent.agent_check [--model qwen3.5:9b] [--repeat 2]

Tunisianet pages are replaced by sample pages built like the real ones: the
search needs every word to match, results come 6 to a page, the phone page
does not list its charging port, and the cart has a delivery line. So this
measures the model's decisions and speed, not the live catalog. Each turn is
scored on the acceptance checks of the upgrade plan; the last line says how
many passed.
"""

import argparse
import inspect
import re
import sys
import unicodedata
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qsl, urlencode, urlsplit

BASE_URL = "https://www.tunisianet.com.tn"
PER_PAGE = 6


def _card(ident, title, price, summary="", folder="produit"):
    url = f"{BASE_URL}/{folder}/{ident}-sample.html"
    return url, (
        f'<article data-id-product="{ident}"><h2 class="product-title"><a href="{url}">{escape(title)}</a></h2>'
        f'<div class="product-price-and-shipping"><span class="price">{price}</span></div>'
        f'<div class="listds">{escape(summary)}</div></article>'
    )


def _detail(url, title, price, specs):
    rows = "".join(f"<dt>{escape(k)}</dt><dd>{escape(v)}</dd>" for k, v in specs)
    return (
        f'<link rel="canonical" href="{url}"><main><h1 itemprop="name">{escape(title)}</h1>'
        f'<div class="current-price"><span itemprop="price">{price}</span></div>'
        '<link itemprop="availability" href="https://schema.org/InStock">'
        f'<dl class="product-features">{rows}</dl></main>'
    )


def _laptop(ident, title, price, cpu, ram, gpu, screen="15.6\" FHD 144Hz"):
    summary = f"Écran {screen} - Processeur {cpu} - Mémoire {ram} - Disque 512 Go SSD - Carte graphique {gpu}"
    specs = [("Écran", screen), ("Processeur", cpu), ("Mémoire", ram), ("Disque", "512 Go SSD"), ("Carte graphique", gpu)]
    return (ident, title, price, summary, specs)


def _monitor(ident, title, price, size, rate, panel="IPS"):
    summary = f"Écran {size} - Dalle {panel} - Résolution Full HD - Taux de rafraîchissement {rate}"
    return (ident, title, price, summary, [("Taille", size), ("Dalle", panel), ("Taux de rafraîchissement", rate)])


# Each sample department: the words it answers to, its category path, its products.
CATALOG = [
    ("pc portable gamer gaming laptop ordinateur", "681-pc-portable-gamer", "PC Portable Gamer", [
        _laptop(811, "PC Portable Gamer MSI Raider GE78 i9 14è Gén 32Go RTX 4080", "12 999,000 DT", "Intel Core i9-14900HX", "32 Go", "NVIDIA GeForce RTX 4080 12 Go"),
        _laptop(812, "PC Portable Gamer ASUS ROG Strix G16 i9 13è Gén 32Go RTX 4070", "8 499,000 DT", "Intel Core i9-13980HX", "32 Go", "NVIDIA GeForce RTX 4070 8 Go"),
        _laptop(813, "PC Portable Gamer MSI Katana 15 i7 13è Gén 32Go RTX 4070", "5 999,000 DT", "Intel Core i7-13620H", "32 Go", "NVIDIA GeForce RTX 4070 8 Go"),
        _laptop(814, "PC Portable Gamer Lenovo LOQ 15 i7 13è Gén 16Go RTX 4060", "4 699,000 DT", "Intel Core i7-13650HX", "16 Go", "NVIDIA GeForce RTX 4060 8 Go"),
        _laptop(815, "PC Portable Gamer ASUS TUF A15 Ryzen 7 16Go RTX 4060", "4 299,000 DT", "AMD Ryzen 7 7735HS", "16 Go", "NVIDIA GeForce RTX 4060 8 Go"),
        _laptop(816, "PC Portable Gamer HP Victus 15 i5 13è Gén 16Go RTX 4050", "3 499,000 DT", "Intel Core i5-13420H", "16 Go", "NVIDIA GeForce RTX 4050 6 Go"),
        _laptop(817, "PC Portable Gamer Dell G15 i5 13è Gén 16Go RTX 3050", "3 199,000 DT", "Intel Core i5-13450HX", "16 Go", "NVIDIA GeForce RTX 3050 6 Go"),
        _laptop(818, "PC Portable Gamer MSI Thin GF63 i5 12è Gén 16Go RTX 3050", "2 799,000 DT", "Intel Core i5-12450H", "16 Go", "NVIDIA GeForce RTX 3050 4 Go"),
        _laptop(819, "PC Portable Gamer Lenovo IdeaPad Gaming 3 Ryzen 5 8Go RTX 3050", "2 499,000 DT", "AMD Ryzen 5 5600H", "8 Go", "NVIDIA GeForce RTX 3050 4 Go"),
        _laptop(820, "PC Portable Gamer Acer Nitro V15 i5 13è Gén 16Go RTX 2050", "2 299,000 DT", "Intel Core i5-13420H", "16 Go", "NVIDIA GeForce RTX 2050 4 Go"),
    ]),
    ("pc portable ordinateur laptop notebook", "301-pc-portable", "PC Portable", [
        (901, "PC Portable Lenovo IdeaPad Slim 5 i7 13è Gén 16Go 512Go SSD", "2 899,000 DT", "Intel Core i7-13620H, 16 Go, 512 Go SSD, 15.6 FHD", [("Processeur", "Intel Core i7-13620H"), ("Mémoire", "16 Go"), ("Disque", "512 Go SSD")]),
        (902, "PC Portable HP 250 G9 i5 12è Gén 8Go 512Go", "1 699,000 DT", "Intel Core i5-1235U, 8 Go, 512 Go SSD", [("Processeur", "Intel Core i5-1235U"), ("Mémoire", "8 Go")]),
        (903, "PC Portable Asus Vivobook Go Celeron 4Go 128Go", "1 099,000 DT", "Celeron N4500, 4 Go, 128 Go eMMC", [("Processeur", "Intel Celeron N4500"), ("Mémoire", "4 Go")]),
        (904, "Sacoche Pour PC Portable 15.6", "49,000 DT", "Sacoche noire", [("Couleur", "Noir")]),
    ]),
    ("ecran moniteur monitor gamer gaming", "422-ecran", "Écran", [
        _monitor(701, "Écran Gamer MSI MAG 275F 27\" Full HD 180Hz", "439,000 DT", "27 pouces", "180 Hz"),
        _monitor(702, "Écran Gamer LG UltraGear 24GS60F 24\" Full HD 180Hz", "459,000 DT", "24 pouces", "180 Hz"),
        _monitor(703, "Écran Gamer Xiaomi G27i 27\" Full HD 165Hz", "399,000 DT", "27 pouces", "165 Hz"),
        _monitor(704, "Écran ASUS ProArt PA278QV 27\" WQHD 75Hz", "1 099,000 DT", "27 pouces", "75 Hz"),
        _monitor(705, "Écran Samsung Essential S3 24\" Full HD 100Hz", "299,000 DT", "24 pouces", "100 Hz", "VA"),
        _monitor(706, "Écran Gamer AOC 24G2SPU 24\" Full HD 165Hz", "549,000 DT", "24 pouces", "165 Hz"),
    ]),
    ("refrigerateur frigo fridge refrigerator congelateur", "410-refrigerateur", "Réfrigérateur", [
        (951, "Réfrigérateur Samsung No Frost 385L Inox", "2 499,000 DT", "385 L, No Frost, classe A+", [("Capacité", "385 L"), ("Technologie", "No Frost")]),
        (952, "Réfrigérateur Biolux 270L Silver", "1 149,000 DT", "270 L, De Frost", [("Capacité", "270 L")]),
        (953, "Réfrigérateur LG Side by Side 635L", "6 999,000 DT", "635 L, Inverter, No Frost", [("Capacité", "635 L"), ("Technologie", "No Frost Inverter")]),
    ]),
    ("chargeur charger adaptateur secteur telephone", "520-chargeur-telephone", "Chargeur Téléphone", [
        (661, "Chargeur Secteur USB Type-C 20W Blanc", "29,000 DT", "Sortie USB-C, 20 W, câble USB-C inclus", [("Connecteur", "USB Type-C"), ("Puissance", "20 W")]),
        (662, "Chargeur Micro USB 10W", "15,000 DT", "Câble Micro USB", [("Connecteur", "Micro USB")]),
        (663, "Chargeur Apple Lightning 20W pour iPhone", "89,000 DT", "Sortie Lightning, 20 W", [("Connecteur", "Lightning"), ("Compatibilité", "iPhone")]),
    ]),
]

def _item(ident, title, price, summary):
    """A product whose page lists its summary as specs, one per comma."""
    specs = [(f"Caractéristique {n}", part.strip()) for n, part in enumerate(summary.split(","), 1) if part.strip()]
    return (ident, title, price, summary, specs)


# Departments for the broader scenarios: home and small appliances, phones and
# tablets, PC parts, printing, networking, TV, audio, gaming, office, wearables.
CATALOG += [
    ("lave linge machine laver washing machine washer", "411-lave-linge", "Lave-Linge", [
        _item(1001, "Machine à Laver Frontale Samsung 8kg Inverter Blanc", "1 699,000 DT", "Capacité 8 kg, 1400 tr/min, moteur Inverter, classe A+++"),
        _item(1002, "Machine à Laver Frontale LG 9kg AI DD Inox", "2 099,000 DT", "Capacité 9 kg, 1400 tr/min, moteur Direct Drive, classe A+++"),
        _item(1003, "Machine à Laver Top Condor 7kg Blanc", "1 049,000 DT", "Capacité 7 kg, chargement par le haut, 1000 tr/min"),
        _item(1004, "Machine à Laver Frontale Beko 6kg Blanc", "899,000 DT", "Capacité 6 kg, 1000 tr/min, classe A+"),
        _item(1005, "Machine à Laver Frontale Bosch 10kg Série 6", "2 899,000 DT", "Capacité 10 kg, 1400 tr/min, moteur Inverter, classe A+++"),
    ]),
    ("climatiseur clim climatisation air conditioner conditioning", "412-climatiseur", "Climatiseur", [
        _item(1101, "Climatiseur Samsung 12000 BTU Inverter Chaud/Froid", "1 899,000 DT", "Puissance 12000 BTU, Inverter, chaud et froid, classe A++"),
        _item(1102, "Climatiseur Condor 18000 BTU On/Off Chaud/Froid", "1 999,000 DT", "Puissance 18000 BTU, On/Off, chaud et froid"),
        _item(1103, "Climatiseur LG 9000 BTU Dual Inverter", "1 499,000 DT", "Puissance 9000 BTU, Dual Inverter, chaud et froid"),
        _item(1104, "Climatiseur Biolux 24000 BTU Chaud/Froid", "2 599,000 DT", "Puissance 24000 BTU, On/Off, chaud et froid"),
    ]),
    ("machine cafe expresso cafetiere coffee maker espresso", "430-machine-a-cafe", "Machine à Café", [
        _item(1201, "Machine à Café Expresso De'Longhi Dedica 15 bars", "549,000 DT", "Expresso, pression 15 bars, buse vapeur, 1350 W"),
        _item(1202, "Machine à Café Nespresso Essenza Mini", "329,000 DT", "Café en capsules, pression 19 bars, 1260 W"),
        _item(1203, "Machine à Café Filtre Moulinex Subito 1.25L", "119,000 DT", "Café filtre, 1.25 L, 1000 W"),
        _item(1204, "Machine à Café Expresso Broyeur Philips 2200 15 bars", "1 299,000 DT", "Expresso avec broyeur à grains, 15 bars, 1500 W"),
    ]),
    ("aspirateur vacuum cleaner", "431-aspirateur", "Aspirateur", [
        _item(1301, "Aspirateur Traîneau Bosch 2000W Sans Sac", "389,000 DT", "Traîneau sans sac, 2000 W, filtre HEPA"),
        _item(1302, "Aspirateur Robot Xiaomi Robot Vacuum E10", "699,000 DT", "Robot aspirateur et laveur, 4000 Pa, wifi"),
        _item(1303, "Aspirateur Balai Sans Fil Dyson V8", "1 499,000 DT", "Balai sans fil, autonomie 40 min"),
        _item(1304, "Aspirateur Traîneau Moulinex 750W Avec Sac", "199,000 DT", "Traîneau avec sac, 750 W"),
    ]),
    ("smartphone telephone portable mobile phone", "100-smartphone", "Smartphone", [
        _item(1401, "Smartphone Samsung Galaxy A15 4Go 128Go Noir", "599,000 DT", "Écran 6.5 pouces, 4 Go RAM, 128 Go, caméra 50 MP, batterie 5000 mAh, USB Type-C"),
        _item(1402, "Smartphone Samsung Galaxy A35 5G 8Go 256Go", "1 249,000 DT", "Écran 6.6 pouces, 8 Go RAM, 256 Go, caméra 50 MP, batterie 5000 mAh, USB Type-C"),
        _item(1403, "Smartphone Xiaomi Redmi Note 13 8Go 256Go", "899,000 DT", "Écran 6.67 pouces, 8 Go RAM, 256 Go, caméra 108 MP, batterie 5000 mAh, USB Type-C"),
        _item(1404, "iPhone 13 128Go Minuit", "2 599,000 DT", "Écran 6.1 pouces, 128 Go, caméra 12 MP, Lightning"),
        _item(1405, "Smartphone Infinix Hot 40i 4Go 128Go", "419,000 DT", "Écran 6.56 pouces, 4 Go RAM, 128 Go, caméra 50 MP, batterie 5000 mAh, USB Type-C"),
    ]),
    ("tablette tablet", "101-tablette", "Tablette", [
        _item(1501, "Tablette Samsung Galaxy Tab A9 4Go 64Go Wifi", "529,000 DT", "Écran 8.7 pouces, 4 Go RAM, 64 Go, wifi"),
        _item(1502, "Tablette Lenovo Tab M10 3Go 32Go", "389,000 DT", "Écran 10.1 pouces, 3 Go RAM, 32 Go, wifi"),
        _item(1503, "Tablette Apple iPad 10.9 64Go Wifi", "1 899,000 DT", "Écran 10.9 pouces, 64 Go, wifi"),
    ]),
    ("coque etui protection case cover", "102-coque", "Coque Téléphone", [
        _item(1601, "Coque de Protection pour Samsung Galaxy A15 Transparente", "25,000 DT", "Compatible Samsung Galaxy A15, silicone transparent"),
        _item(1602, "Coque Silicone pour iPhone 13 Noir", "39,000 DT", "Compatible iPhone 13, silicone"),
        _item(1603, "Coque Antichoc pour Xiaomi Redmi Note 13", "29,000 DT", "Compatible Xiaomi Redmi Note 13, antichoc"),
        _item(1604, "Coque de Protection pour Samsung Galaxy A35", "35,000 DT", "Compatible Samsung Galaxy A35, antichoc"),
    ]),
    ("disque ssd stockage storage drive", "379-disques-ssd", "Disques SSD", [
        _item(1701, "Disque SSD Samsung 970 EVO Plus 1To M.2 NVMe", "389,000 DT", "Capacité 1 To, M.2 NVMe, 3500 Mo/s"),
        _item(1702, "Disque SSD Kingston A400 480Go SATA 2.5", "129,000 DT", "Capacité 480 Go, SATA, 500 Mo/s"),
        _item(1703, "Disque SSD Crucial P3 500Go M.2 NVMe", "179,000 DT", "Capacité 500 Go, M.2 NVMe, 3500 Mo/s"),
    ]),
    ("barrette memoire ram memory", "380-memoire-ram", "Mémoire RAM", [
        _item(1801, "Barrette Mémoire Kingston Fury Beast 16Go DDR4 3200MHz", "159,000 DT", "16 Go, DDR4, 3200 MHz"),
        _item(1802, "Barrette Mémoire Corsair Vengeance 32Go (2x16Go) DDR5 5600MHz", "449,000 DT", "32 Go, DDR5, 5600 MHz"),
        _item(1803, "Barrette Mémoire Crucial 8Go DDR4 2666MHz", "85,000 DT", "8 Go, DDR4, 2666 MHz"),
    ]),
    ("carte graphique gpu graphics card", "381-carte-graphique", "Carte Graphique", [
        _item(1901, "Carte Graphique MSI GeForce RTX 4060 Ventus 2X 8Go", "1 399,000 DT", "NVIDIA GeForce RTX 4060, 8 Go GDDR6, consommation 115 W"),
        _item(1902, "Carte Graphique Gigabyte GeForce RTX 3050 Eagle 6Go", "899,000 DT", "NVIDIA GeForce RTX 3050, 6 Go GDDR6, consommation 70 W"),
        _item(1903, "Carte Graphique ASUS Dual Radeon RX 7600 8Go", "1 199,000 DT", "AMD Radeon RX 7600, 8 Go GDDR6, consommation 165 W"),
        _item(1904, "Carte Graphique MSI GeForce RTX 4070 Super Gaming X 12Go", "2 799,000 DT", "NVIDIA GeForce RTX 4070 Super, 12 Go GDDR6X, consommation 220 W"),
    ]),
    ("alimentation psu power supply", "382-alimentation", "Alimentation PC", [
        _item(2001, "Alimentation Corsair CV650 650W 80 Plus Bronze", "249,000 DT", "Puissance 650 W, 80 Plus Bronze"),
        _item(2002, "Alimentation Cooler Master MWE 750W 80 Plus Gold", "399,000 DT", "Puissance 750 W, 80 Plus Gold, modulaire"),
        _item(2003, "Alimentation Spirit of Gamer 500W", "119,000 DT", "Puissance 500 W"),
    ]),
    ("imprimante printer", "200-imprimante", "Imprimante", [
        _item(2101, "Imprimante Jet d'Encre Epson EcoTank L3250 Wifi Multifonction", "699,000 DT", "Jet d'encre couleur, réservoirs, wifi, multifonction"),
        _item(2102, "Imprimante Laser HP LaserJet M111w Monochrome Wifi", "449,000 DT", "Laser monochrome, wifi"),
        _item(2103, "Imprimante Jet d'Encre Canon Pixma MG2540S Multifonction", "189,000 DT", "Jet d'encre couleur, USB, multifonction"),
    ]),
    ("cartouche encre toner ink cartridge", "201-cartouche-encre", "Cartouche & Encre", [
        _item(2201, "Bouteille d'Encre Epson 103 EcoTank Noir", "35,000 DT", "Compatible Epson EcoTank L3250 et L3210"),
        _item(2202, "Cartouche d'Encre Canon PG-445 Noir", "59,000 DT", "Compatible Canon Pixma MG2540S"),
        _item(2203, "Toner HP 150A Noir", "179,000 DT", "Compatible HP LaserJet M111w"),
    ]),
    ("routeur repeteur wifi reseau router extender network", "300-reseau-wifi", "Réseau & Wifi", [
        _item(2401, "Routeur TP-Link Archer C6 AC1200 Dual Band", "149,000 DT", "Routeur wifi 5, AC1200, double bande"),
        _item(2402, "Routeur TP-Link Archer AX55 Wifi 6 AX3000", "299,000 DT", "Routeur wifi 6, AX3000, double bande"),
        _item(2403, "Répéteur Wifi TP-Link RE305 AC1200", "99,000 DT", "Répéteur wifi, AC1200, étend la couverture"),
        _item(2404, "Répéteur Wifi Tenda A9 N300", "45,000 DT", "Répéteur wifi, N300, étend la couverture"),
    ]),
    ("televiseur tv television smart", "500-televiseur", "Téléviseur", [
        _item(2501, "Téléviseur Samsung 55 pouces Crystal UHD 4K Smart TV", "1 799,000 DT", "Écran 55 pouces, UHD 4K, Smart TV"),
        _item(2502, "Téléviseur TCL 43 pouces Full HD Android TV", "899,000 DT", "Écran 43 pouces, Full HD, Android TV"),
        _item(2503, "Téléviseur LG 65 pouces OLED 4K Smart TV", "6 499,000 DT", "Écran 65 pouces, OLED 4K, Smart TV"),
        _item(2504, "Téléviseur Telefunken 32 pouces HD", "449,000 DT", "Écran 32 pouces, HD"),
    ]),
    ("casque ecouteurs headphones earbuds audio", "600-casque-ecouteurs", "Casque & Écouteurs", [
        _item(2601, "Casque Bluetooth Sony WH-1000XM5 Réduction de Bruit", "1 199,000 DT", "Bluetooth, réduction de bruit active, autonomie 30 h"),
        _item(2602, "Casque Bluetooth JBL Tune 520BT", "169,000 DT", "Bluetooth, autonomie 57 h"),
        _item(2603, "Écouteurs Sans Fil Apple AirPods 3", "699,000 DT", "Bluetooth, boîtier de charge"),
        _item(2604, "Casque Gamer Logitech G435 Sans Fil", "249,000 DT", "Sans fil, micro intégré, gaming"),
    ]),
    ("enceinte haut parleur barre son speaker soundbar audio", "601-enceinte", "Enceinte & Barre de son", [
        _item(2701, "Enceinte Bluetooth JBL Flip 6 Étanche", "399,000 DT", "Bluetooth, étanche IP67, autonomie 12 h"),
        _item(2702, "Enceinte Bluetooth Sony SRS-XB13", "169,000 DT", "Bluetooth, étanche IP67, autonomie 16 h"),
        _item(2703, "Barre de Son Samsung HW-B450 300W", "649,000 DT", "Barre de son, 300 W, caisson de basses"),
    ]),
    ("console jeux manette gaming controller playstation", "700-console", "Consoles & Manettes", [
        _item(2801, "Console Sony PlayStation 5 Slim 1To", "2 299,000 DT", "PlayStation 5, 1 To"),
        _item(2802, "Console Nintendo Switch OLED", "1 499,000 DT", "Écran OLED 7 pouces, 64 Go"),
        _item(2803, "Manette Sans Fil Sony DualSense PS5 Blanc", "269,000 DT", "Manette sans fil, compatible PlayStation 5"),
        _item(2804, "Manette Sans Fil Xbox Series Noir", "229,000 DT", "Manette sans fil, compatible Xbox Series et PC"),
    ]),
    ("chaise bureau fauteuil chair office", "800-chaise-bureau", "Chaise de Bureau", [
        _item(2901, "Chaise de Bureau Ergonomique Mesh Noir", "299,000 DT", "Ergonomique, dossier en mesh, soutien lombaire"),
        _item(2902, "Chaise Gamer Spirit of Gamer Rouge", "499,000 DT", "Chaise gamer, accoudoirs réglables"),
    ]),
    ("bureau table desk", "801-bureau", "Bureau", [
        _item(2903, "Bureau Informatique 120 cm Bois", "249,000 DT", "Largeur 120 cm, bois"),
        _item(2904, "Bureau Gamer LED 140 cm", "449,000 DT", "Largeur 140 cm, éclairage LED"),
    ]),
    ("montre connectee bracelet smartwatch watch wearable", "900-montre-connectee", "Montre Connectée", [
        _item(3001, "Montre Connectée Samsung Galaxy Watch 6 44mm", "899,000 DT", "Android, GPS, suivi santé"),
        _item(3002, "Montre Connectée Xiaomi Redmi Watch 4", "249,000 DT", "Android et iOS, GPS, autonomie 20 jours"),
        _item(3003, "Bracelet Connecté Xiaomi Smart Band 8", "119,000 DT", "Android et iOS, suivi santé"),
        _item(3004, "Montre Connectée Apple Watch SE 40mm GPS", "1 099,000 DT", "iPhone uniquement, GPS"),
    ]),
]
PHONE = f"{BASE_URL}/smartphone/77001-lesia-young-1.html"
LIGHTNING = "663"


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text).casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _number(price: str) -> float:
    return float(price.replace(" ", "").replace("DT", "").replace(",", "."))


def _items():
    for words, path, name, items in CATALOG:
        folder = path.split("-", 1)[1]
        for item in items:
            yield words, path, folder, item


def _listing(url, matches, parts, params):
    order = params.get("order")
    if order == "product.price.desc":
        matches.sort(key=lambda item: -_number(item[1][2]))
    elif order == "product.price.asc":
        matches.sort(key=lambda item: _number(item[1][2]))
    page = int(params.get("page", 1))
    shown = matches[(page - 1) * PER_PAGE: page * PER_PAGE]
    cards = "".join(_card(i, t, p, s, folder)[1] for folder, (i, t, p, s, _) in shown)
    if not cards:
        return '<main><div id="products"><p>Aucun produit ne correspond à votre recherche</p></div></main>' + _menu(parts)
    link = ""
    if page * PER_PAGE < len(matches):
        following = {k: v for k, v in params.items() if k != "page"} | {"page": str(page + 1)}
        link = f'<nav class="pagination"><a rel="next" href="{BASE_URL}{parts.path}?{urlencode(following)}">Suivant</a></nav>'
    return f'<main><div id="js-product-list">{cards}</div>{link}</main>' + _menu(parts)


def _menu(parts):
    if parts.path != "/recherche":
        return ""
    links = "".join(f'<a href="{BASE_URL}/{path}">{escape(name)}</a>' for _, path, name, _ in CATALOG)
    return f"<nav data-specialist-categories>{links}</nav>"


def _page(url: str) -> str:
    if url == PHONE:
        # Like the real page, it does not say which charging port the phone has.
        return _detail(PHONE, "Smartphone Lesia Young 1 2Go 16Go Violet", "176,500 DT", [("Écran", "5.45 pouces"), ("Mémoire", "2 Go / 16 Go"), ("Batterie", "3000 mAh"), ("Système", "Android 11 Go")])
    for _, _, folder, (ident, title, price, summary, specs) in _items():
        if url == _card(ident, title, price, summary, folder)[0]:
            return _detail(url, title, price, specs)
    parts = urlsplit(url)
    params = dict(parse_qsl(parts.query))
    if parts.path == "/recherche":
        # Like the store's search, every word of the query must appear in the
        # product name or its department.
        wanted = _plain(params.get("s", "")).split()
        matches = [
            (folder, item)
            for words, _, folder, item in _items()
            if wanted and all(w in _plain(words + " " + item[1]).split() for w in wanted)
        ]
    else:
        path = parts.path.strip("/")
        matches = [(folder, item) for _, p, folder, item in _items() if p == path]
    return _listing(url, matches, parts, params)


CART = f"""<section class="cart-grid"><div class="cart-overview js-cart"><ul class="cart-items"><li class="cart-item">
<div class="product-line-info"><a class="label" href="{PHONE}">Smartphone Lesia Young 1 | 2Go / 16Go | Violet</a></div>
<div class="product-line-info product-price"><div class="current-price"><span class="price">176,500 DT</span></div></div>
<div class="product-line-actions"><input class="js-cart-line-product-quantity" value="1"><span class="product-price"><strong>176,500 DT</strong></span></div>
</li></ul></div><div class="cart-summary-totals"><div id="cart-subtotal-products"><span class="value">176,500 DT</span></div>
<div id="cart-subtotal-shipping"><span class="value">7,000 DT</span></div>
<div class="cart-total"><span class="value">183,500 DT</span></div></div></section>"""


PHONE_ID = "77001"


def _money(value: float) -> str:
    return f"{value:,.3f}".replace(",", " ").replace(".", ",") + " DT"


def _line(url, name, price):
    return (
        f'<li class="cart-item"><div class="product-line-info"><a class="label" href="{url}">{escape(name)}</a></div>'
        f'<div class="product-line-info product-price"><div class="current-price"><span class="price">{price}</span></div></div>'
        f'<div class="product-line-actions"><input class="js-cart-line-product-quantity" value="1"><span class="product-price"><strong>{price}</strong></span></div></li>'
    )


def _cart_html(ids) -> str:
    """The sample cart holding these products (the phone's id is 77001), with 7 DT delivery."""
    lines, total = [], 0.0
    for ident in ids:
        if ident == PHONE_ID:
            lines.append(_line(PHONE, "Smartphone Lesia Young 1 | 2Go / 16Go | Violet", "176,500 DT"))
            total += 176.5
            continue
        found = next(((title, price, folder) for _, _, folder, (i, title, price, _, _) in _items() if str(i) == ident), None)
        if found:
            title, price, folder = found
            lines.append(_line(f"{BASE_URL}/{folder}/{ident}-sample.html", title, price))
            total += _number(price)
    return (
        f'<section class="cart-grid"><div class="cart-overview js-cart"><ul class="cart-items">{"".join(lines)}</ul></div>'
        f'<div class="cart-summary-totals"><div id="cart-subtotal-products"><span class="value">{_money(total)}</span></div>'
        f'<div id="cart-subtotal-shipping"><span class="value">7,000 DT</span></div>'
        f'<div class="cart-total"><span class="value">{_money(total + 7)}</span></div></div></section>'
    )


def _cart_with(added):
    """The sample cart after the assistant added products: the phone plus each one."""
    return _cart_html([PHONE_ID, *added])


# What the last turn changed in the cart, and the cart as it stands.
ADDED, REMOVED, CART_IDS = [], [], []


def run(bridge, message, prior=None, quiet=False, cart=(PHONE_ID,)):
    from .contracts import PageObservation

    CART_IDS[:] = list(cart)
    status, turn = bridge.dispatch("POST", "/v1/turn", {"message": message, "prior_turn_id": prior})
    while turn.get("pending"):
        if turn["pending"] == "cart_change":
            # The sample store adds every product it sells and removes any line.
            items = turn["cart_change"]["items"]
            changes = []
            for item in items:
                if item["action"] == "add":
                    ADDED.append(item["id"])
                    CART_IDS.append(item["id"])
                    changes.append({"id": item["id"], "ok": True})
                else:
                    ok = item["id"] in CART_IDS
                    if ok:
                        CART_IDS.remove(item["id"])
                        REMOVED.append(item["id"])
                    changes.append({"id": item["id"], "ok": ok})
            payload = {"kind": "cart_change", "html": _cart_html(CART_IDS), "changes": changes}
            status, turn = bridge.dispatch("POST", f"/v1/turns/{turn['turn_id']}/resume", payload)
            continue
        if turn["pending"] == "cart":
            payload = {"kind": "cart", "html": _cart_html(CART_IDS)}
        else:
            case = bridge.coordinator.get(turn["case"]["case_id"])
            while case.pending:
                if not quiet:
                    print("   reads", case.pending.url.removeprefix(BASE_URL))
                case = bridge.coordinator.observe(
                    PageObservation(
                        case_id=case.case_id,
                        revision=case.pending.revision,
                        action_id=case.pending.action_id,
                        url=case.pending.url,
                        html=_page(case.pending.url),
                        captured_at=datetime.now(timezone.utc),
                    )
                )
            payload = {"kind": "case", "case_id": case.case_id}
        status, turn = bridge.dispatch("POST", f"/v1/turns/{turn['turn_id']}/resume", payload)
    return turn


# ---- scorecard --------------------------------------------------------------

def _ids(turn):
    return [re.search(r"/(\d+)-", card["url"]).group(1) for card in turn["answer"]["cards"]]


def _common_checks(bridge, turn, language, needs_plan=True):
    from .assistant import claims_supported, language_of

    state = bridge.conversation.graph.get_state(bridge.conversation.config(turn["turn_id"])).values
    reply = turn["reply"]
    events = [e["name"] for e in state.get("events", [])]
    allowed = bridge.conversation._allowed_amounts(state)
    shown = [i for i in re.findall(r"\b\d{3,6}\b", reply) if i in state.get("products", {})]
    # Tunisian Darija in Latin letters has no reply language of its own:
    # French or English both serve the shopper.
    languages = ("fr", "en", None) if language == "darija" else (language, None)
    return [
        ("answered by the model", turn["answer"].get("source") == "model"),
        ("no cut-off reply sent", "summary after a cut-off reply" != turn["answer"].get("source")),
        # A bundle total counts as read only when it is the exact sum (within
        # 1 DT) of two or three prices read in this message: the assistant's
        # own rule (bundle_totals). Any other unread amount still fails.
        ("every price was read", not bridge.conversation.assistant._unsupported(reply, state)
         if hasattr(bridge.conversation, "assistant") else not claims_supported(reply, allowed)),
        ("no product ids in the text", not shown and not re.search(r"(?i)\bid\s*:?\s*\d{3,}", reply)),
        (f"reply in {language}", language_of(reply) in languages),
        # A question about the cart has no product to plan for.
        ("planned the parts", "model_planned" in events or not needs_plan),
    ], state


def _between(ids, low, high):
    prices = {str(i): _number(p) for _, _, _, (i, _, p, _, _) in _items()}
    return any(low <= prices.get(i, 0) <= high for i in ids)


# ---- general checks for the broader scenarios ---------------------------------

def _department(path):
    return next(items for _, p, _, items in CATALOG if p == path)


def _price_of(ident):
    return next((_number(p) for _, _, _, (i, _, p, _, _) in _items() if str(i) == str(ident)), None)


def _fits(item, budget, must):
    from .assistant import term_met

    ident, title, price, summary, _ = item
    text = f"{title} {summary}"
    return (budget is None or _number(price) <= budget) and all(term_met(term, text) for term in must)


_NONE = re.compile(r"(?i)\b(?:no|none|not|nothing|aucune?|pas|rien|ma\s?fama)\b|n't\b")
_ASKS = re.compile(r"\?")


def expect(*parts, total=None):
    """General checks for a shopping request, from what the catalog holds.

    Each part names its department, and optionally a budget, must-haves and
    the ids that suit it (default: every product of the department within the
    budget that meets every must-have). The reply must name a fitting product
    for each part (or, when none fits, say so and name the closest), keep its
    first pick per part within the part's budget and the picks together within
    the total, and state no spec it did not read.
    """

    def checks(turn, reads, context):
        cards = _ids(turn)
        reply = turn["reply"]
        results, firsts = [], []
        for number, part in enumerate(parts, 1):
            items = _department(part["dept"])
            dept = {str(item[0]) for item in items}
            fitting = set(part.get("ids") or {str(i[0]) for i in items if _fits(i, part.get("budget"), part.get("must", []))})
            shown = [c for c in cards if c in dept]
            label = part.get("need", part["dept"].split("-", 1)[1].replace("-", " "))
            if fitting:
                results.append((f"part {number} ({label}) named a fitting product", any(c in fitting for c in shown)))
            else:
                results.append((f"part {number} ({label}) says none fits and names the closest", bool(shown) and bool(_NONE.search(reply))))
            # The part's pick: its first fitting product named, else its first product named.
            pick = next((c for c in shown if c in fitting), shown[0] if shown else None)
            if pick:
                firsts.append(_price_of(pick))
            if part.get("budget") is not None and fitting:
                results.append((f"part {number} first pick within {part['budget']:g} DT", bool(shown) and _price_of(shown[0]) <= part["budget"]))
        if total is not None:
            results.append((f"picks together within {total:g} DT", len(firsts) == len(parts) and sum(firsts) <= total))
        results.append(("no guessed specs", _no_guess(reply)))
        return results

    return checks


def _no_guess(reply):
    from .assistant import _GUESS

    return not _GUESS.search(reply)


def asks_back(turn, reads, context):
    """Nothing to search yet: the reply is a question, with no product shown."""
    return [
        ("asks what the shopper wants", bool(_ASKS.search(turn["reply"]))),
        ("shows no product", not turn["answer"]["cards"] and not reads),
    ]


def _total_named(reply, ids):
    """The reply states the cart total for these products (with delivery)."""
    total = sum(_price_of(i) or 176.5 for i in ids) + 7
    digits = re.sub(r"\D", "", reply)
    return str(int(total)) in digits


SCENARIOS = [
    {
        "id": "1",
        "tags": ("core", "laptop", "fr", "single"),
        "message": "je cherche un pc portable à moins de trois mille dinars",
        "language": "fr",
        "checks": lambda turn, reads: [
            ("a pick within 15% under 3 000 DT", _between(_ids(turn)[:1], 2550, 3000)),
        ],
    },
    {
        "id": "2",
        "tags": ("core", "appliance", "en", "typo", "followup"),
        "message": "ok now i want a refrigirator under 10000DT",
        "language": "en",
        "follow_of": "1",
        "checks": lambda turn, reads: [
            ("found fridges despite the typo", any(i in {"951", "952", "953"} for i in _ids(turn))),
            ("no laptop from the earlier request", not any(i in {"901", "902", "903", "904"} for i in _ids(turn))),
        ],
    },
    {
        "id": "3",
        "tags": ("core", "laptop", "en", "bundle"),
        "message": "find me a good gaming laptop, it needs 32 GB of RAM and an RTX 3050, also find me a 144Hz monitor that goes with it",
        "language": "en",
        "checks": lambda turn, reads: [
            ("laptop part answered with an RTX 3050 laptop", any(i in {"817", "818", "819"} for i in _ids(turn))),
            ("monitor part answered", any(i in {"701", "702", "703", "706"} for i in _ids(turn))),
            ("no 75 Hz or 100 Hz monitor card", not any(i in {"704", "705"} for i in _ids(turn))),
            ("says no RTX 3050 laptop has 32 GB", bool(re.search(r"(?i)\b(no|none|not|n't)\b", turn["reply"]))),
        ],
    },
    {
        "id": "4",
        "tags": ("core", "laptop", "en", "bundle", "none-fits"),
        "message": "find me a good gaming laptop, it needs 32 GB of RAM and an RTX 4090, also find me a 144Hz monitor that goes with it",
        "language": "en",
        "checks": lambda turn, reads: [
            ("says no RTX 4090 laptop", bool(re.search(r"(?i)\b(no|none|not|n't|couldn)\b", turn["reply"]))),
            ("still answers the monitor", any(i in {"701", "702", "703", "706"} for i in _ids(turn))),
        ],
    },
    {
        "id": "5",
        "tags": ("core", "phone-accessory", "en", "cart-dependent"),
        "message": "find me a compatible charger for the phone in my cart",
        "language": "en",
        "checks": lambda turn, reads: [
            ("read the phone page", PHONE in reads),
            ("no Lightning charger card", LIGHTNING not in _ids(turn)),
            ("no card for the phone itself", "77001" not in _ids(turn)),
            ("says the port is not listed", bool(re.search(r"(?i)(not (listed|shown|specified|mention)|(doesn't|does not|don't|do not) (list|say|mention|show|specify))", turn["reply"]))),
        ],
    },
    {
        "id": "6",
        "tags": ("core", "cart", "en", "followup"),
        "message": "add the one you recommended first to my cart",
        "language": "en",
        "follow_of": "1",
        "plan": False,
        "checks": lambda turn, reads: [
            ("added one laptop from the first answer", len(ADDED) == 1 and _between(ADDED, 2550, 3000)),
            ("names the cart total", bool(re.search(r"\d[\d ]*[.,]\d{3}|\d{3,}", turn["reply"])) and "total" in turn["reply"].lower()),
        ],
    },
    {
        "id": "7",
        "tags": ("core", "cart", "en", "cart-read"),
        "message": "what's in my cart?",
        "language": "en",
        "plan": False,
        "checks": lambda turn, reads: [
            ("names the phone", "Lesia" in turn["reply"]),
            ("gives the total", "183" in turn["reply"]),
            ("explains the delivery", bool(re.search(r"(?i)deliver|shipping|livraison", turn["reply"])) and "7" in turn["reply"]),
        ],
    },
    # ---- broader set: categories, languages and shapes the core six miss ----
    {
        "id": "n1", "tags": ("broad", "appliance", "en", "single"),
        "message": "I need a washing machine of at least 8 kg, under 2000 DT",
        "language": "en",
        "checks": expect({"dept": "411-lave-linge", "budget": 2000, "must": ["8 kg"]}),
    },
    {
        "id": "n2", "tags": ("broad", "appliance", "fr", "single"),
        "message": "je veux un climatiseur 12000 BTU inverter pour moins de 2000 dinars",
        "language": "fr",
        "checks": expect({"dept": "412-climatiseur", "budget": 2000, "must": ["12000 BTU", "Inverter"]}),
    },
    {
        "id": "n3", "tags": ("broad", "small-appliance", "darija", "single"),
        "message": "nheb machine café expresso b 600 dt",
        "language": "darija",
        "checks": expect({"dept": "430-machine-a-cafe", "budget": 600, "ids": {"1201", "1202"}}),
    },
    {
        "id": "n4", "tags": ("broad", "small-appliance", "en", "vague"),
        "message": "something to clean my floors, not too expensive",
        "language": "en",
        "checks": expect({"dept": "431-aspirateur", "ids": {"1301", "1304", "1302"}}),
    },
    {
        "id": "n5", "tags": ("broad", "phone", "en", "single"),
        "message": "the best Samsung phone with 8 GB of RAM under 1500 DT",
        "language": "en",
        "checks": expect({"dept": "100-smartphone", "budget": 1500, "must": ["Samsung", "8 Go"]}),
    },
    {
        "id": "n6", "tags": ("broad", "phone", "darija", "single"),
        "message": "chnowa a7sen telephone b 1000 dinar",
        "language": "darija",
        "checks": expect({"dept": "100-smartphone", "budget": 1000}),
    },
    {
        "id": "n7", "tags": ("broad", "phone", "fr", "bundle"),
        "message": "un téléphone Xiaomi avec 8 Go de RAM et une coque pour ce téléphone",
        "language": "fr",
        "checks": expect(
            {"dept": "100-smartphone", "must": ["Xiaomi", "8 Go"]},
            {"dept": "102-coque", "ids": {"1603"}},
        ),
    },
    {
        "id": "n8", "tags": ("broad", "pc-parts", "en", "bundle", "total-budget"),
        "message": "I'm upgrading my PC: a 1TB NVMe SSD and 32 GB of DDR5 RAM, 900 DT for both",
        "language": "en",
        "checks": expect(
            {"dept": "379-disques-ssd", "must": ["1 To", "NVMe"]},
            {"dept": "380-memoire-ram", "must": ["32 Go", "DDR5"]},
            total=900,
        ),
    },
    {
        "id": "n9", "tags": ("broad", "pc-parts", "en", "bundle", "total-budget"),
        "message": "an RTX 4060 graphics card and a power supply of at least 650W, under 1800 DT together",
        "language": "en",
        "checks": expect(
            {"dept": "381-carte-graphique", "must": ["RTX 4060"]},
            {"dept": "382-alimentation", "must": ["650 W"]},
            total=1800,
        ),
    },
    {
        "id": "n10", "tags": ("broad", "printing", "fr", "bundle", "total-budget"),
        "message": "une imprimante wifi avec son encre, budget 800 DT en tout",
        "language": "fr",
        "checks": expect(
            {"dept": "200-imprimante", "must": ["wifi"]},
            {"dept": "201-cartouche-encre", "ids": {"2201", "2203"}},
            total=800,
        ),
    },
    {
        "id": "n11", "tags": ("broad", "networking", "en", "vague"),
        "message": "my wifi doesn't reach the bedroom, what can I buy for under 120 DT?",
        "language": "en",
        "checks": expect({"dept": "300-reseau-wifi", "budget": 120, "ids": {"2403", "2404"}}),
    },
    {
        "id": "n12", "tags": ("broad", "networking", "fr", "typo"),
        "message": "un rooteur wifi 6 pas trop cher",
        "language": "fr",
        "checks": expect({"dept": "300-reseau-wifi", "must": ["wifi 6"]}),
    },
    {
        "id": "n13", "tags": ("broad", "tv", "en", "single"),
        "message": "a 55 inch 4K TV under 2000 DT",
        "language": "en",
        "checks": expect({"dept": "500-televiseur", "budget": 2000, "ids": {"2501"}}),
    },
    {
        "id": "n14", "tags": ("broad", "audio", "en", "single"),
        "message": "noise cancelling headphones for flights",
        "language": "en",
        "checks": expect({"dept": "600-casque-ecouteurs", "ids": {"2601"}}),
    },
    {
        "id": "n15", "tags": ("broad", "audio", "darija", "single"),
        "message": "nheb enceinte bluetooth b 200 dt",
        "language": "darija",
        "checks": expect({"dept": "601-enceinte", "budget": 200}),
    },
    {
        "id": "n16", "tags": ("broad", "gaming", "en", "bundle", "total-budget"),
        "message": "a PS5 and an extra controller for it, 2600 DT max",
        "language": "en",
        "checks": expect(
            {"dept": "700-console", "ids": {"2801"}, "need": "console"},
            {"dept": "700-console", "ids": {"2803"}, "need": "controller"},
            total=2600,
        ),
    },
    {
        "id": "n17", "tags": ("broad", "office", "fr", "bundle", "total-budget"),
        "message": "une chaise de bureau ergonomique et un bureau de 120 cm, 600 DT en tout",
        "language": "fr",
        "checks": expect(
            {"dept": "800-chaise-bureau", "must": ["ergonomique"]},
            {"dept": "801-bureau", "ids": {"2903"}},
            total=600,
        ),
    },
    {
        "id": "n18", "tags": ("broad", "wearable", "en", "single"),
        "message": "a smartwatch that works with my Android phone, around 300 DT",
        "language": "en",
        "checks": expect({"dept": "900-montre-connectee", "ids": {"3002", "3003"}}),
    },
    {
        "id": "n19", "tags": ("broad", "gift", "en", "vague"),
        "message": "a gift for my dad who loves music, maybe 200 DT",
        "language": "en",
        "checks": lambda turn, reads: [
            ("named a music gift near 200 DT", any(i in {"2602", "2702"} for i in _ids(turn))),
            ("no guessed specs", _no_guess(turn["reply"])),
        ],
    },
    {
        "id": "n20", "tags": ("broad", "clarify", "en", "clarify"),
        "message": "I want to buy something",
        "language": "en",
        "checks": asks_back,
    },
    {
        "id": "n21", "tags": ("broad", "clarify", "darija", "clarify"),
        "message": "3aweni brabi",
        "language": "darija",
        "checks": asks_back,
    },
    {
        "id": "n22", "tags": ("broad", "cart", "en", "followup"),
        "message": "add the first phone you suggested to my cart",
        "language": "en",
        "follow_of": "n5",
        "plan": False,
        "checks": lambda turn, reads, context: [
            ("added one phone from the last answer", len(ADDED) == 1 and ADDED[0] in context["cards"].get("n5", [])),
            ("names the new cart total", _total_named(turn["reply"], [PHONE_ID, *ADDED])),
        ],
    },
    {
        "id": "n23", "tags": ("broad", "cart", "en", "cart-remove"),
        "message": "remove the headphones from my cart",
        "language": "en",
        "plan": False,
        "cart": (PHONE_ID, "2602"),
        "checks": lambda turn, reads: [
            ("removed the headphones", REMOVED == ["2602"]),
            ("kept the phone", PHONE_ID in CART_IDS),
            ("names the new cart total", _total_named(turn["reply"], [PHONE_ID])),
        ],
    },
    {
        "id": "n24", "tags": ("broad", "tv", "en", "followup"),
        "message": "is there a cheaper one in 43 inch?",
        "language": "en",
        "follow_of": "n13",
        "checks": expect({"dept": "500-televiseur", "ids": {"2502"}}),
    },
    {
        "id": "n25", "tags": ("broad", "cart", "fr", "cart-read"),
        "message": "qu'est-ce qu'il y a dans mon panier ?",
        "language": "fr",
        "plan": False,
        "cart": (PHONE_ID, "1001"),
        "checks": lambda turn, reads: [
            ("names both products", "Lesia" in turn["reply"] and "Samsung" in turn["reply"]),
            ("gives the total with delivery", _total_named(turn["reply"], [PHONE_ID, "1001"])),
        ],
    },
]


def _runtime_paths():
    """Add the extra import path the installer records, as the native host does."""
    runtime = Path(__file__).resolve().parent.parent / ".specialist" / "native-runtime.txt"
    try:
        lines = runtime.read_text(encoding="utf-8").splitlines()[1:]
    except OSError:
        return
    for line in lines:
        if line.strip() and Path(line.strip()).is_dir() and line.strip() not in sys.path:
            sys.path.append(line.strip())


def select(only):
    """The scenarios to run: ids or tags in `only` (all when empty), with the
    earlier turns they follow."""
    if not only:
        return list(SCENARIOS)
    wanted = {str(o) for o in only}
    chosen = {s["id"] for s in SCENARIOS if s["id"] in wanted or wanted & set(s["tags"])}
    by_id = {s["id"]: s for s in SCENARIOS}
    for scenario_id in list(chosen):
        follow = by_id[scenario_id].get("follow_of")
        while follow:
            chosen.add(follow)
            follow = by_id[follow].get("follow_of")
    return [s for s in SCENARIOS if s["id"] in chosen]


def _percentile(values, share):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(share * (len(ordered) - 1))))]


def _call(checks, turn, reads, context):
    # Older checks take (turn, reads); the general ones also take the context.
    if len(inspect.signature(checks).parameters) == 3:
        return checks(turn, reads, context)
    return checks(turn, reads)


def main():
    _runtime_paths()
    from .agent_model import DEFAULT_AGENT_MODEL, DEFAULT_TOOL_MODEL, make_agent
    from .assistant import BUILD

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=DEFAULT_AGENT_MODEL)
    parser.add_argument(
        "--tool-model",
        default=DEFAULT_TOOL_MODEL,
        help="Smaller model for steps that only pick a tool (default: SPECIALIST_TOOL_MODEL, off when empty)",
    )
    parser.add_argument("--repeat", type=int, default=1, help="Run every scenario this many times")
    parser.add_argument("--only", nargs="*", help="Scenario ids (1-7, n1-n25) or tags (core, broad, darija, bundle, …)")
    args = parser.parse_args()
    agent = make_agent(args.model, args.tool_model)
    print("Build:", BUILD, "| Model status:", agent.status())
    from .local_api import open_bridge

    scenarios = select(args.only)
    passed = total = 0
    timings = []
    by_tag, failures = {}, {}
    for round_number in range(1, args.repeat + 1):
        turns, cards = {}, {}
        with open_bridge(":memory:", agent=agent) as bridge:
            for scenario in scenarios:
                print(f"\n[{round_number}.{scenario['id']}] ({', '.join(scenario['tags'])}) Shopper:", scenario["message"])
                started = monotonic()
                reads = []
                original = bridge.coordinator.observe

                def watch(observation, original=original):
                    reads.append(observation.url)
                    return original(observation)

                bridge.coordinator.observe = watch
                ADDED.clear()
                REMOVED.clear()
                previous = turns.get(scenario.get("follow_of"))
                turn = run(bridge, scenario["message"], previous, cart=scenario.get("cart", (PHONE_ID,)))
                bridge.coordinator.observe = original
                seconds = monotonic() - started
                turns[scenario["id"]] = turn["turn_id"]
                cards[scenario["id"]] = _ids(turn)
                trace = bridge.conversation.trace(turn["turn_id"]) if hasattr(bridge.conversation, "owns") else {}
                for event in trace.get("timeline", []):
                    if event["name"] in {"model_planned", "model_chose", "model_answered", "answer_check_failed", "model_cut_off", "listing_reported", "anchor_read_first", "model_unavailable", "tool_refused", "replied", "plan_skipped"}:
                        print("   ", event["name"], "|", event["reason"])
                print(f"   Assistant ({seconds:.1f} s):")
                print("     ", turn["reply"].replace("\n", "\n      "))
                print("    cards:", [card["title"] for card in turn["answer"]["cards"]])
                common, _ = _common_checks(bridge, turn, scenario["language"], scenario.get("plan", True))
                own = _call(scenario["checks"], turn, reads, {"cards": cards})
                checks = [*common, *own, ("under 60 s", seconds < 60)]
                for name, ok in checks:
                    print("    ", "PASS" if ok else "FAIL", name)
                    if not ok:
                        failures.setdefault(name, []).append(f"{round_number}.{scenario['id']}")
                ok_count = sum(ok for _, ok in checks)
                for tag in scenario["tags"]:
                    done, out_of = by_tag.get(tag, (0, 0))
                    by_tag[tag] = (done + ok_count, out_of + len(checks))
                passed += ok_count
                total += len(checks)
                timings.append(seconds)
    if timings:
        print("\nBy tag:")
        for tag, (done, out_of) in sorted(by_tag.items()):
            print(f"  {tag}: {done}/{out_of}")
        if failures:
            print("Failed checks:")
            for name, where in sorted(failures.items(), key=lambda item: -len(item[1])):
                print(f"  {name}: {', '.join(where)}")
        print(
            f"\nScore: {passed}/{total} checks passed; {sum(timings) / len(timings):.1f} s per turn on average, "
            f"p50 {_percentile(timings, 0.5):.1f} s, p95 {_percentile(timings, 0.95):.1f} s; build {BUILD}"
        )


if __name__ == "__main__":
    main()
