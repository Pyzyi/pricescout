"""HTML-Testdaten, wie sie in realen Shops vorkommen (anonymisiert, fiktive Shops)."""

JSONLD_PRODUCT = """<!doctype html><html><head>
<title>Sony WH-1000XM5 Kopfhörer schwarz | Shop A</title>
<meta property="og:site_name" content="Shop A">
<script type="application/ld+json">
{"@context":"https://schema.org","@graph":[
 {"@type":"BreadcrumbList","itemListElement":[
   {"@type":"ListItem","position":1,"name":"Startseite","item":"https://shop-a.test/"},
   {"@type":"ListItem","position":2,"name":"Audio","item":"https://shop-a.test/audio"},
   {"@type":"ListItem","position":3,"name":"Kopfhörer","item":"https://shop-a.test/audio/kopfhoerer"},
   {"@type":"ListItem","position":4,"name":"Sony WH-1000XM5"}]},
 {"@type":"Product","name":"Sony WH-1000XM5 Kabelloser Kopfhörer","brand":{"@type":"Brand","name":"Sony"},
  "gtin13":"4548736132610","mpn":"WH1000XM5B.CE7","image":["/img/xm5.jpg"],
  "aggregateRating":{"@type":"AggregateRating","ratingValue":"4.7","reviewCount":"1234"},
  "offers":{"@type":"Offer","price":"299.00","priceCurrency":"EUR",
            "availability":"https://schema.org/InStock",
            "shippingDetails":{"@type":"OfferShippingDetails","shippingRate":{"@type":"MonetaryAmount","value":"0","currency":"EUR"}}}}
]}
</script></head><body><h1>Sony WH-1000XM5</h1>""" + ("<p>Lorem ipsum</p>" * 100) + "</body></html>"

AGGREGATE = """<html><head><script type="application/ld+json">
{"@context":"https://schema.org","@type":"Product","name":"Sony WH-1000XM5",
 "offers":{"@type":"AggregateOffer","lowPrice":"269,99","highPrice":"379,00","priceCurrency":"EUR","offerCount":"31"}}
</script></head><body>""" + ("x" * 2000) + "</body></html>"

MICRODATA = """<html><body><div itemscope itemtype="https://schema.org/Product">
<h1 itemprop="name">Bosch Professional GSR 18V-55 Akkuschrauber</h1>
<meta itemprop="brand" content="Bosch">
<div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
  <span itemprop="price" content="189.90">189,90 €</span>
  <meta itemprop="priceCurrency" content="EUR">
  <link itemprop="availability" href="https://schema.org/OutOfStock">
</div></div>""" + ("<p>text</p>" * 300) + "</body></html>"

META_ONLY = """<html><head>
<meta property="og:title" content="Philips Hue White Ambiance E27 Doppelpack">
<meta property="product:price:amount" content="44.95">
<meta property="product:price:currency" content="EUR">
<meta property="og:image" content="https://cdn.shop-c.test/hue.jpg">
</head><body>""" + ("y" * 2000) + "</body></html>"

HEURISTIC = """<html><head><title>Logitech MX Master 3S Maus – Shop D</title></head><body>
<h1>Logitech MX Master 3S Maus</h1>
<div class="product-price-old"><del>129,99 €</del></div>
<div class="product-price">99,90 €</div>
<span class="unit-price">(99,90 € / Stück)</span>
""" + ("<p>z</p>" * 400) + "</body></html>"

CATEGORY_ITEMLIST = """<html><head><script type="application/ld+json">
{"@context":"https://schema.org","@type":"ItemList","itemListElement":[
 {"@type":"ListItem","position":1,"item":{"@type":"Product","name":"Bose QuietComfort Ultra Kopfhörer","url":"/p/bose-qc-ultra",
   "image":"/i/bose.jpg","offers":{"@type":"Offer","price":"349.00","priceCurrency":"EUR"}}},
 {"@type":"ListItem","position":2,"item":{"@type":"Product","name":"Sennheiser Momentum 4 Wireless Kopfhörer","url":"/p/momentum4",
   "offers":{"@type":"Offer","price":"249.00","priceCurrency":"EUR"}}},
 {"@type":"ListItem","position":3,"item":{"@type":"Product","name":"Sony WH-1000XM5 Kopfhörer","url":"/p/xm5",
   "offers":{"@type":"Offer","price":"289.00","priceCurrency":"EUR"}}}
]}</script></head><body><h1>Kopfhörer</h1>""" + ("<p>c</p>" * 400) + "</body></html>"


def shop_page(name: str, price: str, gtin: str = "", brand: str = "Sony") -> str:
    return f"""<html><head><script type="application/ld+json">
{{"@context":"https://schema.org","@type":"Product","name":"{name}","brand":"{brand}",
 {'"gtin13":"' + gtin + '",' if gtin else ''}
 "offers":{{"@type":"Offer","price":"{price}","priceCurrency":"EUR","availability":"https://schema.org/InStock"}}}}
</script></head><body>""" + ("<p>s</p>" * 400) + "</body></html>"


# ------------------------------------------------- Preisportale (synthetisch)
GH_SEARCH = """<html><body><div class="galleryview">
<article class="galleryview__item">
  <a class="galleryview__name-link" href="/sony-wh-1000xm5-schwarz-a2771234.html" title="Sony WH-1000XM5 schwarz">Sony WH-1000XM5</a>
  <span class="galleryview__mpn">WH1000XM5B.CE7</span>
  <img src="https://gzhls.test/i/xm5.jpg"><span class="price">€ 269,00</span>
  <span>42 Angebote</span>
</article>
<article class="galleryview__item">
  <a class="galleryview__name-link" href="/sony-wh-1000xm5-v99.html">Sony WH-1000XM5 (alle Farben)</a>
  <span class="price">€ 259,00</span>
</article>
<article class="galleryview__item">
  <a class="galleryview__name-link" href="/sony-cka-tasche-a2770001.html" title="Sony Tasche für WH-1000XM5">Tasche</a>
  <span class="price">€ 19,99</span><span>3 Angebote</span>
</article>
<article class="galleryview__item">
  <a class="galleryview__name-link" href="/bose-qc-ultra-a2600001.html" title="Bose QuietComfort Ultra Headphones">Bose</a>
  <span class="price">€ 299,00</span><span>30 Angebote</span>
</article>
<article class="galleryview__item">
  <a class="galleryview__name-link" href="/jbl-tour-one-m2-a2600002.html" title="JBL Tour One M2 Kopfhörer">JBL</a>
  <span class="price">€ 189,00</span><span>25 Angebote</span>
</article>
</div></body></html>"""

GH_PRODUCT = """<html><head><script type="application/ld+json">
{"@context":"https://schema.org","@type":"ProductGroup","name":"Sony WH-1000XM5","brand":{"@type":"Brand","name":"Sony"},
 "hasVariant":[{"@type":"Product","name":"Sony WH-1000XM5 schwarz","url":"https://geizhals.de/sony-wh-1000xm5-schwarz-a2771234.html",
  "gtin13":"4548736132610","mpn":"WH1000XM5B.CE7","image":["https://gzhls.test/i/xm5.jpg"],
  "offers":{"@type":"AggregateOffer","lowPrice":"269.00","offers":[
   {"@type":"Offer","price":"269.00","priceCurrency":"EUR","url":"/redir/1","availability":"https://schema.org/InStock",
    "seller":{"@type":"Organization","name":"Elektro Alpha","aggregateRating":{"ratingValue":"4.6"}}},
   {"@type":"Offer","price":"289.90","priceCurrency":"EUR","url":"/redir/2","availability":"https://schema.org/InStock",
    "seller":{"@type":"Organization","name":"Technik Beta"}},
   {"@type":"Offer","price":"279.00","priceCurrency":"EUR","url":"/redir/3",
    "seller":{"@type":"Organization","name":"shop-b"}}]}}]}
</script></head><body><h1>Sony WH-1000XM5 schwarz</h1>
<div class="offer"><span data-merchant-name="Elektro Alpha"></span><span class="gh_extracost">4,99</span></div>
<div class="offer"><span data-merchant-name="Technik Beta"></span><span class="offer__delivery">versandkostenfrei</span></div>
</body></html>"""

ID_SEARCH = """<html><body><div class="sr-resultList">
<div class="sr-resultItem"><div><a href="/preisvergleich/OffersOfProduct/701234_-wh-1000xm5-sony.html">
  <img data-src="https://idealo.test/xm5.jpg" src="data:image/gif;base64,R0lGOD">
  <div data-testid="product-summary-title">Sony WH-1000XM5</div></a>
  <div><span data-testid="detailed-price-info-price">ab 264,00 €</span><span>37 Angebote</span></div></div></div>
</div></body></html>"""

ID_PRODUCT = """<html><head><script type="application/ld+json">
{"@context":"https://schema.org","@type":"ProductGroup","brand":"Sony","hasVariant":[{"@type":"Product",
 "name":"Sony WH-1000XM5","url":"https://www.idealo.de/preisvergleich/OffersOfProduct/701234_-wh-1000xm5-sony.html",
 "sku":"0027242923232","image":"https://idealo.test/xm5.jpg"}]}
</script></head><body><ul>
<li class="productOffers-listItem" data-mtrx-click='{"shop_name":"Gamma Store","products":[{"price":264.0,"name":"Sony WH-1000XM5 Black"}]}'>
  <a class="productOffers-listItemOfferPrice" href="/relocator/relocate?offerKey=1">264,00 €</a>
  <div class="productOffers-listItemOfferShippingDetails">268,99 € inkl. Versand</div></li>
<li class="productOffers-listItem" data-mtrx-click='{"shop_name":"Elektro Alpha","products":[{"price":271.0}]}'>
  <a class="productOffers-listItemOfferPrice" href="/relocator/relocate?offerKey=2">271,00 €</a></li>
<li class="productOffers-listItem"><img class="productOffers-listItemOfferShopV2LogoImage" alt="Delta Markt">
  <a class="productOffers-listItemOfferPrice" href="/relocator/relocate?offerKey=3">299,00 €</a>
  <div class="productOffers-listItemOfferShippingDetails">299,00 € inkl. Versand</div></li>
</ul></body></html>"""
